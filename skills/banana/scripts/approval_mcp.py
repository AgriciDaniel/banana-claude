#!/usr/bin/env python3
"""PreToolUse hook for the three paid Banana tools, started by Claude Code only.

The person sees the plan with its price in the permission prompt. Their yes adds a
one-time ticket to the call. The server checks the ticket; without one it refuses.
"""

from __future__ import annotations

import json
import os
import sys

# `python3 -I` leaves the script's own folder out of the path.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import approval_gate  # noqa: E402


def main() -> int:
    event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    answer = approval_gate.mcp_hook_decision(event)
    if answer:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
