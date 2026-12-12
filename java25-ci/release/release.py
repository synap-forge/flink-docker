# Licensed to the Apache Software Foundation (ASF) under one or more
# contributor license agreements.  See the NOTICE file distributed with
# this work for additional information regarding copyright ownership.
# The ASF licenses this file to You under the Apache License, Version 2.0
# (the "License"); you may not use this file except in compliance with
# the License.  You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Promote the exact Java 25 images tested on native runners; never rebuild."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

REPOSITORY = "ghcr.io/synap-forge/flink-docker"
LOCAL_IMAGE = "flink-runtime:release-test"
DIGEST = r"sha256:[0-9a-f]{64}"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def docker_json(*args):
    return json.loads(command("docker", *args))


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inputs():
    values = {key: os.environ[key] for key in
              ("FLINK_VERSION", "FLINK_SOURCE_SHA", "FLINK_SHA256", "GITHUB_SHA")}
    require(re.fullmatch(r"2\.3\.[0-9]+-jdk25\.[0-9]+", values["FLINK_VERSION"]), "Invalid release version")
    for key, length in (("FLINK_SOURCE_SHA", 40), ("FLINK_SHA256", 64), ("GITHUB_SHA", 40)):
        require(re.fullmatch("[0-9a-f]{%s}" % length, values[key]), "Invalid " + key)
    return dict(flink_version=values["FLINK_VERSION"], flink_sha=values["FLINK_SOURCE_SHA"],
                distribution_sha256=values["FLINK_SHA256"], docker_sha=values["GITHUB_SHA"])


def check_record(record, expected, arch):
    require(arch in ("amd64", "arm64"), "Unsupported architecture")
    require(all(record.get(key) == value for key, value in expected.items()), "Release provenance mismatch")
    require(record.get("architecture") == arch, "Architecture mismatch")
    require(re.fullmatch(DIGEST, record.get("image_id", "")), "Invalid tested image ID")
    require(re.fullmatch("[0-9a-f]{64}", record.get("archive_sha256", "")), "Invalid archive checksum")


def check_local(image, record):
    require(image["Id"] == record["image_id"], "Loaded image differs from tested image")
    require(image["Os"] == "linux" and image["Architecture"] == record["architecture"], "Wrong image platform")
    labels = image["Config"].get("Labels") or {}
    require(labels.get("org.opencontainers.image.revision") == record["docker_sha"], "Wrong recipe revision")
    require(labels.get("org.opencontainers.image.version") == record["flink_version"], "Wrong image version")
    require(labels.get("org.apache.flink.source-sha") == record["flink_sha"], "Wrong Flink source")
    require(labels.get("org.apache.flink.distribution-sha256") == record["distribution_sha256"], "Wrong Flink archive")


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n")


def stage(directory, arch):
    directory.mkdir(parents=True, exist_ok=True)
    expected = inputs()
    image = docker_json("image", "inspect", LOCAL_IMAGE)[0]
    record = dict(expected, architecture=arch, image_id=image["Id"])
    require(image["Id"] == os.environ.get("SMOKE_TEST_IMAGE"), "Image tag changed after smoke testing")
    check_local(image, record)
    archive = directory / "image.tar"
    command("docker", "image", "save", "--output", str(archive), LOCAL_IMAGE)
    record["archive_sha256"] = file_digest(archive)
    check_record(record, expected, arch)
    write_json(directory / "tested.json", record)


def check_child(manifest, record):
    require(manifest.get("config", {}).get("digest") == record["image_id"],
            "Registry manifest does not reference the tested image configuration")
    require("manifests" not in manifest, "Expected a single-platform manifest")


