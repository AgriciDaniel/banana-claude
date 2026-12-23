"""List what a pull request adds that a person must look at one by one.

New hosts and URLs, dependency changes, and changes to installers, hooks,
workflows, manifests, scripts and instructions. It helps the reviewer and is
never a verdict. It fails only for a new host that allowed-hosts.txt lacks.

The pull request is read as git data and never run. CI takes this file and the
allow list from the base commit, so a pull request cannot change its own check.

Usage: python3 -I tools/ci/flag_risky_changes.py <base commit> <head commit>
Exit 1: a new host. Exit 2: the check could not run.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ALLOWED_HOSTS = Path(__file__).resolve().parent / "allowed-hosts.txt"
MAX_ITEMS = 100
MAX_TEXT = 200
URL = re.compile(
    r"\b(?:https?|wss?|ftp|ssh|git)://(?:\[[0-9a-f:.]+\])?[^\s\"'<>()\[\]`|\\]*", re.I
)
INSTALL = re.compile(
    r"\b(?:pip3?|pipx|uv|npm|pnpm|yarn|bun|brew|apt|apt-get|cargo|gem|go)\s+"
    r"(?:-\S+\s+)*(?:install|i|add|exec|dlx|get|tool)\s"
    r"|\b(?:npx|uvx|bunx)\s|^\s*-?\s*uses:"
    r"|\b(?:curl|wget)\b.*\|\s*(?:sudo\s+)?(?:ba|da|z)?sh\b",
    re.I,
)
DEPENDENCY = re.compile(
    r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|package(-lock)?\.json|[^/]*\.lock)$"
)
# A file is listed once, under the first group that fits.
GROUPS = (
    ("Workflows and checks", re.compile(r"^\.github/|^CODEOWNERS$|^tools/ci/")),
    ("Hooks and approval gate", re.compile(r"(^|/)hooks/|(^|/)approval_[^/]*\.py$")),
    ("Install scripts", re.compile(r"(^|/)install[^/]*\.(sh|ps1|py)$")),
    (
        "Manifests and MCP settings",
        re.compile(r"^\.claude-plugin/|(^|/)\.?mcp\.json$|(^|/)settings[^/]*\.json$"),
    ),
    ("Dependency files", DEPENDENCY),
    (
        "Instructions a model reads",
        re.compile(
            r"(^|/)(SKILL|CLAUDE|AGENTS)\.md$|(^|/)agents/|(^|/)references/|^evals/"
        ),
    ),
    ("Scripts", re.compile(r"\.(py|sh|ps1|js|cjs|mjs|ts|bat|cmd)$")),
)


def safe(text: str) -> str:
    """Return plain ASCII that GitHub reads neither as a command nor as Markdown."""
    text = text[:MAX_TEXT] + ("..." if len(text) > MAX_TEXT else "")
    text = "".join(c if " " <= c <= "~" else f"\\u{ord(c):04x}" for c in text)
    text = re.sub(r"#(?=#)", "# ", re.sub(r":(?=:)", ": ", text))
    return "`" + text.replace("`", "'") + "`"


def git(*arguments: str, no_match_ok: bool = False) -> str:
    result = subprocess.run(["git", *arguments], capture_output=True)
    if result.returncode and not (no_match_ok and result.returncode == 1):
        raise subprocess.CalledProcessError(result.returncode, "git")
    return result.stdout.decode("utf-8", "replace")


def host(url: str) -> str:
    authority = re.split(r"[/?#]", url.split("://", 1)[1], maxsplit=1)[0]
    return re.sub(r":\d*$", "", authority.rpartition("@")[2]).lower()


def urls_in(text: str) -> list[str]:
    urls = [match.rstrip(".,;:*_") for match in URL.findall(text)]
    return [url for url in urls if "://" in url and host(url)]


def collect(base: str, head: str, allowed: set[str]) -> dict[str, list[str]]:
    """Return section title and items for the changes since the merge base."""
    start = git("merge-base", base, head).strip()
    fields = git("diff", "--no-renames", "--name-status", "-z", start, head).split("\0")
    known = {
        host(url)
        for url in urls_in(git("grep", "-hIF", "://", start, no_match_ok=True))
    }
    sections: dict[str, list[str]] = {
        "New hosts": [],
        "New hosts from the allow list": [],
        "New URLs on known hosts": [],
        "Dependency and install lines": [],
        **{title: [] for title, _ in GROUPS},
    }
    seen: set[str] = set()
    for status, path in zip(fields[0::2], fields[1::2]):
        # One diff for each file, so a crafted line cannot pose as a file header.
        diff = git(
            "--literal-pathspecs", "diff", "--no-renames", "--no-ext-diff",
            "--no-textconv", "--no-color", "--text", "-U0", start, head, "--", path,
        )  # fmt: skip
        lines = diff.partition("\n@@")[2].split("\n")
        added = [line[1:] for line in lines if line.startswith("+")]
        for line in added:
            for url in urls_in(line):
                if url in seen:
                    continue
                seen.add(url)
                if host(url) in known:
                    title = "New URLs on known hosts"
                elif host(url) in allowed:
                    title = "New hosts from the allow list"
                else:
                    title = "New hosts"
                sections[title].append(f"{url} in {path}")
            if (DEPENDENCY.search(path) and line.strip()) or INSTALL.search(line):
                sections["Dependency and install lines"].append(
                    f"{path}: {line.strip()}"
                )
        for title, pattern in GROUPS:
            if pattern.search(path):
                word = {"A": "new", "D": "deleted"}.get(status[:1], "changed")
                sections[title].append(f"{path} ({word}, {len(added)} added lines)")
                break
    return sections


def report(sections: dict[str, list[str]]) -> str:
    lines = ["# Look at each of these by hand", ""]
    for title, items in sections.items():
        lines += [f"**{title}: {len(items)}**", ""]
        lines += [f"- {safe(item)}" for item in items[:MAX_ITEMS]]
        if len(items) > MAX_ITEMS:
            lines.append(f"- {len(items) - MAX_ITEMS} more, not shown")
        lines.append("")
    lines.append(
        "Not seen here: hosts written without a scheme or put together in code, "
        "and what any change does. Read the whole diff."
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    commits = argv[1:]
    if len(commits) != 2 or not all(re.fullmatch(r"[0-9a-f]{40}", c) for c in commits):
        print("::error::Nothing was checked. Pass two full commit hashes.")
        return 2
    allowed = set(ALLOWED_HOSTS.read_text(encoding="utf-8").split("\n"))
    try:
        sections = collect(commits[0], commits[1], allowed)
    except subprocess.CalledProcessError as exc:
        print(f"::error::Nothing was checked. git failed with {exc.returncode}.")
        return 2
    text = report(sections)
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text)
    for title, items in sections.items():
        if items and title != "New hosts":
            print(f"::warning::{title}: {len(items)} to review, see the job summary.")
    if sections["New hosts"]:
        print(
            f"::error::{len(sections['New hosts'])} URLs on hosts that are new to this "
            "repository. A maintainer reviews each host and, if it is wanted, adds it "
            "to tools/ci/allowed-hosts.txt on main first."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
