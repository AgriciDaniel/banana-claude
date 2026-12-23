"""Start one Banana script with the approval gate kept in a private folder.

Usage: _gate_runner.py <script> [arguments]. Tests only. BANANA_TEST_GATE_HOME is
the folder that stands in for the user's home, so no test reaches the real
~/.local/state/skill-approvals. BANANA_TEST_APPROVED=1 stands for a person's yes.
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

script = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(script.parent))

import approval_gate  # noqa: E402

private_home = Path(os.environ["BANANA_TEST_GATE_HOME"])
setattr(approval_gate, "_home", lambda: private_home)
if os.environ.get("BANANA_TEST_APPROVED") == "1":
    setattr(approval_gate, "has_ticket", lambda _plan_id: True)
sys.argv = [str(script), *sys.argv[2:]]
runpy.run_path(str(script), run_name="__main__")
