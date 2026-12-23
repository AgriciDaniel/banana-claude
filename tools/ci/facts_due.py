"""List the claims in models.json whose refresh_due date has passed.

Usage: python3 -I tools/ci/facts_due.py [--issue]

Without --issue: exit 1 on a tag when a claim is overdue. Anywhere else, print a
warning and exit 0. With --issue: open one GitHub issue, or update the open one.
That needs the gh command with GH_TOKEN and GH_REPO.
Exit 2: the list could not be read, so nothing was checked.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CATALOG = Path(__file__).resolve().parents[2] / "skills/banana/references/models.json"
TITLE = "Provider facts are due for a recheck"


def overdue(catalog: Path, today: str) -> list[dict[str, Any]]:
    """Return the overdue claims. A claim is still good on its due date."""
    claims = json.loads(catalog.read_text(encoding="utf-8"))["claim_ledger"]["claims"]
    if not claims:
        raise ValueError("the claim ledger is empty")
    for claim in claims:
        datetime.strptime(claim["refresh_due"], "%Y-%m-%d")
    return [claim for claim in claims if claim["refresh_due"] < today]


def issue_body(claims: list[dict[str, Any]]) -> str:
    lines = [
        "These claims in `skills/banana/references/models.json` are past their date.",
        "",
        "Open each source, correct the claim and the files that use it, then set",
        "`retrieved_on` and `refresh_due`. A tag cannot pass CI before that.",
        "",
    ]
    for claim in claims:
        lines.append(f"- [ ] `{claim['id']}`, due {claim['refresh_due']}")
        lines.extend(f"  - {url}" for url in claim["source_urls"])
    return "\n".join(lines) + "\n"


def gh(*arguments: str, body: str | None = None) -> str:
    return subprocess.run(
        ["gh", "issue", *arguments],
        input=body,
        stdout=subprocess.PIPE,
        text=True,
        check=True,
        timeout=60,
    ).stdout


def write_issue(claims: list[dict[str, Any]]) -> None:
    # Only issues this job opened count, so nobody else can take over the title.
    listed = gh(
        "list", "--app", "github-actions", "--state", "open", "--limit", "100",
        "--json", "number,title,body",
    )  # fmt: skip
    issues = [item for item in json.loads(listed) if item["title"] == TITLE]
    body, target = issue_body(claims), ["create", "--title", TITLE]
    if issues:
        issue = min(issues, key=lambda item: item["number"])
        target = ["edit", str(issue["number"])]
        # Keep the boxes that a person ticked for the same claim and date.
        done = {
            line for line in issue.get("body", "").splitlines() if line[:5] == "- [x]"
        }
        body = "\n".join(
            ticked if (ticked := line.replace("- [ ]", "- [x]", 1)) in done else line
            for line in body.split("\n")
        )
    print(gh(*target, "--body-file", "-", body=body).strip())


def main(argv: list[str], catalog: Path = CATALOG) -> int:
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        claims = overdue(catalog, today)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"::error::Nothing was checked, the claim ledger is not usable: {exc}")
        return 2
    if not claims:
        print(f"No claim is overdue on {today}.")
        return 0
    if "--issue" in argv[1:]:
        write_issue(claims)
        return 0
    on_tag = os.environ.get("GITHUB_REF_TYPE") == "tag"
    print(
        f"::{'error' if on_tag else 'warning'}::{len(claims)} claims in models.json "
        "are past refresh_due. Recheck their sources before a release."
    )
    for claim in claims:
        print(f"{claim['refresh_due']} {claim['id']}")
    return 1 if on_tag else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
