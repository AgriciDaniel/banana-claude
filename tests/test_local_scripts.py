"""Commands that change saved work need approval; doctor and batch stay honest."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from functools import partial
from pathlib import Path
from unittest.mock import patch

from tests._support import PNG_1X1, SCRIPTS, run_python

import batch
import doctor
from banana_core import BananaError, get_model

LOCAL_SCRIPTS = (
    "cost_tracker.py",
    "presets.py",
    "legacy_cleanup.py",
    "typeset.py",
    "batch.py",
    "doctor.py",
)
FOREIGN_TEXT = "Красная кружка 红色杯子"
LEGACY_LEDGER = {
    "total_cost": 0.039,
    "total_images": 1,
    "entries": [
        {
            "ts": "2026-08-20T10:00:00",
            "model": "gemini-3.1-flash-image-preview",
            "res": "1K",
            "cost": 0.039,
            "prompt": "private prompt",
        }
    ],
    "daily": {"2026-08-20": {"count": 1, "cost": 0.039}},
}
LEGACY_PRESET = {
    "name": "studio",
    "description": "Legacy direction",
    "colors": ["#112233"],
    "style": "Quiet",
    "typography": "Sans",
    "lighting": "Soft",
    "mood": "Calm",
    "default_ratio": "16:9",
    "default_resolution": "2K",
}


def run_approved(
    script: str, *arguments: str, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Plan, let a person say yes, run. A command that fails earlier is returned as is."""
    with tempfile.TemporaryDirectory() as gate_home:
        shared = {**env, "BANANA_TEST_GATE_HOME": gate_home}
        planned = run_python(script, *arguments, env=shared)
        if planned.returncode != 3:
            return planned
        plan_id = json.loads(planned.stdout)["plan_id"]
        return run_python(
            script, *arguments, "--plan", plan_id, env=shared, approved=True
        )


