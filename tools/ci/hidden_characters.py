"""Fail when a tracked file holds an invisible or text reordering character.

Such a character can hide an instruction from a person while a model reads it.

Usage: python3 -I tools/ci/hidden_characters.py [repository folder]
Exit 0: clean. Exit 1: a problem was found, or no text file was read.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

# Written as code points, so this file holds none of the characters itself:
# soft hyphen, Arabic letter mark, Mongolian vowel separator, zero width and
# direction marks, bidirectional controls, invisible operators, variation selectors
# except U+FE0F, which emoji need, byte order mark, and tag characters with the
# variation selectors above U+E0000.
RANGES = (
    (0xAD, 0xAD),
    (0x61C, 0x61C),
    (0x180E, 0x180E),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0xFE00, 0xFE0E),
    (0xFEFF, 0xFEFF),
    (0xE0000, 0xE0FFF),
)
HIDDEN = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in RANGES) + "]")
BINARY_SUFFIXES = {".gif", ".jpeg", ".jpg", ".png", ".webp"}


def scan(root: Path) -> tuple[int, list[str]]:
    """Return how many text files were read, and one line for each problem."""
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
    ).stdout.decode("utf-8")
    read = 0
    problems = []
    for name in filter(None, listed.split("\0")):
        path = root / name
        if HIDDEN.search(name):
            problems.append(f"{ascii(name)}: hidden character in the file name")
        if path.suffix.lower() in BINARY_SUFFIXES or path.is_symlink():
            continue
        try:
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            # A broken byte must not be a way around the check.
            problems.append(f"{ascii(name)}: not readable text, {type(exc).__name__}")
            continue
        read += 1
        for number, line in enumerate(text.split("\n"), 1):
            for character in sorted(set(HIDDEN.findall(line))):
                problems.append(f"{ascii(name)}:{number}: U+{ord(character):04X}")
    return read, problems


def main(argv: list[str]) -> int:
    read, problems = scan(Path(argv[1] if len(argv) > 1 else "."))
    for problem in problems:
        print(problem)
    print(f"Read {read} text files, found {len(problems)} problems.")
    if problems:
        print("Remove each character, or write it as an escape in code.")
    return 1 if problems or not read else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
