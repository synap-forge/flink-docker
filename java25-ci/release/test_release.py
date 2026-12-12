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

"""Offline promotion checks: no registry writes or container builds."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = dict(FLINK_VERSION="2.3.0-jdk25.2", FLINK_SOURCE_SHA="a" * 40,
                        FLINK_SHA256="b" * 64, GITHUB_SHA="c" * 40,
                        GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="1",
                        GITHUB_STEP_SUMMARY=str(self.root / "summary"))
        self.environment = patch.dict(os.environ, self.env)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.expected = release.inputs()
        self.archive = b"saved image archive"
        self.record = dict(self.expected, architecture="amd64", image_id="sha256:" + "d" * 64,
                           archive_sha256=hashlib.sha256(self.archive).hexdigest())
        (self.root / "image.tar").write_bytes(self.archive)
        release.write_json(self.root / "tested.json", self.record)
        self.image = dict(Id=self.record["image_id"], Os="linux", Architecture="amd64", Config={"Labels": {
            "org.opencontainers.image.revision": self.expected["docker_sha"],
            "org.opencontainers.image.version": self.expected["flink_version"],
            "org.apache.flink.source-sha": self.expected["flink_sha"],
            "org.apache.flink.distribution-sha256": self.expected["distribution_sha256"]}})

    def records(self):
        return {arch: dict(self.record, architecture=arch, digest="sha256:" + digit * 64,
                           repository=release.REPOSITORY) for arch, digit in (("amd64", "1"), ("arm64", "2"))}

    def index(self):
        return {"manifests": [{"platform": {"os": "linux", "architecture": arch}, "digest": record["digest"]}
                              for arch, record in self.records().items()]}

    def test_release_provenance_and_architecture(self):
        release.check_record(self.record, self.expected, "amd64")
        for field, value in (("flink_sha", "e" * 40), ("docker_sha", "e" * 40),
                             ("distribution_sha256", "e" * 64), ("architecture", "arm64")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                release.check_record(dict(self.record, **{field: value}), self.expected, "amd64")

    def test_tampered_archive_never_loads_or_pushes(self):
        (self.root / "image.tar").write_bytes(b"modified")
        with patch.object(release, "command") as command, self.assertRaises(ValueError):
            release.publish_child(self.root, "amd64")
        command.assert_not_called()

    def test_loaded_image_mismatch_never_pushes(self):
        with patch.object(release, "command") as command, patch.object(release, "docker_json", return_value=[dict(self.image, Id="sha256:" + "e" * 64)]):
            with self.assertRaises(ValueError):
                release.publish_child(self.root, "amd64")
        self.assertEqual([call.args[1:3] for call in command.call_args_list], [("image", "load")])

    def test_child_promotion_uses_saved_image_without_building(self):
        digest = "sha256:" + "1" * 64
        def inspect(*args):
            if args[:2] == ("image", "inspect"):
                return [self.image]
            if args[-1] == "--raw":
                return {"config": {"digest": self.record["image_id"]}}
            return {"digest": digest}
        with patch.object(release, "command") as command, patch.object(release, "docker_json", side_effect=inspect):
            release.publish_child(self.root, "amd64")
        calls = [call.args for call in command.call_args_list]
        self.assertFalse(any("build" in call for call in calls))
        self.assertIn(("docker", "image", "tag", self.record["image_id"],
                       release.REPOSITORY + ":2.3.0-jdk25.2-run123-1-amd64"), calls)
        self.assertEqual(json.loads((self.root / "published.json").read_text())["digest"], digest)

    def test_registry_must_reference_tested_configuration(self):
        with self.assertRaises(ValueError):
            release.check_child({"config": {"digest": "sha256:" + "e" * 64}}, self.record)

    def test_staging_rejects_a_retagged_image_after_tests(self):
        with patch.dict(os.environ, SMOKE_TEST_IMAGE="sha256:" + "f" * 64), \
                patch.object(release, "docker_json", return_value=[self.image]), \
                patch.object(release, "command") as command, self.assertRaises(ValueError):
            release.stage(self.root, "amd64")
        command.assert_not_called()

    def test_index_publication_records_verified_digest_references(self):
        records = self.records()
        for arch, record in records.items():
            (self.root / arch).mkdir()
            release.write_json(self.root / arch / "published.json", record)
        digest = "sha256:" + "3" * 64
        def inspect(*args):
            if args[-1] != "--raw":
                return {"digest": digest}
            if args[3] == release.REPOSITORY + "@" + digest:
                return self.index()
            return {"config": {"digest": self.record["image_id"]}}
        with patch.object(release, "command") as command, \
                patch.object(release, "docker_json", side_effect=inspect), \
                patch.object(release, "require_unused_tag"):
            release.publish_index(self.root)
        args = command.call_args.args
        self.assertEqual(args[-2:], tuple(release.REPOSITORY + "@" + r["digest"] for r in records.values()))
        manifest = json.loads((self.root / "release.json").read_text())
        self.assertEqual(manifest["image"], release.REPOSITORY + "@" + digest)
        self.assertEqual(set(manifest["platforms"]), {"amd64", "arm64"})

    def test_index_requires_both_exact_platform_digests(self):
        release.check_index(self.index(), self.records())
        for case in ("missing", "duplicate", "wrong-digest", "wrong-os"):
            index = self.index()
            if case == "missing": index["manifests"].pop()
            if case == "duplicate": index["manifests"][1] = copy.deepcopy(index["manifests"][0])
            if case == "wrong-digest": index["manifests"][0]["digest"] = "sha256:" + "f" * 64
            if case == "wrong-os": index["manifests"][0]["platform"]["os"] = "windows"
            with self.subTest(case=case), self.assertRaises(ValueError):
                release.check_index(index, self.records())

    def test_existing_tag_and_transport_errors_fail_closed(self):
        tag = release.REPOSITORY + ":2.3.0-jdk25.2"
        for status, error in ((0, ""), (1, "unauthorized"), (1, "host not found"), (1, "connection reset")):
            with patch.object(release.subprocess, "run", return_value=subprocess.CompletedProcess([], status, "", error)), self.assertRaises(ValueError):
                release.require_unused_tag(tag)
        with patch.object(release.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", tag + ": not found")):
            release.require_unused_tag(tag)

    def test_publish_cli_rejects_non_manual_non_master_and_no_opt_in(self):
        env = dict(GITHUB_REPOSITORY="synap-forge/flink-docker", GITHUB_REF="refs/heads/master",
                   GITHUB_EVENT_NAME="workflow_dispatch", RELEASE_PUBLISH="true")
        for key, value in (("GITHUB_REF", "refs/heads/feature"), ("GITHUB_EVENT_NAME", "pull_request"),
                           ("RELEASE_PUBLISH", "false"), ("GITHUB_REPOSITORY", "other/fork")):
            with self.subTest(key=key), patch.dict(os.environ, dict(env, **{key: value})), \
                    patch("sys.argv", ["release.py", "publish-child", str(self.root), "--arch", "amd64"]), \
                    patch.object(release, "publish_child") as publish, self.assertRaises(ValueError):
                release.main()
            publish.assert_not_called()

    def test_prebuilt_smoke_path_does_not_build(self):
        library = Path(__file__).resolve().parents[1] / "testing/testing_lib.sh"
        script = 'source "$1"; docker() { printf "%s\n" "$*"; }; export SMOKE_TEST_IMAGE="$2"; build_image unused; image_name unused'
        result = subprocess.run(["bash", "-e", "-c", script, "test", str(library), self.record["image_id"]],
                                text=True, capture_output=True, check=True)
        # inspect is redirected; the only output is the unchanged immutable ID.
        self.assertEqual(result.stdout.strip(), self.record["image_id"])
        bad = subprocess.run(["bash", "-e", "-c", script, "test", str(library), "mutable:tag"],
                             text=True, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)


if __name__ == "__main__":
    unittest.main()