class ApprovalTests(unittest.TestCase):
    """Every command that deletes or overwrites saved work asks a person first."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.env = {
            "HOME": str(self.root),
            "BANANA_HOME": str(self.state),
            "BANANA_TEST_GATE_HOME": str(self.root / "gate"),
        }
        (self.root / "gate").mkdir()

    def check(
        self,
        target: Path,
        command: tuple[str, ...],
        *,
        change: Callable[[], object],
        named_target: Path | None = None,
        detail: str,
    ) -> subprocess.CompletedProcess[str]:
        """No approval, then a file changed after the plan, then a real approval."""
        before = target.read_bytes()
        planned = run_python(*command, env=self.env)
        self.assertEqual(planned.returncode, 3, planned.stderr)
        plan = json.loads(planned.stdout)
        self.assertEqual(plan["status"], "approval_required")
        self.assertEqual(plan["plan"]["app"], "banana-claude")
        self.assertEqual(plan["plan"]["target"], str(named_target or target))
        self.assertEqual(plan["plan"]["max_cost_usd"], "0")
        self.assertIn(detail, " ".join(plan["plan"]["details"]))
        self.assertTrue(plan["plan"]["inputs"])
        self.assertEqual(target.read_bytes(), before)

        unapproved = run_python(*command, "--plan", plan["plan_id"], env=self.env)
        self.assertEqual(unapproved.returncode, 3, unapproved.stderr)
        self.assertEqual(target.read_bytes(), before)

        change()
        changed = target.read_bytes()
        self.assertNotEqual(changed, before)
        refused = run_python(
            *command, "--plan", plan["plan_id"], env=self.env, approved=True
        )
        self.assertEqual(refused.returncode, 4, refused.stderr)
        self.assertIn("differs from the approved plan", refused.stdout)
        self.assertEqual(target.read_bytes(), changed)
        self.assertFalse((self.state / "backups").exists())

        done = run_approved(*command, env=self.env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(not target.exists() or target.read_bytes() != changed)
        return done

    def test_reset_keeps_a_private_backup(self) -> None:
        def log() -> None:
            logged = run_python(
                "cost_tracker.py",
                "log",
                "--model",
                "gemini-3.1-flash-image",
                "--resolution",
                "1K",
                env=self.env,
            )
            self.assertEqual(logged.returncode, 0, logged.stderr)

        log()
        ledger = self.state / "costs.json"
        done = self.check(
            ledger,
            ("cost_tracker.py", "reset"),
            change=log,
            detail=str(self.state / "backups"),
        )
        self.assertEqual(json.loads(ledger.read_text())["total_images"], 0)
        backups = list((self.state / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertIn(str(backups[0]), done.stdout)
        self.assertEqual(json.loads(backups[0].read_text())["total_images"], 2)
        if os.name == "posix":
            self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
            self.assertEqual(backups[0].parent.stat().st_mode & 0o777, 0o700)

    def test_reset_without_a_ledger_needs_no_approval_and_writes_none(self) -> None:
        result = run_python("cost_tracker.py", "reset", env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nothing was changed", result.stdout)
        self.assertFalse((self.state / "costs.json").exists())

    def test_reset_can_replace_a_ledger_that_is_not_valid(self) -> None:
        self.state.mkdir()
        ledger = self.state / "costs.json"
        ledger.write_bytes(b"not json\n")
        done = run_approved("cost_tracker.py", "reset", env=self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(ledger.read_text())["total_images"], 0)
        backup = next((self.state / "backups").iterdir())
        self.assertEqual(backup.read_bytes(), b"not json\n")

    def test_cost_migration(self) -> None:
        self.state.mkdir()
        ledger = self.state / "costs.json"
        ledger.write_text(json.dumps(LEGACY_LEDGER))
        self.check(
            ledger,
            ("cost_tracker.py", "migrate-v1"),
            change=lambda: ledger.write_text(json.dumps(LEGACY_LEDGER) + "\n"),
            detail=str(self.state / "backups"),
        )
        self.assertEqual(json.loads(ledger.read_text())["schema_version"], 1)

    def test_preset_migration(self) -> None:
        preset = self.state / "presets" / "studio.json"
        preset.parent.mkdir(parents=True)
        preset.write_text(json.dumps(LEGACY_PRESET))
        self.check(
            preset,
            ("presets.py", "migrate-v1", "studio"),
            change=lambda: preset.write_text(json.dumps(LEGACY_PRESET) + "\n"),
            detail=str(self.state / "backups" / "presets"),
        )
        self.assertEqual(json.loads(preset.read_text())["schema_version"], 2)

    def create_preset(self) -> Path:
        created = run_python("presets.py", "create", "studio", env=self.env)
        self.assertEqual(created.returncode, 0, created.stderr)
        return self.state / "presets" / "studio.json"

    def test_preset_delete(self) -> None:
        preset = self.create_preset()
        self.check(
            preset,
            ("presets.py", "delete", "studio"),
            change=lambda: preset.write_text(preset.read_text() + "\n"),
            detail=str(self.state / "backups" / "deleted-presets"),
        )
        self.assertFalse(preset.exists())

    def test_preset_replace(self) -> None:
        preset = self.create_preset()
        self.check(
            preset,
            ("presets.py", "create", "studio", "--description", "new", "--force"),
            change=lambda: preset.write_text(preset.read_text() + "\n"),
            detail="no backup is kept",
        )
        self.assertEqual(json.loads(preset.read_text())["description"], "new")

    def test_force_needs_no_approval_when_nothing_is_replaced(self) -> None:
        created = run_python("presets.py", "create", "new", "--force", env=self.env)
        self.assertEqual(created.returncode, 0, created.stderr)
        image = self.root / "source.png"
        image.write_bytes(PNG_1X1)
        made = run_python(
            "typeset.py",
            *("--image", str(image), "--text", "Exact", "--force"),
            *("--x", "0", "--y", "0", "--font-size", "1"),
            env=self.env,
        )
        self.assertEqual(made.returncode, 0, made.stderr)

    @unittest.skipIf(os.name == "nt" or os.getuid() == 0, "needs POSIX modes")
    def test_typeset_checks_the_folder_before_it_asks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "locked"
            folder.mkdir()
            image, output = Path(directory) / "a.png", folder / "a.svg"
            image.write_bytes(PNG_1X1)
            output.write_text("old", encoding="utf-8")
            folder.chmod(0o500)
            try:
                result = run_python(
                    "typeset.py", "--image", str(image), "--text", "A", "--x", "0",
                    "--y", "0", "--output", str(output), "--font-size", "1", "--force",
                )  # fmt: skip
            finally:
                folder.chmod(0o700)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("output_not_writable", result.stderr)

    @unittest.skipIf(os.name == "nt", "needs POSIX links")
    def test_typeset_refuses_a_linked_folder_before_it_asks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder, link = Path(directory) / "real", Path(directory) / "link"
            folder.mkdir()
            link.symlink_to(folder, target_is_directory=True)
            image, output = Path(directory) / "a.png", folder / "a.svg"
            image.write_bytes(PNG_1X1)
            output.write_text("old", encoding="utf-8")
            result = run_python(
                "typeset.py", "--image", str(image), "--text", "A", "--x", "0",
                "--y", "0", "--output", str(link / "a.svg"), "--font-size", "1",
                "--force",
            )  # fmt: skip
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("invalid_output_directory", result.stderr)
            self.assertEqual(output.read_text(encoding="utf-8"), "old")

    def test_state_from_1_4_1_names_the_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / "state"
            (home / "presets").mkdir(mode=0o700, parents=True)
            home.chmod(0o700)
            for path, value in (
                (home / "costs.json", LEGACY_LEDGER),
                (home / "presets" / "studio.json", LEGACY_PRESET),
            ):
                path.write_text(json.dumps(value), encoding="utf-8")
                path.chmod(0o600)
            env = {"BANANA_HOME": str(home)}
            ledger = run_python("cost_tracker.py", "summary", env=env)
            self.assertIn("cost_tracker.py migrate-v1 --dry-run", ledger.stderr)
            preset = run_python("presets.py", "show", "studio", env=env)
            self.assertIn("presets.py migrate-v1 NAME --dry-run", preset.stderr)

    def test_typeset_replace(self) -> None:
        image = self.root / "source.png"
        image.write_bytes(PNG_1X1)
        layers = self.root / "layers.json"
        layers.write_text(
            json.dumps([{"type": "text", "text": "Hi", "x": 0, "y": 1, "font_size": 1}])
        )
        for mode in (
            ("--text", "Exact", "--x", "0", "--y", "0", "--font-size", "1"),
            ("--layers-file", str(layers)),
        ):
            with self.subTest(mode=mode[0]):
                output = self.root / f"finished{mode[0]}.svg"
                output.write_bytes(b"old")
                change = partial(output.write_bytes, b"newer")
                self.check(
                    output,
                    (
                        "typeset.py",
                        *("--image", str(image), "--output", str(output)),
                        *("--force", *mode),
                    ),
                    change=change,
                    detail="no backup is kept",
                )
                self.assertTrue(output.read_bytes().startswith(b"<?xml"))

    @unittest.skipIf(os.name == "nt", "the cleanup needs POSIX directory operations")
    def test_legacy_cleanup(self) -> None:
        settings = self.root / ".claude" / "settings.json"
        settings.parent.mkdir()
        value = {"mcpServers": {"nanobanana-mcp": {"command": "npx"}}}
        settings.write_text(json.dumps(value))
        self.check(
            settings,
            ("legacy_cleanup.py", "remediate"),
            change=lambda: settings.write_text(json.dumps({**value, "theme": "dark"})),
            named_target=settings.parent,
            detail="nanobanana-mcp",
        )
        after = json.loads(settings.read_text())
        self.assertEqual(after["theme"], "dark")
        self.assertNotIn("nanobanana-mcp", after.get("mcpServers", {}))

    def test_the_old_confirm_flag_names_the_new_way_and_changes_nothing(self) -> None:
        preset = self.create_preset()
        (self.state / "costs.json").write_text(json.dumps(LEGACY_LEDGER))
        before = {
            path: path.read_bytes() for path in self.state.rglob("*") if path.is_file()
        }
        secret = "synthetic-value-never-echo"
        for command in (
            ("cost_tracker.py", "reset", "--confirm"),
            ("cost_tracker.py", "migrate-v1", "--confirm", secret),
            ("presets.py", "delete", "studio", "--confirm"),
            ("presets.py", "delete", "--confirm", "studio"),
            ("presets.py", "migrate-v1", "studio", f"--confirm={secret}"),
            ("legacy_cleanup.py", "remediate", "--dry-run", "--confirm", secret),
        ):
            with self.subTest(command=command):
                result = run_python(*command, env=self.env, approved=True)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("--confirm was removed", result.stderr)
                self.assertIn("without --confirm", result.stderr)
                self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertTrue(preset.exists())
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)


class OutputTests(unittest.TestCase):
    def test_help_ends_with_the_exit_codes(self) -> None:
        for script in LOCAL_SCRIPTS:
            with self.subTest(script=script):
                result = run_python(script, "--help")
                self.assertEqual(result.returncode, 0, result.stderr)
                last = result.stdout.strip().splitlines()[-1]
                self.assertTrue(last.startswith("Exit codes: 0 "), last)
                self.assertIn("3", last)

    def test_every_script_prints_utf8_on_a_cp1252_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / FOREIGN_TEXT
            home.mkdir()
            csv_path = home / "plan.csv"
            csv_path.write_text(f"prompt\n{FOREIGN_TEXT}\n", encoding="utf-8")
            image = home / "source.png"
            image.write_bytes(PNG_1X1)
            env = {
                **os.environ,
                "PYTHONIOENCODING": "cp1252",
                "PYTHONUTF8": "0",
                "HOME": str(home),
                "BANANA_HOME": str(home / "state"),
                "BANANA_OUTPUT_DIR": str(home / "output"),
            }
            (home / "state").mkdir()
            (home / "state" / "costs.json").write_text(json.dumps(LEGACY_LEDGER))
            text = ("--x", "0", "--y", "0", "--font-size", "1")
            for command, expect_text in (
                (("batch.py", "--csv", str(csv_path)), True),
                (("presets.py", "create", "s", "--description", FOREIGN_TEXT), True),
                (("presets.py", "show", "s"), True),
                (("legacy_cleanup.py", "scan", "--json"), True),
                (("doctor.py",), True),
                (("cost_tracker.py", "migrate-v1", "--dry-run"), True),
                (("typeset.py", "--image", str(image), "--text", "A", *text), False),
            ):
                with self.subTest(command=command[0]):
                    result = subprocess.run(
                        [sys.executable, str(SCRIPTS / command[0]), *command[1:]],
                        env=env,
                        capture_output=True,
                        check=False,
                        timeout=20,
                    )
                    output = result.stdout.decode("utf-8")
                    self.assertNotIn(b"Traceback", result.stderr)
                    self.assertIn(result.returncode, (0, 1))
                    self.assertTrue(output)
                    if expect_text:
                        self.assertIn(FOREIGN_TEXT, output)

    def test_show_labels_a_preset_as_untrusted_without_storing_the_label(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = {"BANANA_HOME": directory}
            run_python("presets.py", "create", "studio", env=env)
            shown = run_python("presets.py", "show", "studio", env=env)
            self.assertEqual(shown.returncode, 0, shown.stderr)
            payload = json.loads(shown.stdout)
            path = Path(directory) / "presets" / "studio.json"
            self.assertEqual(payload.pop("source"), str(path))
            self.assertIs(payload.pop("untrusted"), True)
            self.assertEqual(payload, json.loads(path.read_text(encoding="utf-8")))


class DoctorTests(unittest.TestCase):
    def test_plugin_layout_reports_the_key_as_not_checked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = {"HOME": directory}
            result = run_python("doctor.py", "--json", env=env)
            self.assertEqual(result.returncode, 0, result.stdout)
            payload = json.loads(result.stdout)
            key = {item["name"]: item for item in payload["checks"]}[
                "api_key_available"
            ]
            self.assertEqual(key["status"], "not_checked")
            self.assertIsNone(key["passed"])
            self.assertIn("cannot see it", key["detail"])
            self.assertTrue(payload["ready"])
            self.assertEqual(payload["not_checked"], 1)
            self.assertEqual(payload["passed"], payload["total"])

            text = run_python("doctor.py", env=env)
            self.assertIn("[NOT CHECKED] api_key_available", text.stdout)
            self.assertIn("1 not checked", text.stdout)

    def test_an_empty_plugin_key_is_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = {"HOME": directory, doctor.PLUGIN_USER_CONFIG_ENV: "  "}
            result = run_python("doctor.py", "--json", env=env)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(json.loads(result.stdout)["ready"])

    def test_catalog_check_fails_for_a_model_without_a_known_api(self) -> None:
        for surface, passed in (("known", True), ("unknown", False)):
            catalog = {
                "models": {"m": {"api_surface": surface}},
                "api_profiles": {"known": {}},
            }
            with (
                self.subTest(surface=surface),
                patch.object(doctor, "load_catalog", return_value=catalog),
            ):
                checks = {item["name"]: item for item in doctor.run_checks()}
                self.assertIs(checks["catalog_schema"]["passed"], passed)


class BatchTests(unittest.TestCase):
    def write_csv(self, text: str) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "plan.csv"
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_cut_error_list_says_how_many_more_there_are(self) -> None:
        for bad_rows, more in ((20, None), (30, "and 10 more errors")):
            path = self.write_csv("prompt,model\n" + ",x\n" * bad_rows)
            with (
                self.subTest(bad_rows=bad_rows),
                self.assertRaises(BananaError) as caught,
            ):
                batch.plan_csv(path, max_count=20)
            message = caught.exception.message
            self.assertEqual(message.count("missing prompt"), 20)
            if more:
                self.assertTrue(message.endswith(more), message)
            else:
                self.assertNotIn("more errors", message)

    def test_provider_batch_is_gone(self) -> None:
        path = self.write_csv("prompt\nA red mug\n")
        refused = run_python("batch.py", "--csv", str(path), "--provider-batch")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("--provider-batch was removed", refused.stderr)
        self.assertEqual(refused.stdout, "")

        result = run_python("batch.py", "--csv", str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertNotIn("provider_batch", payload)
        self.assertEqual(payload["execution"], "not_submitted")
        self.assertIn("estimate only", payload["note"])
        self.assertEqual(payload["rows"][0]["model"], get_model()[0])


class UsageErrorTests(unittest.TestCase):
    def test_usage_errors_name_the_option_and_never_echo_a_value(self) -> None:
        secret = "AIza-pasted-by-mistake"
        cases: tuple[tuple[str, list[str], str], ...] = (
            ("batch.py", [], "--csv"),
            ("generate.py", [], "--prompt"),
            ("edit.py", ["--prompt", secret], "--image"),
            ("generate.py", ["--prompt", "x", "--mime-type", secret], "--mime-type"),
            ("generate.py", ["--prompt", "x", f"--api-key={secret}"], "unknown option"),
            ("generate.py", ["--prompt", "x", secret], "unknown option"),
            ("portfolio.py", ["--workers", secret], "--workers"),
            ("cost_tracker.py", [secret], "command"),
        )
        for script, arguments, named in cases:
            with self.subTest(script=script, named=named):
                result = run_python(str(SCRIPTS / script), *arguments)
                self.assertEqual(result.returncode, 2)
                self.assertIn(named, result.stderr)
                self.assertNotIn(secret, result.stdout + result.stderr)


class PythonVersionTests(unittest.TestCase):
    def test_an_old_python_gets_one_plain_sentence(self) -> None:
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "sys.version_info = (3, 9, 25, 'final', 0); import banana_core"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(SCRIPTS)],
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Python 3.11 or newer", result.stderr)
        self.assertIn("3.9", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
