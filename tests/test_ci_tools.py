from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests._support import ROOT

from tools.ci import facts_due

TOOLS = ROOT / "tools/ci"


def git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *arguments],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    ).stdout.strip()


def commit(root: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-qm", "change")
    return git(root, "rev-parse", "HEAD")


class ToolTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q")

    def run_tool(
        self, name: str, *arguments: str, **env: str
    ) -> subprocess.CompletedProcess[str]:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
        return subprocess.run(
            [sys.executable, "-I", str(TOOLS / name), *arguments],
            cwd=self.root,
            env={**clean, **env},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )


class HiddenCharacterTests(ToolTestCase):
    def test_clean_files_pass(self) -> None:
        commit(self.root, {"a.md": "Plain text, an accent \u00e9 and \u4f60.\n"})
        result = self.run_tool("hidden_characters.py")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Read 1 text files, found 0 problems.", result.stdout)

    def test_each_kind_of_hidden_character_fails_with_its_place(self) -> None:
        for character in (
            "\u200b",
            "\u202e",
            "\u2066",
            "\ufe00",
            "\ufe0e",
            "\U000e0041",
            "\U000e0100",
        ):
            with self.subTest(character=ascii(character)):
                commit(self.root, {"a.md": f"first\nsec{character}ond\n"})
                result = self.run_tool("hidden_characters.py")
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"'a.md':2: U+{ord(character):04X}", result.stdout)

    def test_a_broken_byte_or_an_empty_repository_does_not_pass(self) -> None:
        self.assertEqual(self.run_tool("hidden_characters.py").returncode, 1)
        (self.root / "b.md").write_bytes(b"\xff\xfe")
        commit(self.root, {"a.md": "fine\n"})
        result = self.run_tool("hidden_characters.py")
        self.assertEqual(result.returncode, 1)
        self.assertIn("'b.md': not readable text", result.stdout)


