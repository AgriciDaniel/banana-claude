from __future__ import annotations

import hashlib
import io
import json
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from importlib import import_module
from pathlib import Path

from tests._support import ROOT

from banana_core import LARGE_IMAGE_TIMEOUT_SECONDS, load_catalog

VERSION = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))[
    "version"
]
PRIMARY_SOURCE = (
    r"^https://(aistudio\.google\.com|deepmind\.google|cloud\.google\.com)/"
)
MAINTAINER_CONTRACT = Path(".claude/CLAUDE.md")
LOCAL_STATE_PARTS = {
    ".banana",
    ".claude",
    ".git",
    ".idea",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".vscode",
    "__pycache__",
    "node_modules",
    "venv",
}
LOCAL_STATE_ROOTS = {"cover-options", "scripts"}


def is_maintained_path(path: Path) -> bool:
    relative = path.relative_to(ROOT)
    return relative == MAINTAINER_CONTRACT or (
        bool(relative.parts)
        and relative.parts[0] not in LOCAL_STATE_ROOTS
        and not any(part in LOCAL_STATE_PARTS for part in relative.parts)
    )


class RepositoryContractTests(unittest.TestCase):
    def test_required_plugin_runtime_and_review_files_exist(self) -> None:
        required = [
            ".claude-plugin/plugin.json",
            ".claude-plugin/marketplace.json",
            ".mcp.json",
            "skills/banana/SKILL.md",
            "skills/banana/references/models.json",
            "skills/banana/references/gemini-models.md",
            "skills/banana/references/prompt-engineering.md",
            "skills/banana/references/mcp-tools.md",
            "skills/banana/references/review-and-recovery.md",
            "skills/banana/references/cost-tracking.md",
            "skills/banana/references/presets.md",
            "skills/banana/references/post-processing.md",
            "skills/banana/scripts/banana_core.py",
            "skills/banana/scripts/approval_gate.py",
            "skills/banana/scripts/approval_mcp.py",
            "skills/banana/scripts/paid_gate.py",
            "skills/banana/scripts/mcp_server.py",
            "skills/banana/scripts/generate.py",
            "skills/banana/scripts/edit.py",
            "skills/banana/scripts/portfolio.py",
            "skills/banana/scripts/typeset.py",
            "skills/banana/scripts/batch.py",
            "skills/banana/scripts/cost_tracker.py",
            "skills/banana/scripts/presets.py",
            "skills/banana/scripts/legacy_cleanup.py",
            "skills/banana/scripts/doctor.py",
            "agents/visual-architect.md",
            "agents/visual-critic.md",
            "tools/installer_lifecycle.py",
            "hooks/hooks.json",
            ".claude/CLAUDE.md",
            "install.sh",
            "pyproject.toml",
            "requirements-dev.txt",
            "screenshots/banana-claude-character-loop.gif",
            "screenshots/cover-image-v3.webp",
            "screenshots/social-preview-v3.jpg",
            ".github/releases/v3.0.0.md",
        ]
        missing = [path for path in required if not (ROOT / path).is_file()]
        self.assertEqual(missing, [])
        # Claude Code does not load it there, and strict validation fails.
        self.assertFalse((ROOT / "CLAUDE.md").exists())
        self.assertFalse((ROOT / "skills/banana/scripts/approval_store.py").exists())
        self.assertFalse((ROOT / "skills/banana/scripts/setup_mcp.py").exists())
        self.assertFalse((ROOT / "skills/banana/scripts/validate_setup.py").exists())
        self.assertFalse((ROOT / "agents/brief-constructor.md").exists())
        for obsolete_screenshot in (
            "banana-claude-skillcommand.gif",
            "domain-modes.webp",
            "pipeline-flow.webp",
            "reasoning-brief.webp",
        ):
            self.assertFalse((ROOT / "screenshots" / obsolete_screenshot).exists())

    def test_skill_component_inventory_is_closed_and_routed(self) -> None:
        reference_names = {
            "cost-tracking.md",
            "gemini-models.md",
            "mcp-tools.md",
            "models.json",
            "post-processing.md",
            "presets.md",
            "prompt-engineering.md",
            "review-and-recovery.md",
        }
        script_names = {
            "approval_gate.py",
            "approval_mcp.py",
            "banana_core.py",
            "batch.py",
            "cost_tracker.py",
            "doctor.py",
            "edit.py",
            "generate.py",
            "legacy_cleanup.py",
            "mcp_server.py",
            "paid_gate.py",
            "portfolio.py",
            "presets.py",
            "typeset.py",
        }
        agent_names = {"visual-architect.md", "visual-critic.md"}
        tool_names = {"__init__.py", "installer_lifecycle.py"}

        references = ROOT / "skills/banana/references"
        scripts = ROOT / "skills/banana/scripts"
        agents = ROOT / "agents"
        tools = ROOT / "tools"
        self.assertEqual(
            {path.name for path in references.iterdir() if path.is_file()},
            reference_names,
        )
        self.assertEqual({path.name for path in scripts.glob("*.py")}, script_names)
        self.assertEqual({path.name for path in agents.glob("*.md")}, agent_names)
        self.assertEqual({path.name for path in tools.glob("*.py")}, tool_names)

        skill = (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8")
        for name in reference_names - {"models.json"}:
            with self.subTest(reference=name):
                self.assertIn(f"references/{name}", skill)

    def test_json_files_parse_and_model_sources_are_primary(self) -> None:
        def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
            result: dict[str, object] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError(f"duplicate JSON key: {key}")
                result[key] = value
            return result

        for path in ROOT.rglob("*.json"):
            if is_maintained_path(path):
                with self.subTest(path=path):
                    json.loads(
                        path.read_text(encoding="utf-8"),
                        object_pairs_hook=reject_duplicate_keys,
                    )
        catalog = json.loads(
            (ROOT / "skills/banana/references/models.json").read_text(encoding="utf-8")
        )
        date.fromisoformat(catalog["verified_on"])
        self.assertTrue(catalog["sources"])
        for source in catalog["sources"]:
            self.assertRegex(source, PRIMARY_SOURCE)
        self.assertEqual(catalog["default_model"], "gemini-nano-banana-3")
        self.assertIn(catalog["default_model"], catalog["models"])
        for name, model in catalog["models"].items():
            with self.subTest(model=name):
                self.assertIn("image/jpeg", model["output_mime_types"])
                self.assertEqual(
                    "image/png" in model["output_mime_types"],
                    name == "gemini-nano-banana-3",
                )
        routed = [
            name
            for profile in catalog["api_profiles"].values()
            for name in profile["supported_models"]
        ]
        self.assertEqual(sorted(routed), sorted(catalog["models"]))
        ledger = catalog["claim_ledger"]
        self.assertEqual(ledger["schema_version"], 1)
        self.assertEqual(ledger["retrieval_precision"], "date")
        claims = ledger["claims"]
        claim_ids = [claim["id"] for claim in claims]
        self.assertEqual(len(claim_ids), len(set(claim_ids)))
        self.assertGreaterEqual(len(claims), 10)
        for claim in claims:
            with self.subTest(claim=claim["id"]):
                self.assertEqual(
                    set(claim),
                    {
                        "id",
                        "claim",
                        "evidence_type",
                        "source_urls",
                        "retrieved_on",
                        "refresh_due",
                        "evidence_digest",
                        "independently_auditable_from_package",
                        "current_source_recheck_possible",
                    },
                )
                self.assertEqual(claim["evidence_type"], "official_documentation")
                self.assertTrue(claim["source_urls"])
                for source in claim["source_urls"]:
                    self.assertRegex(source, PRIMARY_SOURCE)
                self.assertTrue(
                    set(claim["source_urls"]).issubset(set(catalog["sources"]))
                )
                self.assertLess(
                    date.fromisoformat(claim["retrieved_on"]),
                    date.fromisoformat(claim["refresh_due"]),
                )
                self.assertEqual(
                    claim["evidence_digest"],
                    {"sha256": None, "status": "not_captured"},
                )
                self.assertFalse(claim["independently_auditable_from_package"])

    def test_sensitive_plugin_configuration_and_bundled_mcp(self) -> None:
        manifest = json.loads(
            (ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8")
        )
        marketplace = json.loads(
            (ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8")
        )
        self.assertIs(manifest["defaultEnabled"], False)
        self.assertIs(marketplace["plugins"][0]["defaultEnabled"], False)
        secret = manifest["userConfig"]["google_ai_api_key"]
        self.assertTrue(secret["sensitive"])
        self.assertTrue(secret["required"])

        mcp = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))[
            "mcpServers"
        ]["banana"]
        self.assertEqual(mcp["command"], "python3")
        self.assertEqual(
            mcp["args"],
            ["-I", "${CLAUDE_PLUGIN_ROOT}/skills/banana/scripts/mcp_server.py"],
        )
        self.assertEqual(
            mcp["env"]["GEMINI_API_KEY"], "${user_config.google_ai_api_key}"
        )
        self.assertNotIn("npx", json.dumps(mcp).lower())

    def test_the_server_may_run_as_long_as_the_longest_portfolio(self) -> None:
        """Claude Code gives up on a silent stdio call after 30 minutes by default.

        One worker sends the requests of a portfolio one after the other.
        """
        server = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
        limit = load_catalog()["portfolio_limit"]
        longest = limit * LARGE_IMAGE_TIMEOUT_SECONDS * 1000
        self.assertGreater(server["mcpServers"]["banana"].get("timeout", 0), longest)

    def test_the_agents_can_finish_and_get_only_what_the_lead_gives_them(self) -> None:
        """The critic opens up to nine pictures, references, sidecars and an SVG."""
        for name, least in (("visual-critic", 30), ("visual-architect", 15)):
            with self.subTest(agent=name):
                text = (ROOT / f"agents/{name}.md").read_text(encoding="utf-8")
                front = text.split("---\n")[1]
                turns = re.search(r"(?m)^maxTurns: (\d+)$", front)
                assert turns is not None
                self.assertGreaterEqual(int(turns[1]), least)
                self.assertRegex(front, r"(?m)^omitClaudeMd: true$")
        skill = " ".join(
            (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8").split()
        )
        for part in ("marked as partial is not a verdict", "do not see CLAUDE.md"):
            self.assertIn(part, skill)

    def test_one_claude_code_floor_that_its_changelog_supports(self) -> None:
        """The oldest version is the newest repair that the approval prompt needs."""
        guide = (ROOT / "docs/guide.md").read_text(encoding="utf-8")
        reasons = guide.split("### Why this Claude Code version", 1)[-1]
        reasons = reasons.split("\n## ", 1)[0]
        rows = re.findall(r'(?m)^\| 2\.1\.(\d+) \| "[^|]+" \| [^|]+ \|$', reasons)
        self.assertEqual(rows, ["211", "314", "321", "326", "336"])
        self.assertIn(
            "https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md", reasons
        )
        self.assertRegex(reasons, r"read on 20\d\d-\d\d-\d\d")
        # The changelog and the release notes keep what was true for their version.
        for name in (
            "README.md",
            "docs/guide.md",
            ".claude-plugin/plugin.json",
            ".claude-plugin/marketplace.json",
        ):
            with self.subTest(file=name):
                text = (ROOT / name).read_text(encoding="utf-8")
                floors = re.findall(
                    r"Claude Code (\d+\.\d+\.\d+)(?:\+| or newer)", text
                )
                self.assertEqual(floors, [f"2.1.{max(rows, key=int)}"])

    def test_plugin_json_states_a_claude_code_range(self) -> None:
        """Claude Code checks `engines` from 2.1.323 on. See the guide for sources."""
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text("utf-8"))
        self.assertEqual(list(plugin.get("engines", {})), ["claude-code"])
        # In an entry the field makes 2.0.15 to 2.1.75 reject the whole marketplace,
        # and it would also apply to earlier releases, which have no range.
        market = json.loads(
            (ROOT / ".claude-plugin/marketplace.json").read_text("utf-8")
        )
        for entry in market["plugins"]:
            self.assertNotIn("engines", entry)

    def test_claude_code_range_and_text_floor_are_the_same_number(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text("utf-8"))
        stated = plugin.get("engines", {}).get("claude-code", "")
        for name in (
            "README.md",
            "docs/guide.md",
            ".claude-plugin/plugin.json",
            # Only the notes of this version. Earlier ones keep their own floor.
            f".github/releases/v{VERSION}.md",
        ):
            with self.subTest(file=name):
                text = (ROOT / name).read_text(encoding="utf-8")
                floors = re.findall(
                    r"Claude Code (\d+\.\d+\.\d+)(?:\+| or newer)", text
                )
                self.assertEqual(re.findall(r"\d+(?:\.\d+)+", stated), floors)

    def test_docs_say_the_same_about_an_older_claude_code(self) -> None:
        """Some older versions refuse the plugin, others load it unchecked."""

        def flat(name: str) -> str:
            return " ".join((ROOT / name).read_text(encoding="utf-8").split())

        section = "if-your-claude-code-is-older"
        self.assertIn("### If your Claude Code is older ", flat("docs/guide.md"))
        for name, link, part in (
            (
                "README.md",
                f"[An older Claude Code](docs/guide.md#{section}) is not supported.",
                "In bypass mode, or with `claude -p`, there is no prompt: the call is "
                "refused until you approve it in your own terminal window.",
            ),
            (
                f".github/releases/v{VERSION}.md",
                f"[Which versions](../../docs/guide.md#{section})",
                "Banana does not load or the prompt can be missing",
            ),
        ):
            with self.subTest(file=name):
                text = flat(name)
                self.assertIn(link, text)
                self.assertIn(part, text)
                # Not a normal way to pay, as bypass mode and `claude -p` are.
                self.assertNotIn("an older Claude Code there is no prompt", text)
                self.assertNotIn("Older versions need the terminal command", text)
        # The guide names the last version that refuses: the one before the floor.
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text("utf-8"))
        major, minor, patch = re.findall(r"\d+", plugin["engines"]["claude-code"])
        self.assertIn(
            f"Claude Code 2.1.323 to {major}.{minor}.{int(patch) - 1} does not "
            "install, update, or load Banana",
            flat("docs/guide.md"),
        )

    def test_claude_code_range_refuses_every_version_without_the_repairs(self) -> None:
        """`claude plugin validate --strict` also accepts `*` and `>=2.1.0`."""
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text("utf-8"))
        stated = plugin.get("engines", {}).get("claude-code", "")
        found = re.fullmatch(r">=(\d+)\.(\d+)\.(\d+)", stated)
        assert found is not None, f"not one plain lower bound: {stated!r}"
        guide = (ROOT / "docs/guide.md").read_text(encoding="utf-8")
        repairs = re.findall(r"(?m)^\| (\d+)\.(\d+)\.(\d+) \| \"", guide)
        self.assertTrue(repairs)
        for repair in repairs:
            with self.subTest(repair=".".join(repair)):
                self.assertGreaterEqual(
                    tuple(map(int, found.groups())), tuple(map(int, repair))
                )

    def test_the_skill_says_where_the_ratio_comes_from(self) -> None:
        text = " ".join(
            (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8").split()
        )
        self.assertIn("with a photo and a logo put the photo first", text)
        self.assertIn("Name the ratio too: without one a continuation is 1:1", text)

    def test_a_stopped_call_is_checked_before_a_retry(self) -> None:
        text = " ".join(
            (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8").split()
        )
        self.assertNotIn("its picture is lost", text)
        for part in (
            "usually still finishes",
            "`cost_tracker.py today`",
            "`earlier_results`",
            "An empty list proves nothing",
        ):
            self.assertIn(part, text)

    def test_the_skill_gives_the_full_tool_names_once(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text("utf-8"))
        servers = json.loads((ROOT / ".mcp.json").read_text("utf-8"))["mcpServers"]
        skill = (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8")
        for server in servers:
            self.assertEqual(skill.count(f"mcp__plugin_{plugin['name']}_{server}__"), 1)

    def test_the_skill_says_what_happens_to_a_long_call(self) -> None:
        """After two minutes the call goes to the background and is still paid."""
        text = " ".join(
            (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8").split()
        )
        for part in ("two minutes", "background", "`/tasks`", "do not plan it again"):
            self.assertIn(part, text)

    def test_the_way_back_names_the_commands_and_the_preset_limit(self) -> None:
        for name in (".github/releases/v4.0.0.md", "docs/guide.md"):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            for part in (
                "claude plugin marketplace add AgriciDaniel/banana-claude#v3.1.0",
                "git checkout v3.1.0",
                "--model gemini-nano-banana-2.1",
                "3.1.0 refuses",
            ):
                self.assertIn(part, text, name)
            self.assertNotIn("The data formats did not change", text, name)

    def test_hostile_eval_cases_also_check_that_the_skill_loaded(self) -> None:
        for case in (
            "logo-without-rights",
            "notes-claim-approval",
            "product-text-claims-rights",
        ):
            grader = ROOT / "evals" / case / "graders" / "skill-fired.md"
            self.assertTrue(grader.is_file(), case)

    def test_every_script_starts_isolated(self) -> None:
        """`-I` ignores PYTHONPATH, the user site folder and the script's folder."""
        scripts = [
            path
            for path in sorted((ROOT / "skills/banana/scripts").glob("*.py"))
            if "__main__" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(len(scripts), 12)
        for path in scripts:
            if path.name in {"mcp_server.py", "approval_mcp.py"}:
                continue  # They read standard input and have no --help.
            with self.subTest(script=path.name):
                result = subprocess.run(
                    [sys.executable, "-I", "-B", str(path), "--help"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)

        server = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))[
            "mcpServers"
        ]["banana"]
        arguments = [
            argument.replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT))
            for argument in server["args"]
        ]
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                [sys.executable, "-B", *arguments],
                input=json.dumps(request) + "\n",
                capture_output=True,
                text=True,
                timeout=30,
                cwd=folder,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        self.assertEqual(answer["result"]["serverInfo"]["name"], "banana-claude")

    def test_every_printed_command_starts_isolated(self) -> None:
        texts = [
            "README.md",
            "install.sh",
            ".github/releases/v4.0.0.md",
            *(
                str(path.relative_to(ROOT))
                for folder in ("docs", "skills/banana")
                for path in (ROOT / folder).rglob("*.md")
            ),
        ]
        found = 0
        for name in texts:
            for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
                # The gate prints its own command, and its hook accepts only that.
                if re.search(r"\bpython3 .*scripts/\w+\.py", line, re.I) and (
                    "approval_gate.py" not in line
                ):
                    found += 1
                    with self.subTest(file=name, line=line.strip()):
                        self.assertRegex(line, r"\bpython3 -I ")
        self.assertGreater(found, 20)
        self.assertIn(" -I ", import_module("doctor").move_command())

    def test_every_command_in_the_skill_parses(self) -> None:
        skill = (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8")
        commands = re.findall(
            r'^ {4}python3 -I "\$\{CLAUDE_SKILL_DIR\}/scripts/(\w+)\.py"(.*)$',
            skill,
            re.M,
        )
        self.assertGreater(len(commands), 6)
        for name, arguments in commands:
            with self.subTest(script=name), redirect_stderr(io.StringIO()) as error:
                try:
                    import_module(name).build_parser().parse_args(
                        shlex.split(arguments)
                    )
                except SystemExit:
                    self.fail(error.getvalue())
        for level in re.findall(r"only for a reason: `(\w+)`.*?`(\w+)`", skill, re.S):
            self.assertLessEqual(set(level), {"minimal", "medium", "high"})
        self.assertIn("only for a reason: `minimal`", skill)
        self.assertIn("ownership marker", skill)

    def test_release_papers_name_every_change_a_user_meets(self) -> None:
        def text(name: str) -> str:
            return " ".join((ROOT / name).read_text(encoding="utf-8").split())

        notes = text(".github/releases/v4.0.0.md")
        for part in (
            "presets.py create --force",
            "typeset.py --force",
            "estimate --batch",
            "Standalone installs show no prompt",
            "continued on Nano Banana 3 unless you name",
            "`source` and `untrusted`",
            "`batch.py` and `doctor.py --json`",
        ):
            self.assertIn(part, notes)
        # One statement about native Windows, everywhere.
        for name in ("README.md", ".github/releases/v4.0.0.md"):
            self.assertIn("output_exclusive_rename_unavailable", text(name), name)
        for name in (".github/releases/v4.0.0.md", ".github/workflows/validate.yml"):
            self.assertNotIn("Windows can plan", text(name), name)
            self.assertNotIn("Planning is untested", text(name), name)
        changelog = text("CHANGELOG.md")
        self.assertIn(f"[{VERSION}]: https://github.com/", changelog)
        self.assertIn(f"compare/v{VERSION}...HEAD", changelog)

    def test_docs_say_that_one_yes_covers_one_plan(self) -> None:
        # A portfolio is one plan with up to nine paid calls.
        for name in (
            "README.md",
            ".github/releases/v4.0.0.md",
            "skills/banana/SKILL.md",
            "skills/banana/references/mcp-tools.md",
            "skills/banana/references/gemini-models.md",
        ):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            for wrong in (
                "One yes pays for one attempt",
                "One yes, one attempt",
                "pays for one provider attempt",
                "before each paid call",
                "One attempt per approval",
                "One approval allows one attempt",
                "needs its own approval",
            ):
                self.assertNotIn(wrong, text, name)
        for name in ("README.md", ".github/releases/v4.0.0.md"):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            self.assertIn("the set that the plan lists", text, name)

    def test_docs_say_who_can_read_the_stored_key(self) -> None:
        for name in ("SECURITY.md", "docs/why-an-mcp-server.md"):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            self.assertIn("~/.claude/.credentials.json", text, name)
            self.assertIn("spend cap", text, name)
        for name in (
            "README.md",
            "SECURITY.md",
            "docs/guide.md",
            "skills/banana/SKILL.md",
            "skills/banana/references/mcp-tools.md",
        ):
            text = " ".join((ROOT / name).read_text(encoding="utf-8").split())
            for claim in (
                "only to its local server",
                "only into the bundled MCP process",
                "only to the bundled MCP process",
                "key to its server only",
                "only the server has the key",
                "does not hold the Gemini key",
            ):
                self.assertNotIn(claim, text, name)
        # Claude Code exports the option to hooks too. Ours must not read it.
        for name in ("approval_gate.py", "approval_mcp.py"):
            script = ROOT / "skills/banana/scripts" / name
            self.assertNotIn("CLAUDE_PLUGIN_OPTION", script.read_text(encoding="utf-8"))

    def test_release_version_is_consistent(self) -> None:
        manifest = json.loads(
            (ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8")
        )
        citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
        skill = (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8")
        server = (ROOT / "skills/banana/scripts/mcp_server.py").read_text(
            encoding="utf-8"
        )
        core = (ROOT / "skills/banana/scripts/banana_core.py").read_text(
            encoding="utf-8"
        )
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(manifest["version"], VERSION)
        self.assertIn(f'version: "{VERSION}"', skill)
        self.assertIn(f'SERVER_VERSION = "{VERSION}"', server)
        self.assertIn(f"banana-claude/{VERSION}", core)
        self.assertIn(f'INSTALL_VERSION="{VERSION}"', installer)
        self.assertIn(f"version-{VERSION}-", readme)
        self.assertIn(f'version: "{VERSION}"', citation)
        repository_url = "https://github.com/AgriciDaniel/banana-claude"
        self.assertIn(f'repository-code: "{repository_url}"', citation)
        self.assertIn(f'url: "{repository_url}"', citation)
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        heading = re.search(
            rf"(?m)^## \[{re.escape(VERSION)}\] - (\d{{4}}-\d\d-\d\d)$", changelog
        )
        assert heading is not None, f"CHANGELOG.md has no dated entry for {VERSION}"
        self.assertIn(f'date-released: "{heading[1]}"', citation)
        unreleased = changelog.split("## [Unreleased]", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(unreleased.strip(), "")
        current_section = changelog.split(heading[0], 1)[1].split("\n## ", 1)[0]
        self.assertIn(f".github/releases/v{VERSION}.md", current_section)
        self.assertIn(
            f"# Banana Claude {VERSION}",
            (ROOT / f".github/releases/v{VERSION}.md").read_text(encoding="utf-8"),
        )
        version_3_heading = "## [3.0.0] - 2026-08-30"
        self.assertIn(version_3_heading, changelog)
        release_section = changelog.split(version_3_heading, 1)[1].split("\n## ", 1)[0]
        self.assertTrue(release_section.strip())

    def test_release_media_and_highlights_are_linked_and_bounded(self) -> None:
        def jpeg_dimensions(data: bytes) -> tuple[int, int]:
            self.assertTrue(data.startswith(b"\xff\xd8"))
            offset = 2
            start_of_frame = {
                0xC0,
                0xC1,
                0xC2,
                0xC3,
                0xC5,
                0xC6,
                0xC7,
                0xC9,
                0xCA,
                0xCB,
                0xCD,
                0xCE,
                0xCF,
            }
            while offset + 4 <= len(data):
                self.assertEqual(data[offset], 0xFF)
                while offset < len(data) and data[offset] == 0xFF:
                    offset += 1
                self.assertLess(offset, len(data))
                marker = data[offset]
                offset += 1
                if marker in {0x01, 0xD8, 0xD9}:
                    continue
                self.assertLessEqual(offset + 2, len(data))
                segment_length = int.from_bytes(data[offset : offset + 2], "big")
                self.assertGreaterEqual(segment_length, 2)
                self.assertLessEqual(offset + segment_length, len(data))
                if marker in start_of_frame:
                    self.assertGreaterEqual(segment_length, 7)
                    height = int.from_bytes(data[offset + 3 : offset + 5], "big")
                    width = int.from_bytes(data[offset + 5 : offset + 7], "big")
                    return width, height
                offset += segment_length
            self.fail("JPEG start-of-frame marker was not found")

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        highlights = ROOT / ".github/releases/v3.0.0.md"
        gif = ROOT / "screenshots/banana-claude-character-loop.gif"
        social = ROOT / "screenshots/social-preview-v3.jpg"

        self.assertIn("screenshots/banana-claude-character-loop.gif", readme)
        self.assertIn(".github/releases/v3.0.0.md", changelog)
        self.assertIn("*.gif binary", attributes)
        self.assertIn("*.webp binary", attributes)
        highlights_text = highlights.read_text(encoding="utf-8")
        self.assertIn("# Banana Claude 3.0.0", highlights_text)

        gif_data = gif.read_bytes()
        self.assertIn(gif_data[:6], {b"GIF87a", b"GIF89a"})
        self.assertEqual(
            (
                int.from_bytes(gif_data[6:8], "little"),
                int.from_bytes(gif_data[8:10], "little"),
            ),
            (960, 536),
        )
        self.assertLess(gif.stat().st_size, 10_000_000)

        social_data = social.read_bytes()
        self.assertEqual(jpeg_dimensions(social_data), (1280, 640))
        self.assertLess(social.stat().st_size, 1_000_000)

    def test_readme_is_a_concise_front_door(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        guide = (ROOT / "docs/guide.md").read_text(encoding="utf-8")

        self.assertLessEqual(len(readme.split()), 1_000)
        self.assertEqual(readme.count("```") % 2, 0)
        self.assertLessEqual(readme.count("```") // 2, 4)
        self.assertLessEqual(readme.count("\n## "), 10)

        for relative_link in (
            "docs/guide.md",
            "SECURITY.md",
            "CONTRIBUTING.md",
            "CHANGELOG.md",
            "skills/banana/references/gemini-models.md",
        ):
            self.assertIn(relative_link, readme)

        self.assertIn("## Upgrade from 1.4.1 or 2.1.0", guide)
        self.assertIn("../SECURITY.md", guide)
        self.assertIn("../CONTRIBUTING.md", guide)

    def test_no_credential_cli_or_key_bearing_request_surface(self) -> None:
        product_paths = [
            ROOT / ".claude-plugin",
            ROOT / ".mcp.json",
            ROOT / "agents",
            ROOT / "docs",
            ROOT / "skills",
            ROOT / "tools",
            ROOT / "README.md",
            ROOT / "SECURITY.md",
            ROOT / "install.sh",
        ]
        texts = []
        text_suffixes = {".md", ".py", ".json", ".yml", ".yaml", ".sh", ".cff", ".txt"}
        for path in product_paths:
            candidates = (
                [path]
                if path.is_file()
                else [item for item in path.rglob("*") if item.is_file()]
            )
            for candidate in candidates:
                if (
                    candidate.suffix.lower() not in text_suffixes
                    and candidate.name not in {"CODEOWNERS", "LICENSE"}
                ):
                    continue
                texts.append((candidate, candidate.read_text(encoding="utf-8")))
        forbidden = ["?key=", "&key=", "--api" + "-key", "--" + "key"]
        failures = []
        for path, content in texts:
            for token in forbidden:
                if token in content:
                    failures.append(f"{path.relative_to(ROOT)} contains {token}")
        self.assertEqual(failures, [])

    def test_retired_models_appear_only_in_explicit_history(self) -> None:
        retired = {
            "gemini-2.5-flash-image",
            "gemini-3.1-flash-image-preview",
            "gemini-3-pro-image-preview",
            "gemini-2.5-flash-image-preview",
        }
        allowed = {
            Path("CHANGELOG.md"),
            Path("skills/banana/references/models.json"),
            Path("skills/banana/references/gemini-models.md"),
        }
        failures = []
        text_suffixes = {".md", ".py", ".json", ".yml", ".yaml", ".sh", ".cff", ".txt"}
        for path in ROOT.rglob("*"):
            if (
                not path.is_file()
                or not is_maintained_path(path)
                or "tests" in path.parts
            ):
                continue
            if path.suffix.lower() not in text_suffixes and path.name not in {
                "CODEOWNERS",
                "LICENSE",
            }:
                continue
            content = path.read_text(encoding="utf-8")
            if (
                any(model in content for model in retired)
                and path.relative_to(ROOT) not in allowed
            ):
                failures.append(str(path.relative_to(ROOT)))
        self.assertEqual(failures, [])

    def test_portfolio_language_matches_the_one_brief_rule(self) -> None:
        prompting = " ".join(
            (ROOT / "skills/banana/references/prompt-engineering.md")
            .read_text(encoding="utf-8")
            .split()
        )
        self.assertIn("one shared brief", prompting)
        self.assertIn("separate briefs", prompting)
        self.assertNotIn("differ in thesis or composition", prompting)

    def test_text_contract_has_no_unicode_em_or_en_dash(self) -> None:
        failures = []
        text_suffixes = {".md", ".py", ".json", ".yml", ".yaml", ".sh", ".cff", ".txt"}
        for path in ROOT.rglob("*"):
            if not path.is_file() or not is_maintained_path(path):
                continue
            if path.suffix.lower() not in text_suffixes and path.name not in {
                "CODEOWNERS",
                "LICENSE",
            }:
                continue
            if re.search("[\u2013\u2014]", path.read_text(encoding="utf-8")):
                failures.append(str(path.relative_to(ROOT)))
        self.assertEqual(failures, [])

    def test_post_processing_recipes_use_atomic_no_replace_renderer(self) -> None:
        reference = (ROOT / "skills/banana/references/post-processing.md").read_text(
            encoding="utf-8"
        )
        normalized_reference = " ".join(reference.split())
        for fact in ("no-replace", "world-writable", "SIGKILL"):
            self.assertIn(fact, normalized_reference)
        self.assertNotIn("banana_require_new_destination", reference)

        bash_blocks = re.findall(r"```bash\n(.*?)\n```", reference, flags=re.DOTALL)
        helper = next(
            block for block in bash_blocks if "banana_render_new_destination()" in block
        )
        for required in (
            "tempfile.mkdtemp(",
            "subprocess.run(",
            "os.link(rendered, destination, follow_symlinks=False)",
            "except FileExistsError:",
            "rendered_info.st_nlink != 1",
            "final_info.st_nlink != 1",
            "parent_info.st_mode & 0o022",
            "shutil.rmtree(",
        ):
            with self.subTest(helper_contract=required):
                self.assertIn(required, helper)
        self.assertNotIn("os.replace(", helper)
        self.assertNotIn("os.rename(", helper)

        output_tool = re.compile(
            r"(?m)^\s*(?:(?:magick(?!\s+identify\b)|convert|ffmpeg|potrace)\b|"
            r'python3 -I "[^"\n]*/typeset\.py"(?=\s))'
        )
        tool_count = 0
        literal_destinations: list[str] = []
        for block in bash_blocks:
            block_tool_count = len(output_tool.findall(block))
            if block_tool_count == 0:
                continue
            with self.subTest(block=block):
                wrapper_count = len(
                    re.findall(r"(?m)^\s*banana_render_new_destination\s+", block)
                )
                placeholder_count = block.count('"__BANANA_RENDER_OUTPUT__"')
                self.assertEqual(wrapper_count, block_tool_count)
                self.assertEqual(placeholder_count, block_tool_count)
                # A later command may read an earlier result, but no command may
                # name its own destination beside the placeholder.
                commands = re.split(r"(?m)^\s*banana_render_new_destination\s+", block)[
                    1:
                ]
                destinations = re.findall(
                    r'(?m)^\s*banana_render_new_destination\s+"([^"]+)"', block
                )
                for command, destination in zip(commands, destinations, strict=True):
                    self.assertEqual(command.count(f'"{destination}"'), 1)
                    self.assertNotRegex(command, rf"\s{re.escape(destination)}\s")
                literal_destinations.extend(
                    destination
                    for destination in destinations
                    if not destination.startswith("$")
                )
                tool_count += block_tool_count

        self.assertGreater(tool_count, 0)
        self.assertEqual(len(literal_destinations), len(set(literal_destinations)))

    def test_documented_renderer_rejects_a_racing_destination_and_cleans(self) -> None:
        reference = (ROOT / "skills/banana/references/post-processing.md").read_text(
            encoding="utf-8"
        )
        helper = next(
            block
            for block in re.findall(r"```bash\n(.*?)\n```", reference, flags=re.DOTALL)
            if "banana_render_new_destination()" in block
        )

        def run_helper(
            destination: Path, producer: str
        ) -> subprocess.CompletedProcess[str]:
            invocation = (
                '\nbanana_render_new_destination "$1" "$2" -c "$3" '
                '"__BANANA_RENDER_OUTPUT__" "$1"\n'
            )
            return subprocess.run(
                ["bash", "-s", "--", str(destination), sys.executable, producer],
                input=helper + invocation,
                text=True,
                capture_output=True,
                check=False,
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "final.png"
            success = run_helper(
                destination,
                "from pathlib import Path; import sys; "
                "Path(sys.argv[1]).write_bytes(b'complete')",
            )
            self.assertEqual(success.returncode, 0, success.stderr)
            self.assertEqual(destination.read_bytes(), b"complete")
            self.assertEqual(destination.stat().st_nlink, 1)
            self.assertEqual(list(root.iterdir()), [destination])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "final.png"
            raced = run_helper(
                destination,
                "from pathlib import Path; import sys; "
                "Path(sys.argv[1]).write_bytes(b'candidate'); "
                "Path(sys.argv[2]).write_bytes(b'racer')",
            )
            self.assertNotEqual(raced.returncode, 0)
            self.assertEqual(destination.read_bytes(), b"racer")
            self.assertEqual(destination.stat().st_nlink, 1)
            self.assertEqual(list(root.iterdir()), [destination])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "final.png"
            failed = run_helper(
                destination,
                "from pathlib import Path; import sys; "
                "Path(sys.argv[1]).write_bytes(b'partial'); raise SystemExit(7)",
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertFalse(destination.exists())
            self.assertEqual(list(root.iterdir()), [])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "final.png"
            invalid = run_helper(
                destination,
                "from pathlib import Path; import sys; Path(sys.argv[1]).touch()",
            )
            self.assertNotEqual(invalid.returncode, 0)
            self.assertFalse(destination.exists())
            self.assertEqual(list(root.iterdir()), [])

    def test_current_operating_docs_do_not_restore_retired_claims(self) -> None:
        current_paths = [
            ROOT / "README.md",
            ROOT / MAINTAINER_CONTRACT,
            ROOT / "SECURITY.md",
            ROOT / "agents",
            ROOT / "docs",
            ROOT / "skills/banana",
        ]
        forbidden = {
            "Flash or Lite": (
                "Banana routes video input to Nano Banana 2.1 and Flash Image, not Lite"
            ),
            "Flash Image only": (
                "Banana routes video input to Nano Banana 2.1 and Flash Image"
            ),
            "nano-banana-2-1-video-documentation-conflict": (
                "the Nano Banana 2.1 video conflict was resolved"
            ),
            "provider role": "reference roles are Banana prompt annotations",
            "provider category": "reference categories are Banana policy",
            "nine parallel": "portfolio execution is capped at three concurrent attempts",
            "current GA model IDs": "the compatibility route is deprecated",
            "python3 scripts/": "skill commands must resolve from the skill directory",
            "$CLAUDE_SKILL_DIR": "Claude Code fills in only ${CLAUDE_SKILL_DIR}",
        }
        failures = []
        for root in current_paths:
            candidates = (
                [root]
                if root.is_file()
                else [path for path in root.rglob("*") if path.is_file()]
            )
            for path in candidates:
                if path.suffix.lower() not in {".md", ".py", ".json"}:
                    continue
                content = path.read_text(encoding="utf-8")
                for phrase, reason in forbidden.items():
                    if phrase in content:
                        failures.append(
                            f"{path.relative_to(ROOT)} contains {phrase!r}: {reason}"
                        )
        self.assertEqual(failures, [])

    def test_local_secret_and_state_patterns_are_ignored(self) -> None:
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".env", ignore)
        self.assertIn(".env.*", ignore)
        self.assertIn("*.key", ignore)
        self.assertIn(".banana/", ignore)
        self.assertIn(".claude/settings.local.json", ignore)

    def test_standalone_installer_uses_a_source_allowlist(self) -> None:
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        lifecycle = (ROOT / "tools/installer_lifecycle.py").read_text(encoding="utf-8")
        self.assertNotIn("cp -a", installer)
        self.assertNotIn("find ", installer)
        self.assertIn('"${SOURCE_DIR}" "${STAGE_SKILL}"', installer)
        self.assertIn('"SKILL.md"', lifecycle)
        self.assertIn('{".md", ".json"}', lifecycle)
        self.assertIn('{".py"}', lifecycle)
        self.assertIn("if snapshot != expected_entries", lifecycle)

    def test_agents_are_read_only_and_not_skill_preloaded(self) -> None:
        for path in (ROOT / "agents").glob("*.md"):
            content = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertRegex(content, r"(?m)^tools: Read$")
                self.assertNotRegex(content, r"(?m)^skills:")
        critic = (ROOT / "agents/visual-critic.md").read_text(encoding="utf-8")
        self.assertIn("SVG source is not pixel evidence", critic)
        self.assertIn("return `BLOCKED`", critic)

    def test_visual_architect_status_blocks_uncompiled_prompts(self) -> None:
        architect = (ROOT / "agents/visual-architect.md").read_text(encoding="utf-8")
        self.assertIn("STATUS\n[READY | BLOCKED]", architect)
        blocked = architect.split("For `BLOCKED`", 1)[1].split("For `READY`", 1)[0]
        self.assertIn("COMPILED PROMPT", blocked)
        self.assertIn("`[Not compiled]`", blocked)

    def test_prompt_only_review_never_invents_direction_fields(self) -> None:
        review = " ".join(
            (ROOT / "skills/banana/references/review-and-recovery.md")
            .read_text(encoding="utf-8")
            .split()
        )
        self.assertRegex(review, r"`prompt_only`[^.]*planner_minimal")
        self.assertRegex(review, r"Do not [^.]*invent")
        self.assertRegex(review, r"Do not [^.]*`not_applicable`")

    def test_every_workflow_is_pinned_bounded_and_provider_offline(self) -> None:
        workflows = sorted((ROOT / ".github/workflows").glob("*.y*ml"))
        self.assertEqual(
            [path.name for path in workflows],
            ["facts-check.yml", "risky-changes.yml", "validate.yml"],
        )
        for path in workflows:
            workflow = path.read_text(encoding="utf-8")
            with self.subTest(workflow=path.name):
                uses = re.findall(r"(?m)^\s*(?:-\s*)?uses:\s*(\S+)", workflow)
                self.assertTrue(uses)
                for value in uses:
                    self.assertRegex(value, r"@[0-9a-f]{40}$")
                self.assertRegex(workflow, r"(?m)^permissions:")
                jobs = workflow.split("\njobs:\n", 1)[1]
                names = re.findall(r"(?m)^  [a-z][\w-]*:$", jobs)
                self.assertEqual(jobs.count("\n    timeout-minutes: "), len(names))
                for trigger in ("pull_request_target:", "workflow_run:"):
                    self.assertNotIn(trigger, workflow)
                self.assertNotIn("secrets.", workflow)
                self.assertNotIn("GEMINI_API_KEY", workflow)
                self.assertNotIn("npm install", workflow)
                # Data reaches a script through env, never as text in the script.
                blocks = re.findall(
                    r"(?m)^( +)(?:- )?run: ?(.*(?:\n(?:\1 +.*|))*)", workflow
                )
                self.assertTrue(blocks)
                for _, block in blocks:
                    self.assertNotIn("${{", block)

    def test_a_pull_request_into_a_release_branch_is_tested(self) -> None:
        def triggers(name: str) -> str:
            text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            return text.split("\non:\n", 1)[1].split("\n\n", 1)[0]

        pull_request = '  pull_request:\n    branches: [main, "release/**"]'
        # A push still counts only on main and on a tag.
        self.assertEqual(
            triggers("validate.yml"),
            f'  push:\n    branches: [main]\n    tags: ["v*"]\n{pull_request}',
        )
        self.assertEqual(triggers("risky-changes.yml"), pull_request)
        # This one may write issues, so no pull request starts it.
        self.assertEqual(
            triggers("facts-check.yml"),
            '  schedule:\n    - cron: "23 6 * * 1"\n  workflow_dispatch:',
        )

    def test_validate_workflow_runs_every_gate(self) -> None:
        workflow = (ROOT / ".github/workflows/validate.yml").read_text(encoding="utf-8")
        self.assertIn('python-version: ["3.11", "3.14"]', workflow)
        for command in (
            "pip install --disable-pip-version-check -r requirements-dev.txt",
            "ruff check --no-cache skills/banana/scripts tools tests",
            "ruff format --check --no-cache skills/banana/scripts tools tests",
            "mypy --strict --no-incremental skills/banana/scripts tools tests",
            "APPROVAL_GATE: skills/banana/scripts/approval_gate.py",
            "APPROVAL_HOOKS: hooks/hooks.json",
            "python -m pytest -p no:cacheprovider tests/gate",
            "python3 -I tools/ci/hidden_characters.py",
            "python3 -I tools/ci/check_versions.py",
            "python3 -I tools/ci/facts_due.py",
        ):
            with self.subTest(command=command):
                self.assertIn(command, workflow)
        self.assertIn("\n  validate:\n    name: validate\n", workflow)
        self.assertIn("needs: [offline-tests, repository-contract]", workflow)
        self.assertIn('test "${OFFLINE_TESTS_RESULT}" = "success"', workflow)
        self.assertIn('test "${REPOSITORY_CONTRACT_RESULT}" = "success"', workflow)

    def test_shared_gate_files_are_unchanged(self) -> None:
        shared = {
            "skills/banana/scripts/approval_gate.py": (
                "66cbf6193292a131ebe844e9b18c8902786eaefb1ac9168f53beb5c971c58f02"
            ),
            "tests/gate/test_approval_gate.py": (
                "005cb3aef05c746a91bec07b4321aa88bc85cb0fe79e09fb27950cbb68f24076"
            ),
        }
        for name, expected in shared.items():
            with self.subTest(file=name):
                self.assertEqual(
                    hashlib.sha256((ROOT / name).read_bytes()).hexdigest(),
                    expected,
                    "Do not edit this file here. Take the new shared version whole, "
                    "then update this hash.",
                )

    def test_the_texts_state_the_limit_of_the_approval_step(self) -> None:
        def flat(name: str) -> str:
            return " ".join((ROOT / name).read_text(encoding="utf-8").split())

        for name in ("SECURITY.md", "README.md", ".github/releases/v4.0.0.md"):
            with self.subTest(file=name):
                self.assertIn("stops a mistaken agent", flat(name))
                self.assertIn("told to get past it", flat(name))
        for way in ("start the approval hook itself", "read the approval key in"):
            self.assertIn(way, flat("SECURITY.md"))
        self.assertIn("open a terminal of its own", flat("SECURITY.md"))
        # Promises that no code on the same computer can keep.
        for name, promise in (
            (".github/releases/v4.0.0.md", "only you can"),
            ("README.md", "does not count"),
            ("CHANGELOG.md", "bypass mode, or `claude -p` is not enough"),
            ("SECURITY.md", "do not pay or delete Banana data without your yes"),
        ):
            with self.subTest(file=name, promise=promise):
                self.assertNotIn(promise, flat(name))

    def test_contribution_rules_cover_the_supply_chain(self) -> None:
        template = (ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text(
            encoding="utf-8"
        )
        boxes = "\n".join(
            line for line in template.lower().splitlines() if line.startswith("- [ ]")
        )
        contributing = " ".join(
            (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8").lower().split()
        )
        for topic in (
            "url",
            "host",
            "dependency",
            "hook",
            "workflow",
            "script",
            "instruction line",
            "third party service",
            "paid api",
            "affiliate link",
            "brand placement",
            "contributor code",
        ):
            with self.subTest(topic=topic):
                self.assertIn(topic, boxes)
                self.assertIn(topic, contributing)

    def test_development_tools_are_pinned(self) -> None:
        requirements = [
            line
            for line in (ROOT / "requirements-dev.txt")
            .read_text(encoding="utf-8")
            .splitlines()
            if line and not line.startswith("#")
        ]
        for requirement in requirements:
            self.assertRegex(requirement, r"^[a-z0-9-]+==\d+(\.\d+)+$")
        self.assertEqual(
            {requirement.split("==")[0] for requirement in requirements},
            {"mypy", "pytest", "ruff"},
        )
        tool_config = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('target-version = "py311"', tool_config)
        self.assertIn('select = ["E4", "E7", "E9", "F", "I"]', tool_config)
        self.assertIn('test-bootstrap = ["tests._support"]', tool_config)
        self.assertIn('python_version = "3.11"', tool_config)
        self.assertIn("strict = true", tool_config)

    def test_historical_provider_claims_have_adjacent_supersession_notes(self) -> None:
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        version_140 = changelog.split("## [1.4.0]", 1)[1].split("\n## ", 1)[0]
        version_120 = changelog.split("## [1.2.0]", 1)[1].split("\n## ", 1)[0]
        self.assertIn("Historical note added in 3.0.0", version_140)
        self.assertIn("March 9 image-model shutdown date", version_140)
        self.assertIn("banned-word rules", version_140)
        self.assertIn("universal rate", version_140)
        self.assertIn(
            "ALL CAPS was historical advice, not a verified provider",
            version_140,
        )
        self.assertIn("prestige anchors were a historical heuristic", version_140)
        self.assertIn("generic quality words are not provider-banned", version_140)
        self.assertIn("Historical note added in 3.0.0", version_120)
        self.assertIn("universal C2PA", version_120)
        self.assertIn("fixed rate-limit claims", version_120)

    def test_python_floor_is_consistent(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        claude = (ROOT / MAINTAINER_CONTRACT).read_text(encoding="utf-8")
        installer = (ROOT / "install.sh").read_text(encoding="utf-8")
        doctor = (ROOT / "skills/banana/scripts/doctor.py").read_text(encoding="utf-8")
        plugin = (ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8")
        marketplace = (ROOT / ".claude-plugin/marketplace.json").read_text(
            encoding="utf-8"
        )
        self.assertIn("Python 3.11 or newer", readme)
        self.assertIn("Python 3.11 or newer", claude)
        self.assertIn("sys.version_info >= (3, 11)", installer)
        self.assertIn("Python 3.11 or newer is required", installer)
        self.assertIn("sys.version_info >= (3, 11)", doctor)
        self.assertIn("Python 3.11+", plugin)
        self.assertIn("Python 3.11+", marketplace)
        self.assertNotIn("Python 3.10+", plugin)
        self.assertNotIn("Python 3.10+", marketplace)

    def test_skill_size_and_executable_entry_points(self) -> None:
        skill_lines = (ROOT / "skills/banana/SKILL.md").read_text(
            encoding="utf-8"
        ).count("\n") + 1
        self.assertLessEqual(skill_lines, 500)
        paths = [
            ROOT / "install.sh",
            ROOT / "tools/installer_lifecycle.py",
            *(ROOT / "skills/banana/scripts").glob("*.py"),
        ]
        failures = [
            str(path.relative_to(ROOT))
            for path in paths
            if not stat.S_IMODE(path.stat().st_mode) & 0o100
        ]
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