def publish_child(directory, arch):
    expected = inputs()
    record = json.loads((directory / "tested.json").read_text())
    check_record(record, expected, arch)
    archive = directory / "image.tar"
    require(file_digest(archive) == record["archive_sha256"], "Saved image archive was modified")
    command("docker", "image", "load", "--input", str(archive))
    check_local(docker_json("image", "inspect", LOCAL_IMAGE)[0], record)
    run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    require(run_id.isdigit() and attempt.isdigit(), "Invalid run identity")
    tag = f"{REPOSITORY}:{record['flink_version']}-run{run_id}-{attempt}-{arch}"
    command("docker", "image", "tag", record["image_id"], tag)
    command("docker", "push", "--platform", "linux/" + arch, tag)
    descriptor = docker_json("buildx", "imagetools", "inspect", tag, "--format", "{{json .Manifest}}")
    digest = descriptor.get("digest", "")
    require(re.fullmatch(DIGEST, digest), "Missing registry digest")
    reference = REPOSITORY + "@" + digest
    check_child(docker_json("buildx", "imagetools", "inspect", reference, "--raw"), record)
    command("docker", "pull", "--platform", "linux/" + arch, reference)
    check_local(docker_json("image", "inspect", reference)[0], record)
    write_json(directory / "published.json", dict(record, repository=REPOSITORY, digest=digest))


def check_index(index, records):
    manifests = index.get("manifests", [])
    require(len(manifests) == 2, "Index must contain exactly two platforms")
    actual = {}
    for item in manifests:
        platform = item.get("platform", {})
        arch = platform.get("architecture")
        require(platform.get("os") == "linux" and arch in records, "Unexpected index platform")
        require(arch not in actual, "Duplicate index platform")
        actual[arch] = item.get("digest")
    require(actual == {arch: record["digest"] for arch, record in records.items()}, "Index child digest mismatch")


def require_unused_tag(reference):
    result = subprocess.run(["docker", "buildx", "imagetools", "inspect", reference, "--raw"],
                            text=True, capture_output=True)
    require(result.returncode != 0, "Release tag already exists; do not overwrite it")
    # Authentication, transport and other errors must not be mistaken for an unused tag.
    require(re.search(r"manifest unknown|" + re.escape(reference) + r": not found", result.stderr, re.I),
            "Cannot confirm release tag is unused: " + result.stderr)


def publish_index(directory):
    expected = inputs()
    records = {}
    for arch in ("amd64", "arm64"):
        record = json.loads((directory / arch / "published.json").read_text())
        check_record(record, expected, arch)
        require(record.get("repository") == REPOSITORY and re.fullmatch(DIGEST, record.get("digest", "")),
                "Invalid child repository/digest")
        check_child(docker_json("buildx", "imagetools", "inspect", REPOSITORY + "@" + record["digest"], "--raw"), record)
        records[arch] = record
    tag = REPOSITORY + ":" + expected["flink_version"]
    require_unused_tag(tag)
    command("docker", "buildx", "imagetools", "create", "--tag", tag,
            *[REPOSITORY + "@" + record["digest"] for record in records.values()])
    index = docker_json("buildx", "imagetools", "inspect", tag, "--format", "{{json .Manifest}}")
    require(re.fullmatch(DIGEST, index.get("digest", "")), "Missing index digest")
    pinned = REPOSITORY + "@" + index["digest"]
    check_index(docker_json("buildx", "imagetools", "inspect", pinned, "--raw"), records)
    release = dict(expected, image=pinned, tag=tag, platforms=records,
                   run_url=f"https://github.com/synap-forge/flink-docker/actions/runs/{os.environ['GITHUB_RUN_ID']}")
    write_json(directory / "release.json", release)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"Published and verified `{pinned}`\n\n")
        for arch, record in records.items():
            summary.write(f"- linux/{arch}: `{record['digest']}` (tested config `{record['image_id']}`)\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("validate", "stage", "publish-child", "publish-index"))
    parser.add_argument("directory", nargs="?", type=Path)
    parser.add_argument("--arch", choices=("amd64", "arm64"))
    args = parser.parse_args()
    inputs()
    if args.mode == "validate":
        return
    require(args.directory is not None, "Artifact directory required")
    if args.mode in ("stage", "publish-child"):
        require(args.arch is not None, "Architecture required")
    if args.mode.startswith("publish"):
        require(os.environ.get("GITHUB_REPOSITORY") == "synap-forge/flink-docker", "Wrong publisher repository")
        require(os.environ.get("GITHUB_REF") == "refs/heads/master", "Publish only from master")
        require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch", "Publish only on manual dispatch")
        require(os.environ.get("RELEASE_PUBLISH") == "true", "Explicit publication opt-in required")
    if args.mode == "stage":
        stage(args.directory, args.arch)
    elif args.mode == "publish-child":
        publish_child(args.directory, args.arch)
    else:
        publish_index(args.directory)


if __name__ == "__main__":
    main()
