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
[[ "$#" -eq 6 ]]
[[ "$1" == "$FLINK_HOME/conf" ]]
[[ "$2" == "$FLINK_HOME/bin" ]]
[[ "$3" == "$FLINK_HOME/lib" ]]
[[ "$4" == "-Djobmanager.rpc.address=${JOB_MANAGER_RPC_ADDRESS:-}" ]]
[[ "$5" == "-Dblob.server.port=6124" ]]
[[ "$6" == "-Dquery.server.port=6125" ]]
printf '%s\n' "$@" > "${TEST_CONFIG_PARSER_LOG:?}"
