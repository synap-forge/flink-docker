#!/usr/bin/env bash

###############################################################################
#  Licensed to the Apache Software Foundation (ASF) under one
#  or more contributor license agreements.  See the NOTICE file
#  distributed with this work for additional information
#  regarding copyright ownership.  The ASF licenses this file
#  to you under the Apache License, Version 2.0 (the
#  "License"); you may not use this file except in compliance
#  with the License.  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
# limitations under the License.
###############################################################################

# Stand-in for the distribution parser in the host argument/jemalloc test.
# Real configuration parsing is exercised by the container smoke tests.
set -eu
expected=(
    "$FLINK_HOME/conf"
    "$FLINK_HOME/bin"
    "$FLINK_HOME/lib"
    "-Djobmanager.rpc.address=${JOB_MANAGER_RPC_ADDRESS:-$(hostname -f)}"
    "-Dblob.server.port=6124"
    "-Dquery.server.port=6125"
)
if [ "$#" -ne "${#expected[@]}" ]; then
    echo "Configuration parser fixture: expected ${#expected[@]} arguments, received $#." >&2
    exit 1
fi
index=0
for actual in "$@"; do
    if [ "$actual" != "${expected[$index]}" ]; then
        printf 'Configuration parser fixture: argument %s expected <%s>, received <%s>.\n' \
            "$((index + 1))" "${expected[$index]}" "$actual" >&2
        exit 1
    fi
    index=$((index + 1))
done
printf '%s\n' "$@" > "${TEST_CONFIG_PARSER_LOG:?}"
