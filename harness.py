# Copyright 2026 Turker Aktas
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""ple-surveyor harness: where each part lives.

  serve.py       the server the evaluator starts (submission.yaml `serve`): the task protocol, the agent tool loop and
                 `solve()`, which runs the PHASES pipeline for one task
  engine.py      pure decision logic, unit-tested without a model: task spec, routing, context packing, budget split,
                 assurance and pre-score parsing, scoring estimates
  ple_tools.py   container-side helper copied into each task container: index/search, inspect, deliverable checks,
                 snapshots (standard-library fallbacks)
  taskbridge.py  the kit's task-container bridge (unchanged)

PHASES (submission.yaml) switches every stage on or off; only `work` is required. See README.md for the switches,
their settings and the measured ablations, and tests/run.sh for the ON/OFF test of each switch.

Running `python harness.py` is the same as running serve.py.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import engine  # noqa: E402,F401  (re-exported for readers and tools)
from serve import solve  # noqa: E402

__all__ = ["solve", "engine"]

if __name__ == "__main__":
  import taskbridge

  taskbridge.run(solve)