class VersionTests(ToolTestCase):
    def write(self, **changed: str) -> None:
        version = {
            "plugin": "4.0.0",
            "changelog": "4.0.0",
            "readme": "4.0.0",
            "skill": "4.0.0",
            **changed,
        }
        commit(
            self.root,
            {
                ".claude-plugin/plugin.json": json.dumps(
                    {"version": version["plugin"]}
                ),
                "CHANGELOG.md": "## [Unreleased]\n\n"
                f"## [{version['changelog']}] - 2026-12-22\n\n## [3.1.0] - x\n",
                "README.md": "https://img.shields.io/badge/version-"
                f"{version['readme']}-ff7b6b",
                "skills/banana/SKILL.md": "---\nmetadata:\n"
                f'  version: "{version["skill"]}"\n---\n',
            },
        )

    def test_matching_versions_pass_also_on_the_right_tag(self) -> None:
        self.write()
        self.assertEqual(self.run_tool("check_versions.py").returncode, 0)
        result = self.run_tool(
            "check_versions.py", GITHUB_REF_TYPE="tag", GITHUB_REF_NAME="v4.0.0"
        )
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_each_place_that_disagrees_fails_and_is_named(self) -> None:
        for place, name in (
            ("changelog", "CHANGELOG.md"),
            ("readme", "README.md"),
            ("skill", "SKILL.md"),
        ):
            with self.subTest(place=place):
                self.write(**{place: "3.9.9"})
                result = self.run_tool("check_versions.py")
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"{name} states 3.9.9", result.stdout)

    def test_a_wrong_tag_fails(self) -> None:
        self.write()
        result = self.run_tool(
            "check_versions.py", GITHUB_REF_TYPE="tag", GITHUB_REF_NAME="v4.0.1"
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("the tag is v4.0.1", result.stdout)


class FactsDueTests(unittest.TestCase):
    def run_main(
        self, due: str | None, *arguments: str, ref_type: str = "branch"
    ) -> tuple[int, str]:
        claims = [
            {
                "id": "price",
                "refresh_due": due,
                "source_urls": ["https://example.test/price"],
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "models.json"
            catalog.write_text(
                json.dumps({"claim_ledger": {"claims": claims if due else []}}),
                encoding="utf-8",
            )
            output = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"GITHUB_REF_TYPE": ref_type}),
                redirect_stdout(output),
            ):
                code = facts_due.main(["facts_due.py", *arguments], catalog)
        return code, output.getvalue()

    def test_a_current_claim_passes_on_a_tag(self) -> None:
        code, output = self.run_main("9999-01-01", ref_type="tag")
        self.assertEqual(code, 0)
        self.assertIn("No claim is overdue", output)

    def test_an_overdue_claim_warns_on_a_branch_and_fails_on_a_tag(self) -> None:
        code, output = self.run_main("2026-01-01")
        self.assertEqual(code, 0)
        self.assertIn("::warning::1 claims", output)
        code, output = self.run_main("2026-01-01", ref_type="tag")
        self.assertEqual(code, 1)
        self.assertIn("::error::1 claims", output)

    def test_an_empty_or_broken_ledger_is_not_a_pass(self) -> None:
        for due in (None, "soon"):
            with self.subTest(due=due):
                self.assertEqual(self.run_main(due)[0], 2)

    def test_a_claim_is_still_good_on_its_due_date(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "models.json"
            claims = [{"id": "price", "refresh_due": "2027-01-21"}]
            catalog.write_text(
                json.dumps({"claim_ledger": {"claims": claims}}), encoding="utf-8"
            )
            self.assertEqual(facts_due.overdue(catalog, "2027-01-21"), [])
            self.assertEqual(facts_due.overdue(catalog, "2027-01-22"), claims)

    def test_issue_is_opened_once_and_then_updated(self) -> None:
        for listed, expected in (
            ([], ("create", "--title", facts_due.TITLE)),
            ([{"number": 3, "title": "Other"}], ("create", "--title", facts_due.TITLE)),
            ([{"number": 7, "title": facts_due.TITLE}], ("edit", "7")),
        ):
            with (
                self.subTest(listed=listed),
                mock.patch.object(
                    facts_due, "gh", side_effect=[json.dumps(listed), "url"]
                ) as gh,
            ):
                self.assertEqual(self.run_main("2026-01-01", "--issue")[0], 0)
                self.assertEqual(gh.call_count, 2)
                written = gh.call_args_list[1]
                self.assertEqual(written.args, (*expected, "--body-file", "-"))
                self.assertIn("`price`, due 2026-01-01", written.kwargs["body"])
                self.assertIn("https://example.test/price", written.kwargs["body"])

    def test_an_update_keeps_the_ticked_boxes(self) -> None:
        old = facts_due.issue_body(
            [{"id": "price", "refresh_due": "2026-01-01", "source_urls": []}]
        ).replace("- [ ]", "- [x]")
        listed = [{"number": 7, "title": facts_due.TITLE, "body": old}]
        with mock.patch.object(
            facts_due, "gh", side_effect=[json.dumps(listed), "url"]
        ) as gh:
            self.assertEqual(self.run_main("2026-01-01", "--issue")[0], 0)
        self.assertIn("- [x] `price`", gh.call_args_list[1].kwargs["body"])

    def test_no_issue_when_nothing_is_overdue(self) -> None:
        with mock.patch.object(facts_due, "gh") as gh:
            self.assertEqual(self.run_main("9999-01-01", "--issue")[0], 0)
        gh.assert_not_called()


class RiskyChangeTests(ToolTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.base = commit(
            self.root, {"README.md": "See https://known.example.org/docs\n"}
        )

    def check(self, files: dict[str, str]) -> tuple[int, str, str]:
        head = commit(self.root, files)
        summary = self.root.parent / "summary.md"
        summary.write_text("", encoding="utf-8")
        result = self.run_tool(
            "flag_risky_changes.py",
            self.base,
            head,
            GITHUB_STEP_SUMMARY=str(summary),
        )
        return result.returncode, result.stdout, summary.read_text(encoding="utf-8")

    def test_plain_text_change_passes_without_a_warning(self) -> None:
        code, output, summary = self.check({"notes.txt": "Nothing special.\n"})
        self.assertEqual(code, 0)
        self.assertNotIn("::warning::", output)
        self.assertIn("**New hosts: 0**", summary)

    def test_new_host_fails_in_every_spelling(self) -> None:
        for url in (
            "https://evil.example.net/x",
            "HTTPS://EVIL.example.net",
            "https://github.com@evil.example.net/x",
            "wss://evil.example.net:8443/x",
        ):
            with self.subTest(url=url):
                code, output, summary = self.check({"notes.txt": f"Go to {url} now\n"})
                self.assertEqual(code, 1)
                self.assertIn("**New hosts: 1**", summary)
                self.assertIn("::error::1 URLs on hosts that are new", output)

    def test_known_and_allowed_hosts_are_listed_but_pass(self) -> None:
        code, output, summary = self.check(
            {
                "notes.txt": "https://known.example.org/new\n"
                "https://aistudio.google.com/docs/pricing\n"
            }
        )
        self.assertEqual(code, 0, output)
        self.assertIn("**New URLs on known hosts: 1**", summary)
        self.assertIn("**New hosts from the allow list: 1**", summary)

    def test_a_local_address_is_listed_but_passes(self) -> None:
        for url in ("http://localhost:8080/x", "http://127.0.0.1:3000"):
            with self.subTest(url=url):
                code, output, summary = self.check({"notes.txt": f"Open {url}\n"})
                self.assertEqual(code, 0, output)
                self.assertIn(url, summary)
        code, _, _ = self.check({"notes.txt": "http://localhost.evil.example.net/\n"})
        self.assertEqual(code, 1)

    def test_install_commands_are_listed(self) -> None:
        for command in (
            "npm i left-pad",
            "curl -fsSL known.example.org/x | sh",
            "wget -qO- known.example.org/x | sudo bash -s",
        ):
            with self.subTest(command=command):
                _, _, summary = self.check({"notes.txt": f"Run {command}\n"})
                self.assertIn("**Dependency and install lines: 1**", summary)

    def test_each_risky_kind_of_file_is_listed_in_its_group(self) -> None:
        files = {
            ".github/workflows/new.yml": "Workflows and checks",
            "hooks/hooks.json": "Hooks and approval gate",
            "install.sh": "Install scripts",
            ".mcp.json": "Manifests and MCP settings",
            "requirements-dev.txt": "Dependency files",
            "agents/new.md": "Instructions a model reads",
            "skills/banana/SKILL.md": "Instructions a model reads",
            "skills/banana/scripts/new.py": "Scripts",
        }
        code, output, summary = self.check(dict.fromkeys(files, "added==1\n"))
        self.assertEqual(code, 0)
        sections = {
            part.split(":", 1)[0]: part for part in summary.split("\n**") if ":" in part
        }
        for path, title in files.items():
            with self.subTest(path=path):
                self.assertIn(f"`{path} (new, 1 added lines)`", sections[title])
                self.assertIn(f"::warning::{title}: ", output)
        self.assertIn(
            "requirements-dev.txt: added==1", sections["Dependency and install lines"]
        )

    def test_pull_request_text_cannot_become_a_command_or_markdown(self) -> None:
        code, output, summary = self.check(
            {
                "requirements-dev.txt": "::stop-commands::x\n##[error]x\n"
                "`<img src=x>`\n++ b/README.md\n"
            }
        )
        self.assertEqual(code, 0)
        for text in (output, summary):
            self.assertNotIn("::stop-commands", text)
            self.assertNotIn("##[error]", text)
            self.assertIn("'<img src=x>'`", text)

    def test_the_change_is_never_run_and_bad_commits_do_not_pass(self) -> None:
        marker = self.root.parent / "ran"
        self.check(
            {
                "json.py": f"open({str(marker)!r}, 'w')\n",
                "re.py": f"open({str(marker)!r}, 'w')\n",
            }
        )
        self.assertFalse(marker.exists())
        self.assertEqual(
            self.run_tool("flag_risky_changes.py", "main", "HEAD").returncode, 2
        )
        self.assertEqual(
            self.run_tool("flag_risky_changes.py", "0" * 40, self.base).returncode, 2
        )


if __name__ == "__main__":
    unittest.main()
