"""Fail when the places that state the release version disagree.

plugin.json is compared with the newest changelog entry, the README badge and
SKILL.md. On a tag, the tag has to match too.

Usage: python3 -I tools/ci/check_versions.py [repository folder]
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

PLACES = (
    ("CHANGELOG.md", r"(?m)^## \[(\d[^\]]*)\]"),
    ("README.md", r"img\.shields\.io/badge/version-(\d[0-9A-Za-z.]*)-"),
    ("skills/banana/SKILL.md", r'(?m)^  version: "([^"]+)"$'),
)


def problems(root: Path, tag: str | None = None) -> list[str]:
    manifest = json.loads(
        (root / ".claude-plugin/plugin.json").read_text(encoding="utf-8")
    )
    version = manifest["version"]
    found = []
    for name, pattern in PLACES:
        match = re.search(pattern, (root / name).read_text(encoding="utf-8"))
        stated = match[1] if match else "no version"
        if stated != version:
            found.append(f"{name} states {stated}, plugin.json states {version}")
    if tag is not None and tag != f"v{version}":
        found.append(f"the tag is {tag}, plugin.json states {version}")
    return found


def main(argv: list[str]) -> int:
    on_tag = os.environ.get("GITHUB_REF_TYPE") == "tag"
    found = problems(
        Path(argv[1] if len(argv) > 1 else "."),
        os.environ.get("GITHUB_REF_NAME", "") if on_tag else None,
    )
    for problem in found:
        print(f"::error::{problem}. Set the same version in both.")
    if not found:
        print("All version places agree.")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
