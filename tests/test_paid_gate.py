"""No paid call starts without a person's yes, through any script or server tool."""

from __future__ import annotations

import contextlib
import hashlib
import io
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from tests._support import (
    PNG_1X1,
    ROOT,
    SCRIPTS,
    FakeResponse,
    completed_response,
    png,
    private_gate,
    run_python,
    temporary_banana_home,
)

import approval_gate
import approval_mcp
import edit
import generate
import mcp_server
import paid_gate
import portfolio
from banana_core import (
    BananaError,
    api_key_from_env,
    build_plan,
    execute_validated_plan,
    saved_results,
)
from mcp_server import call_tool, handle_message

REFERENCE = {
    "disclosure_alias": "product photo",
    "role": "object",
    "purpose": "keep the shape",
    "subject_id": None,
}
PAID_TOOLS = {
    "banana_generate": "banana_plan",
    "banana_edit": "banana_plan",
    "banana_portfolio_generate": "banana_portfolio_plan",
}


def visual_brief(*, reference: bool) -> dict[str, Any]:
    authority = {
        "rights_or_license": "affirmed",
        "identity_or_likeness": "not_applicable",
        "customer_or_private_asset": "not_applicable",
        "endorsement_or_representation": "not_applicable",
        "provider_transmission": "affirmed",
        "intended_use": "Exercise the local test workflow.",
    }
    return {
        "schema_version": "banana.visual-brief.v1",
        "goal": "A quiet product hero.",
        "facts": [],
        "locks": [],
        "freedoms": [],
        "direction": {
            "mode": "creative",
            "thesis": "Quiet precision.",
            "signature": "One light stripe.",
            "avoid": "Floating particles.",
        },
        "composition": [],
        "rendering": [],
        "typography": {"exact_copy": [], "instructions": []},
        "references": [{**REFERENCE, "authority": authority}] if reference else [],
        "output": {
            "aspect_ratio": "1:1",
            "image_size": "1K",
            "mime_type": "image/jpeg",
            "delivery_notes": [],
        },
        "review_tests": ["The image follows the prompt."],
    }


class PaidGateTestCase(unittest.TestCase):
    """A private home, a private gate folder and a provider that only counts."""

    def setUp(self) -> None:
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(temporary_banana_home())
        self.enterContext(private_gate())
        self.enterContext(
            mock.patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "synthetic-key",
                    "CLAUDE_CODE_SESSION_ATTENDED": "1",
                },
            )
        )
        os.environ.pop(approval_gate.TICKET_ENV, None)
        self.provider = self.enterContext(
            mock.patch(
                "banana_core._open_provider_request",
                side_effect=lambda *_a, **_k: FakeResponse(completed_response()),
            )
        )
        self.output = self.home / "output"
        self.image = self.home / "photo.png"
        self.image.write_bytes(PNG_1X1)
        self.brief = self.home / "brief.json"
        self.brief.write_text(json.dumps(visual_brief(reference=False)), "utf-8")
        self.edit_brief = self.home / "edit-brief.json"
        self.edit_brief.write_text(json.dumps(visual_brief(reference=True)), "utf-8")

    @contextlib.contextmanager
    def person_said_yes(self) -> Iterator[None]:
        with mock.patch.object(approval_gate, "has_ticket", lambda _id: True):
            yield


class ScriptTests(PaidGateTestCase):
    def cases(self) -> dict[str, tuple[Callable[[], int], list[str], int]]:
        output = ["--output-dir", str(self.output)]
        return {
            "generate.py": (generate.main, ["--prompt", "A red mug", *output], 1),
            "edit.py": (
                edit.main,
                [
                    *("--prompt", "Change the color", "--image", str(self.image)),
                    *("--reference-name", "product photo"),
                    *("--reference-role", "object"),
                    *("--reference-purpose", "keep the shape"),
                    *("--brief-file", str(self.edit_brief), *output),
                ],
                1,
            ),
            "portfolio.py": (
                portfolio.main,
                [
                    *("--prompt", "Direct", "--prompt", "Risk"),
                    *("--model", "gemini-3-pro-image"),
                    *("--brief-file", str(self.brief), *output),
                ],
                2,
            ),
        }

    def run_main(
        self, script: str, main: Callable[[], int], arguments: list[str]
    ) -> tuple[int, dict[str, Any], str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", [str(SCRIPTS / script), *arguments]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                code = main()
            except SystemExit as exc:
                assert isinstance(exc.code, int)
                code = exc.code
        document = json.loads(out.getvalue()) if out.getvalue() else {}
        return code, document, err.getvalue()

    def test_a_script_plan_names_a_paid_picture_of_the_same_request(self) -> None:
        for script, (main, arguments, attempts) in self.cases().items():
            with self.subTest(script=script):
                _, planned, _ = self.run_main(script, main, arguments)
                with self.person_said_yes():
                    code, _, stderr = self.run_main(
                        script,
                        main,
                        [*arguments, "--plan", planned["approval"]["plan_id"]],
                    )
                self.assertEqual(code, 0, stderr)
                _, again, _ = self.run_main(script, main, arguments)
                self.assertEqual(
                    len(again["plan"]["earlier_results"]["saved"]), attempts
                )
                self.assertIn("ALREADY PAID", again["approval"]["summary"])

    def test_a_script_refusal_after_a_payment_names_the_saved_picture(self) -> None:
        for script, (main, arguments, _) in self.cases().items():
            with self.subTest(script=script):
                one, two = (
                    self.run_main(script, main, arguments)[1]["approval"]["plan_id"]
                    for _ in range(2)
                )
                with self.person_said_yes():
                    self.run_main(script, main, [*arguments, "--plan", one])
                    paid = self.provider.call_count
                    saved = [
                        path.with_suffix("").name
                        for path in self.output.glob("banana_*.json")
                    ]
                    self.assertTrue(saved)
                    for plan_id, why in (
                        (two, "saved after the plan was made"),
                        (one, "used already"),
                    ):
                        code, refused, _ = self.run_main(
                            script, main, [*arguments, "--plan", plan_id]
                        )
                        self.assertEqual(code, approval_gate.EXIT_BAD_PLAN)
                        for part in (why, *saved, str(self.output), "--plan"):
                            self.assertIn(part, refused["error"])
                self.assertEqual(self.provider.call_count, paid)
                for path in self.output.glob("banana_*"):
                    path.unlink()

    def test_every_script_plan_says_whether_a_key_is_there(self) -> None:
        for script, (main, arguments, _) in self.cases().items():
            for key, present in (("synthetic-key", True), ("", False)):
                with (
                    self.subTest(script=script, present=present),
                    mock.patch.dict(os.environ, {"GEMINI_API_KEY": key}),
                ):
                    code, planned, _ = self.run_main(script, main, arguments)
                    self.assertEqual(code, 3)
                    self.assertIs(planned["plan"]["key_configured"], present)
                    self.assertEqual("key_note" in planned["plan"], not present)

    def test_a_missing_key_names_the_command_that_sets_it(self) -> None:
        with (
            mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}),
            self.assertRaises(BananaError) as caught,
        ):
            api_key_from_env()
        self.assertEqual(caught.exception.code, "missing_api_key")
        for part in ("/plugin configure banana-claude@", "GEMINI_API_KEY"):
            self.assertIn(part, caught.exception.message)

    def test_the_edit_script_keeps_the_shape_of_the_source(self) -> None:
        self.image.write_bytes(png(900, 1600))
        brief = visual_brief(reference=True)
        brief["output"]["aspect_ratio"] = "9:16"
        self.edit_brief.write_text(json.dumps(brief), "utf-8")
        main, arguments, _ = self.cases()["edit.py"]
        code, planned, stderr = self.run_main("edit.py", main, arguments)
        self.assertEqual(code, 3, stderr)
        self.assertEqual(planned["plan"]["aspect_ratio"], "9:16")
        with self.person_said_yes():
            code, _, stderr = self.run_main(
                "edit.py",
                main,
                [*arguments, "--plan", planned["approval"]["plan_id"]],
            )
        self.assertEqual(code, 0, stderr)
        sent = json.loads(self.provider.call_args.args[0].data)
        self.assertEqual(sent["response_format"]["aspect_ratio"], "9:16")

    def test_without_a_yes_every_script_only_plans(self) -> None:
        for script, (main, arguments, count) in self.cases().items():
            with self.subTest(script=script):
                code, planned, _ = self.run_main(script, main, arguments)
                self.assertEqual(code, 3)
                self.assertIs(planned["network_called"], False)
                self.assertIn("request_fingerprint", planned["plan"])
                approval = planned["approval"]
                self.assertRegex(approval["summary"], r"usual price \$0\.\d{4}")
                self.assertIn(f"Items: {count}.", approval["summary"])
                self.assertIn(
                    f"at most ${planned['plan']['cost_ceiling_usd']} USD",
                    approval["summary"],
                )

                code, refused, _ = self.run_main(
                    script, main, [*arguments, "--plan", approval["plan_id"]]
                )
                self.assertEqual(code, 3)
                self.assertEqual(refused["status"], "refused")
                for command in approval["next"].values():
                    self.assertIn(command, refused["error"])
        self.provider.assert_not_called()

    def test_a_yes_opens_one_attempt_per_item_once(self) -> None:
        for script, (main, arguments, count) in self.cases().items():
            with self.subTest(script=script), self.person_said_yes():
                self.provider.reset_mock()
                _, planned, _ = self.run_main(script, main, arguments)
                live = [*arguments, "--plan", planned["approval"]["plan_id"]]
                code, result, errors = self.run_main(script, main, live)
                self.assertEqual((code, result.get("ok")), (0, True), errors)
                self.assertEqual(self.provider.call_count, count)

                code, refused, _ = self.run_main(script, main, live)
                self.assertEqual(code, 4)
                self.assertIn("used already", refused["error"])
                self.assertEqual(self.provider.call_count, count)

    def test_any_change_after_the_plan_is_refused(self) -> None:
        for script, (main, arguments, _) in self.cases().items():
            _, planned, _ = self.run_main(script, main, arguments)
            plan = ["--plan", planned["approval"]["plan_id"]]
            changes = {
                "prompt": ["--prompt", "Something else"],
                "model": ["--model", "gemini-nano-banana-2.1"],
                "folder": ["--output-dir", str(self.home / "other")],
            }
            if script == "generate.py":  # a supplied brief would refuse the size itself
                changes["size"] = ["--resolution", "2K"]
            for label, change in changes.items():
                with self.subTest(script=script, change=label), self.person_said_yes():
                    code, refused, errors = self.run_main(
                        script, main, [*arguments, *change, *plan]
                    )
                    self.assertEqual(code, 4, errors)
                    self.assertIn("differs from the approved plan", refused["error"])
        self.provider.assert_not_called()

    def test_a_changed_reference_is_refused(self) -> None:
        main, arguments, _ = self.cases()["edit.py"]
        _, planned, _ = self.run_main("edit.py", main, arguments)
        self.image.write_bytes(PNG_1X1 + b"\0")
        with self.person_said_yes():
            code, refused, _ = self.run_main(
                "edit.py",
                main,
                [*arguments, "--plan", planned["approval"]["plan_id"]],
            )
        self.assertEqual(code, 4)
        self.assertIn("differs from the approved plan", refused["error"])
        self.provider.assert_not_called()

    def test_a_missing_key_does_not_use_up_the_plan(self) -> None:
        for script, (main, arguments, count) in self.cases().items():
            with self.subTest(script=script), self.person_said_yes():
                self.provider.reset_mock()
                _, planned, _ = self.run_main(script, main, arguments)
                live = [*arguments, "--plan", planned["approval"]["plan_id"]]
                with mock.patch.dict(os.environ):
                    del os.environ["GEMINI_API_KEY"]
                    code, _, errors = self.run_main(script, main, live)
                self.assertEqual(code, 1)
                self.assertIn("missing_api_key", errors)
                self.provider.assert_not_called()
                self.assertEqual(self.run_main(script, main, live)[0], 0)
                self.assertEqual(self.provider.call_count, count)

    def test_old_flags_name_the_new_way_and_send_nothing(self) -> None:
        for script, (main, arguments, _) in self.cases().items():
            for old in (["--execute"], ["--confirm", "bap_old"], ["--confirm=bap_old"]):
                with self.subTest(script=script, old=old), self.person_said_yes():
                    code, _, errors = self.run_main(script, main, [*arguments, *old])
                    self.assertEqual(code, 2)
                    self.assertIn("removed in 4.0.0", errors)
                    self.assertIn("prints a plan", errors)
                    self.assertNotIn("bap_old", errors)
        self.provider.assert_not_called()

    def test_the_bash_hook_accepts_the_printed_command(self) -> None:
        for script, (main, arguments, _) in self.cases().items():
            with self.subTest(script=script):
                _, planned, _ = self.run_main(script, main, arguments)
                command = planned["approval"]["next"]["in_claude_code_with_the_plugin"]
                answer = approval_gate.hook_decision(
                    {
                        "tool_name": "Bash",
                        "permission_mode": "default",
                        "tool_input": {"command": command},
                    }
                )
                decision = answer["hookSpecificOutput"]
                self.assertEqual(decision["permissionDecision"], "ask")
                self.assertIn("usual price", decision["permissionDecisionReason"])

    def test_commands_are_spelled_as_the_gate_spells_them(self) -> None:
        for name, isolated in itertools.product(("posix", "nt"), (False, True)):
            for path in (
                "/p/approval_gate.py",
                "/Program Files (x86)/approval_gate.py",
            ):
                with (
                    self.subTest(name=name, path=path, isolated=isolated),
                    mock.patch.object(os, "name", name),
                    mock.patch.object(approval_gate, "__file__", path),
                    mock.patch.object(paid_gate, "_isolated", lambda: isolated),
                ):
                    self.assertEqual(
                        paid_gate.gate_command("run", "a" * 24),
                        approval_gate._run_command("a" * 24, isolated),
                    )
                    self.assertEqual(
                        paid_gate.gate_command("approve", "a" * 24),
                        approval_gate._approve_command("a" * 24),
                    )

    def test_an_isolated_plan_prints_an_isolated_run(self) -> None:
        _, arguments, _ = self.cases()["generate.py"]
        for flags in ([], ["-I"]):
            with self.subTest(flags=flags):
                # -I ignores PYTHONDONTWRITEBYTECODE, so -B keeps the source folder
                # unchanged for the installer tests that may run at the same time.
                result = run_python(
                    "generate.py", *arguments, python_flags=[*flags, "-B"]
                )
                self.assertEqual(result.returncode, 3, result.stderr)
                approval = json.loads(result.stdout)["approval"]
                command = approval["next"]["in_claude_code_with_the_plugin"]
                self.assertEqual(command.startswith("python3 -I "), bool(flags))
                planned = f"{sys.executable} -I " in approval["summary"]
                self.assertEqual(planned, bool(flags))

    def test_any_script_text_prints_on_a_cp1252_terminal(self) -> None:
        for script, (_, arguments, _) in self.cases().items():
            with self.subTest(script=script):
                result = run_python(
                    script,
                    *(["--prompt", "Красная кружка 红色杯子"] + arguments[2:]),
                    env={"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"},
                )
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn("Красная кружка 红色杯子", result.stdout)


class RequestTests(PaidGateTestCase):
    def test_the_person_reads_what_matters_first(self) -> None:
        plan = build_plan(
            operation="generate", prompt="A red mug", destination=self.output
        )
        request = paid_gate.gate_request(plan)
        self.assertEqual(request["action"], "generate 1 picture, usual price $0.0336")
        self.assertEqual(request["target"], "generativelanguage.googleapis.com")
        self.assertEqual(request["max_cost_usd"], plan["cost_ceiling_usd"])
        self.assertEqual(
            [line.split(":")[0] for line in request["details"]],
            ["model", "size", "saves to", "prompt", "storage", "cost limit"],
        )
        self.assertEqual(
            request["params"]["request_fingerprint"], plan["request_fingerprint"]
        )

    def test_the_longest_plan_still_fits_in_one_prompt(self) -> None:
        plan = build_plan(
            operation="generate", prompt="A red mug", destination=self.output
        )
        reference = {**REFERENCE, "sha256": "0" * 64, "bytes": 1_250_000}
        plan.update(
            references=[
                {**reference, "path": f"/pictures/private/photo {n}.png"}
                for n in range(14)
            ],
            store=True,
            provider_storage_retention_default_days=55,
            web_search=True,
            image_search=True,
            search_provider_retention_days=30,
            video_url="https://youtu.be/abcdefghijk",
            previous_interaction_id="interaction-private",
            cost_ceiling_note="The ceiling counts the limits. " * 13,
        )
        request = paid_gate.gate_request(plan)
        text = "\n".join(request["details"])
        self.assertLessEqual(len(request["details"]), approval_gate.PROMPT_LINES)
        names = [f"'photo {n}.png' (1.2 MB)" for n in range(14)]
        for part in [*names, "'/pictures/private'", "55 days", "30 days"]:
            self.assertIn(part, text)
        for line in request["details"]:
            if line.startswith("sends") and "photo" in line:
                self.assertIn("OUTSIDE the working folder", line)
                self.assertNotIn("[CUT", approval_gate.clean(line))
        self.assertNotIn("interaction-private", text + json.dumps(request["params"]))

    def test_the_action_says_that_search_is_not_in_the_limit(self) -> None:
        def action(*, web_search: bool = False, image_search: bool = False) -> str:
            plan = build_plan(
                operation="generate",
                prompt="A red mug",
                destination=self.output,
                visual_brief=visual_brief(reference=False),
                web_search=web_search,
                image_search=image_search,
            )
            made = approval_gate.make_plan(**paid_gate.gate_request(plan))
            return str(made["summary"]).partition(" Target:")[0]

        note = "plus Google Search, which is not in the limit"
        self.assertNotIn("Search", action())
        self.assertIn(note, action(web_search=True))
        self.assertIn(note, action(image_search=True))

    def edit_plan(self, image: Path) -> dict[str, Any]:
        return build_plan(
            operation="edit",
            prompt="Change the color",
            reference_paths=[{**REFERENCE, "path": str(image)}],
            visual_brief=visual_brief(reference=True),
            destination=self.output,
        )

    def test_the_prompt_names_every_file_that_is_sent(self) -> None:
        private = self.home / "private"
        private.mkdir()
        image = private / "passport-scan.png"
        image.write_bytes(self.image.read_bytes())
        size = paid_gate.readable_size(image.stat().st_size)
        plan = self.edit_plan(image)

        def line(folder: Path) -> str:
            request = paid_gate.gate_request(plan, str(folder))
            summary = str(approval_gate.make_plan(**request)["summary"])
            (found,) = [d for d in request["details"] if d.startswith("sends")]
            # Whole, so the quotes of this plugin and of the gate go together.
            self.assertIn(found[:200], summary)
            return str(found)

        inside = line(self.home)
        for part in (
            "'passport-scan.png'",
            f"({size})",
            f"folder '{private.resolve()}'",
            "'product photo'",
        ):
            self.assertIn(part, inside)
        self.assertNotIn("OUTSIDE", inside)
        self.assertTrue(
            line(self.output).startswith(
                "sends reference 1 from OUTSIDE the working folder: 'passport-scan.png'"
            )
        )
        # A folder whose name only starts the same way is another folder.
        self.assertIn("OUTSIDE", line(self.home / "priv"))

    def test_a_link_is_shown_as_the_file_behind_it(self) -> None:
        link = self.output / "logo.png"
        self.output.mkdir(exist_ok=True)
        link.symlink_to(self.image)
        request = paid_gate.gate_request(self.edit_plan(link), str(self.output))
        text = "\n".join(request["details"])
        self.assertIn(f"'{self.image.name}'", text)
        self.assertNotIn("logo.png", text)
        self.assertIn("OUTSIDE the working folder", text)

    def test_a_file_name_cannot_pose_as_another_part_of_the_line(self) -> None:
        # The gate turns every double quote, of any shape, into a single one.
        for quote in ("'", '"', "\u201c"):
            with self.subTest(quote=quote):
                image = self.home / f"a{quote} (1 KB), folder {quote}public.png"
                image.write_bytes(self.image.read_bytes())
                request = paid_gate.gate_request(self.edit_plan(image), "/elsewhere")
                summary = str(approval_gate.make_plan(**request)["summary"])
                self.assertIn(r"'a\' (1 KB), folder \'public.png'", summary)

    def test_files_that_do_not_fit_go_to_the_terminal_and_not_out_of_sight(
        self,
    ) -> None:
        plan = self.edit_plan(self.image)
        reference = plan["references"][0]
        plan["references"] = [
            {**reference, "path": f"/{'deep' * 30}{n}/{'long' * 20}{n}.png"}
            for n in range(20)
        ]
        details = paid_gate.gate_request(plan)["details"]
        self.assertGreater(len(details), approval_gate.PROMPT_LINES)
        for n in range(20):
            self.assertIn(f"{'long' * 20}{n}.png", "\n".join(details))

    def test_the_path_is_in_the_shown_lines_only(self) -> None:
        plan = self.edit_plan(self.image)
        request = paid_gate.gate_request(plan)
        details = request.pop("details")
        self.assertIn(self.image.name, "\n".join(details))
        self.assertNotIn(self.image.name, json.dumps(request))
        self.assertEqual(
            request["params"]["references"], [plan["references"][0]["sha256"]]
        )


class ServerTests(PaidGateTestCase):
    def cases(self) -> dict[str, tuple[dict[str, Any], dict[str, Any], int]]:
        """Paid tool: shared arguments, extra arguments of the plan tool, attempts."""
        output = {"output_dir": str(self.output)}
        return {
            "banana_generate": ({"prompt": "A red mug", **output}, {}, 1),
            "banana_edit": (
                {
                    "prompt": "Change the color",
                    "references": [
                        {
                            "path": str(self.image),
                            "disclosure_alias": "product photo",
                            "role": "object",
                            "purpose": "keep the shape",
                        }
                    ],
                    "visual_brief": visual_brief(reference=True),
                    **output,
                },
                {"operation": "edit"},
                1,
            ),
            "banana_portfolio_generate": (
                {
                    "prompts": ["Direct", "Risk"],
                    "models": ["gemini-3-pro-image"],
                    "visual_brief": visual_brief(reference=False),
                    **output,
                },
                {},
                2,
            ),
        }

    def plan(self, tool: str) -> dict[str, Any]:
        """Call the plan tool and return the arguments for the paid tool."""
        arguments, extra, _ = self.cases()[tool]
        planned = call_tool(PAID_TOOLS[tool], {**arguments, **extra})
        document = json.loads(planned["content"][0]["text"])
        self.assertIn("usual price", document["approval"]["summary"])
        self.assertIn(tool, document["approval"]["next"])
        self.assertIn(" approve ", document["approval"]["next"])
        return {**arguments, "approval_id": document["approval_id"]}

    def test_an_edit_pays_for_the_shape_that_the_person_approved(self) -> None:
        self.image.write_bytes(png(1600, 900))
        brief = visual_brief(reference=True)
        brief["output"]["aspect_ratio"] = "16:9"
        arguments, extra, _ = self.cases()["banana_edit"]
        arguments["visual_brief"] = brief
        planned = call_tool("banana_plan", {**arguments, **extra})
        document = json.loads(planned["content"][0]["text"])
        self.assertIn("ratio 16:9", document["approval"]["summary"])
        self.assertIn("usual price $0.0336", document["approval"]["summary"])
        approved = {**arguments, "approval_id": document["approval_id"]}

        # The same file name with another shape is not what was approved.
        self.image.write_bytes(png(900, 1600))
        with self.person_said_yes():
            refused = self.error(self.call("banana_edit", approved))
        self.assertEqual(refused["code"], "visual_brief_mismatch")
        self.image.write_bytes(png(1600, 901))
        with self.person_said_yes():
            refused = self.error(self.call("banana_edit", approved))
        self.assertEqual(refused["code"], "approval_refused")
        self.provider.assert_not_called()

        self.image.write_bytes(png(1600, 900))
        with self.person_said_yes():
            result = self.call("banana_edit", approved)
        self.assertFalse(result["isError"], result)
        self.provider.assert_called_once()
        sent = json.loads(self.provider.call_args.args[0].data)
        self.assertEqual(sent["response_format"]["aspect_ratio"], "16:9")
        self.assertEqual(sent["response_format"]["image_size"], "1K")

    def test_a_plan_says_whether_a_key_is_there(self) -> None:
        """Without it the person approved first and only then heard of the key."""
        for tool, plan_tool in PAID_TOOLS.items():
            arguments, extra, _ = self.cases()[tool]
            for key, present in (("synthetic-key", True), (" ", False), (None, False)):
                with self.subTest(tool=tool, key=key):
                    with mock.patch.dict(os.environ, {"GEMINI_API_KEY": key or ""}):
                        if key is None:
                            del os.environ["GEMINI_API_KEY"]
                        planned = call_tool(plan_tool, {**arguments, **extra})
                    text = planned["content"][0]["text"]
                    document = json.loads(text)
                    self.assertIs(document["key_configured"], present)
                    self.assertNotIn("synthetic-key", text)
                    self.assertEqual("key_note" in document, not present)
                    self.assertEqual(
                        "/plugin configure banana-claude"
                        in document["approval"]["next"],
                        not present,
                    )

    def replan(self, tool: str, **changes: Any) -> dict[str, Any]:
        arguments, extra, _ = self.cases()[tool]
        planned = call_tool(PAID_TOOLS[tool], {**arguments, **extra, **changes})
        document: dict[str, Any] = json.loads(planned["content"][0]["text"])
        return document

    def test_a_new_plan_names_a_paid_picture_of_the_same_request(self) -> None:
        for tool, (_, _, attempts) in self.cases().items():
            with self.subTest(tool=tool):
                first = self.replan(tool)
                self.assertEqual(first["earlier_results"]["saved"], [])
                self.assertIn("no proof", first["earlier_results"]["note"])
                self.assertNotIn("ALREADY PAID", first["approval"]["summary"])
                arguments = self.cases()[tool][0]
                with self.person_said_yes():
                    paid = self.call(
                        tool, {**arguments, "approval_id": first["approval_id"]}
                    )
                self.assertFalse(paid["isError"], paid)

                again = self.replan(tool)
                saved = again["earlier_results"]["saved"]
                self.assertEqual(len(saved), attempts)
                for name in saved:
                    self.assertTrue((self.output / name).is_file())
                    self.assertIn(name, paid["content"][0]["text"])
                self.assertIn("already paid", again["earlier_results"]["note"])
                self.assertIn(
                    f"ALREADY PAID AND SAVED: {attempts} picture",
                    again["approval"]["summary"],
                )
                self.assertIn(saved[0], again["approval"]["next"])
                # Only the news is added. It is still the same request and price.
                for field in ("request_fingerprint", "cost_ceiling_usd"):
                    self.assertEqual(first[field], again[field])
                for path in self.output.glob("banana_*"):
                    path.unlink()

    def test_only_the_same_request_counts_as_already_paid(self) -> None:
        arguments = self.cases()["banana_generate"][0]
        planned = self.replan("banana_generate")
        with self.person_said_yes():
            self.call(
                "banana_generate", {**arguments, "approval_id": planned["approval_id"]}
            )
        (sidecar,) = self.output.glob("banana_*.json")
        picture = sidecar.with_suffix("")

        def saved(**changes: Any) -> list[str]:
            found: list[str] = self.replan("banana_generate", **changes)[
                "earlier_results"
            ]["saved"]
            return found

        self.assertEqual(saved(), [picture.name])
        self.assertEqual(saved(label="other name"), [picture.name])
        others: tuple[dict[str, Any], ...] = (
            {"prompt": "A blue mug"},
            {"image_size": "2K"},
            {"aspect_ratio": "16:9"},
            {"model": "gemini-3-pro-image"},
            {"output_dir": str(self.home / "elsewhere")},
        )
        for changes in others:
            with self.subTest(changes=changes):
                self.assertEqual(saved(**changes), [])
        # Files that Banana did not write, or that are broken, are passed over.
        good = sidecar.read_bytes()
        for data in (b"{", b"[]", b'{"references": 7}', b"\xff", b"[" * 5000):
            sidecar.write_bytes(data)
            self.assertEqual(saved(), [])
        sidecar.write_bytes(good)
        self.assertEqual(saved(), [picture.name])
        picture.unlink()
        self.assertEqual(saved(), [])

    def test_every_part_of_the_request_is_compared(self) -> None:
        """Only the prompt, or only the continued picture, can be another one."""
        self.output.mkdir()

        def plan(prompt: str, previous: str) -> dict[str, Any]:
            return build_plan(
                operation="continue",
                prompt=prompt,
                previous_interaction_id=previous,
                store=True,
                visual_brief=visual_brief(reference=False),
                destination=self.output,
            )

        def save(day: str, request: dict[str, Any]) -> str:
            name = f"banana_202612{day}T120000_000000Z_image.jpg"
            previous = request["previous_interaction_id"]
            metadata = {
                **{key: value for key, value in request.items() if key != "prompt"},
                "previous_interaction_id_sha256": hashlib.sha256(
                    previous.encode()
                ).hexdigest(),
                "video_url_sha256": None,
            }
            (self.output / name).write_bytes(b"picture")
            (self.output / f"{name}.json").write_text(json.dumps(metadata), "utf-8")
            return name

        one = plan("Move the cup", "picture-1")
        old, new = save("01", one), save("02", one)
        self.assertEqual(saved_results(one), ([new, old], []))
        self.assertEqual(saved_results(plan("Move the lamp", "picture-1")), ([], []))
        self.assertEqual(saved_results(plan("Move the cup", "picture-2")), ([], []))
        # A full folder is read from the newest file on.
        with mock.patch("banana_core.MAX_SIDECARS_READ", 1):
            self.assertEqual(saved_results(one), ([new], []))

    def test_a_request_with_another_setting_is_not_already_paid(self) -> None:
        """Both were approved, and they differ, so both are paid and run."""
        video = "https://www.youtube.com/watch?v="
        cases: tuple[tuple[str, dict[str, Any], dict[str, Any]], ...] = (
            ("thinking", {"thinking_level": "minimal"}, {"thinking_level": "high"}),
            ("web search", {}, {"web_search": True}),
            ("image search", {"web_search": True}, {"image_search": True}),
            (
                "web search as well",
                {"image_search": True},
                {"image_search": True, "web_search": True},
            ),
            (
                "image search as well",
                {"web_search": True},
                {"image_search": True, "web_search": True},
            ),
            (
                "video",
                {"video_url": f"{video}{'a' * 11}"},
                {"video_url": f"{video}{'b' * 11}"},
            ),
        )
        base = self.cases()["banana_generate"][0]
        for name, one, two in cases:
            with self.subTest(setting=name):
                brief = {"visual_brief": visual_brief(reference=False)}
                planned = [
                    self.replan("banana_generate", **brief, **changes)
                    for changes in (one, two)
                ]
                with self.person_said_yes():
                    for changes, document in zip((one, two), planned, strict=True):
                        given = {
                            **base,
                            **brief,
                            **changes,
                            "approval_id": document["approval_id"],
                        }
                        result = self.call("banana_generate", given)
                        self.assertFalse(result["isError"], result)
                for changes in (one, two):
                    again = self.replan("banana_generate", **brief, **changes)
                    self.assertEqual(len(again["earlier_results"]["saved"]), 1)
                    self.assertEqual(again["earlier_results"]["similar"], [])
                for path in self.output.glob("banana_*"):
                    path.unlink()

    def test_an_older_sidecar_is_only_a_maybe_and_refuses_nothing(self) -> None:
        brief = {"visual_brief": visual_brief(reference=False)}
        arguments = {**self.cases()["banana_generate"][0], **brief}
        with self.person_said_yes():
            first = self.replan("banana_generate", label="x" * 80, **brief)
            self.call(
                "banana_generate",
                {**arguments, "label": "x" * 80, "approval_id": first["approval_id"]},
            )
        (sidecar,) = self.output.glob("banana_*.json")
        metadata = json.loads(sidecar.read_text("utf-8"))
        # Version 3.1.0 wrote neither these nor the background.
        for name in (
            *("thinking_level", "web_search", "image_search"),
            *("video_url_sha256", "background"),
        ):
            metadata.pop(name, None)
        old, picture = json.dumps(metadata), sidecar.with_suffix("").name
        sidecar.write_text(old, "utf-8")

        planned = self.replan("banana_generate", **brief)
        self.assertEqual(planned["earlier_results"]["saved"], [])
        self.assertEqual(planned["earlier_results"]["similar"], [picture])
        self.assertIn("may already be paid", planned["earlier_results"]["note"])
        summary = planned["approval"]["summary"]
        self.assertIn("A SIMILAR PICTURE MAY ALREADY BE PAID", summary)
        self.assertIn(picture, summary)
        self.assertNotIn("CUT", summary)
        self.assertNotIn("ALREADY PAID AND SAVED", summary)
        self.assertNotIn("was already paid", planned["approval"]["next"])
        self.assertIn(picture, planned["approval"]["next"])
        # The old file does say whether Search was on.
        searched = self.replan("banana_generate", web_search=True, **brief)
        self.assertEqual(searched["earlier_results"]["similar"], [])

        # A maybe that comes or goes after the approval changes nothing.
        sidecar.unlink()
        without = self.replan("banana_generate", **brief)
        self.assertNotIn("SIMILAR", without["approval"]["summary"])
        with self.person_said_yes():
            for document, present in ((planned, False), (without, True)):
                for path in self.output.glob("banana_*.json"):
                    path.unlink()
                if present:
                    sidecar.write_text(old, "utf-8")
                result = self.call(
                    "banana_generate",
                    {**arguments, "approval_id": document["approval_id"]},
                )
                self.assertFalse(result["isError"], result)

    def test_a_saved_picture_that_goes_after_the_approval_refuses_nothing(self) -> None:
        arguments = self.cases()["banana_generate"][0]
        with self.person_said_yes():
            for _ in range(2):
                planned = self.replan("banana_generate")
                for path in self.output.glob("banana_*"):
                    path.unlink()
                result = self.call(
                    "banana_generate",
                    {**arguments, "approval_id": planned["approval_id"]},
                )
                self.assertFalse(result["isError"], result)
        self.assertEqual(self.provider.call_count, 2)

    def test_a_portfolio_says_how_many_of_its_requests_are_paid(self) -> None:
        tool = "banana_portfolio_generate"
        arguments = self.cases()[tool][0]
        planned = self.replan(tool)
        with self.person_said_yes():
            self.call(tool, {**arguments, "approval_id": planned["approval_id"]})
        for prompts, paid in ((["Direct", "Risk"], 2), (["Direct", "Third"], 1)):
            again = self.replan(tool, prompts=prompts)
            self.assertIn(
                f"for {paid} of these 2 requests", again["approval"]["summary"]
            )
            self.assertEqual(again["earlier_results"]["requests_already_paid"], paid)
        # Google got the same request, so a single plan finds the picture too.
        single = self.replan(
            "banana_generate",
            prompt="Direct",
            model="gemini-3-pro-image",
            visual_brief=arguments["visual_brief"],
        )
        self.assertEqual(len(single["earlier_results"]["saved"]), 1)

    def test_a_saved_picture_counts_only_for_its_own_request(self) -> None:
        """Each change is alone, with the file that Banana itself saved."""
        other = self.home / "other.png"
        other.write_bytes(png(1, 1) + b"another photo")
        brief = visual_brief(reference=True)
        base: dict[str, Any] = {
            "operation": "edit",
            "prompt": "Change the color",
            "reference_paths": [{"path": str(self.image), **REFERENCE}],
            "visual_brief": brief,
            "aspect_ratio": "1:1",
            "destination": self.output,
        }
        for mime_type, suffix in (("image/jpeg", ".jpg"), ("image/png", ".png")):
            one = {**base, "mime_type": mime_type}
            one["visual_brief"] = {
                **brief,
                "output": {**brief["output"], "mime_type": mime_type},
            }
            self.provider.side_effect = lambda *_a, _mime=mime_type, **_k: FakeResponse(
                completed_response(mime_type=_mime)
            )
            plan = build_plan(**one)
            result = execute_validated_plan(plan=plan, prompt=plan["prompt"])
            (name,) = (Path(item["path"]).name for item in result["artifacts"])
            self.assertTrue(name.endswith(suffix))
            self.assertEqual(saved_results(plan), ([name], []))
            details = paid_gate.gate_request(plan)["details"]
            self.assertTrue(details[0].startswith("ALREADY PAID AND SAVED"), details)
            changes: dict[str, dict[str, Any]] = {
                "reference": {"reference_paths": [{"path": str(other), **REFERENCE}]},
                "brief": {"visual_brief": {**one["visual_brief"], "goal": "Another."}},
                "store": {"store": True},
                "background": {"background": "opaque"},
            }
            for changed, change in changes.items():
                with self.subTest(changed=changed, mime_type=mime_type):
                    self.assertEqual(
                        saved_results(build_plan(**{**one, **change})), ([], [])
                    )
        # Google also sends WebP, and the file keeps its real type.
        webp = name.replace(".png", ".webp")
        for old in (name, f"{name}.json"):
            (self.output / old).rename(self.output / old.replace(".png", ".webp"))
        self.assertEqual(saved_results(plan), ([webp], []))

    def test_a_stopped_call_is_finished_and_the_next_plan_says_so(self) -> None:
        """A stop in /tasks sends a cancel. The server works on and saves."""
        arguments, extra, _ = self.cases()["banana_generate"]
        planned = self.replan("banana_generate")

        def call(number: int, tool: str, given: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": number,
                "method": "tools/call",
                "params": {"name": tool, "arguments": given},
            }

        paid = {**arguments, "approval_id": planned["approval_id"]}
        messages: list[dict[str, Any]] = [
            {
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            {"method": "notifications/initialized"},
            call(2, "banana_generate", paid),
            {"method": "notifications/cancelled", "params": {"requestId": 2}},
            call(3, "banana_plan", {**arguments, **extra}),
        ]
        lines = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
        stdin = io.TextIOWrapper(io.BytesIO(lines.encode("utf-8")))
        stdout = io.TextIOWrapper(io.BytesIO())
        with (
            self.person_said_yes(),
            mock.patch.object(sys, "argv", ["mcp_server.py"]),
            mock.patch.object(sys, "stdin", stdin),
            mock.patch.object(sys, "stdout", stdout),
        ):
            self.assertEqual(mcp_server.main(), 0)
        stdout.seek(0)
        answers = {a["id"]: a for a in map(json.loads, stdout.read().splitlines())}
        again = json.loads(answers[3]["result"]["content"][0]["text"])
        self.assertEqual(len(again["earlier_results"]["saved"]), 1)
        self.provider.assert_called_once()

    def test_a_result_that_arrives_after_the_approval_stops_a_second_payment(
        self,
    ) -> None:
        arguments = self.cases()["banana_generate"][0]
        one, two = (self.replan("banana_generate") for _ in range(2))
        with self.person_said_yes():
            self.call(
                "banana_generate", {**arguments, "approval_id": one["approval_id"]}
            )
            refused = self.error(
                self.call(
                    "banana_generate", {**arguments, "approval_id": two["approval_id"]}
                )
            )
        self.assertEqual(refused["code"], "approval_refused")
        self.assertIn("earlier_results", refused["message"])
        self.provider.assert_called_once()

    def test_every_refusal_after_a_payment_names_the_saved_picture(self) -> None:
        for tool in self.cases():
            with self.subTest(tool=tool):
                arguments = self.cases()[tool][0]
                one, two = (self.replan(tool) for _ in range(2))
                with self.person_said_yes():
                    self.call(tool, {**arguments, "approval_id": one["approval_id"]})
                    saved = self.replan(tool)["earlier_results"]["saved"]
                    # The other plan, and the used plan after a call without an answer.
                    for document, why in (
                        (two, "saved after the plan was made"),
                        (one, "used already"),
                    ):
                        refused = self.error(
                            self.call(
                                tool,
                                {**arguments, "approval_id": document["approval_id"]},
                            )
                        )
                        self.assertEqual(refused["code"], "approval_refused")
                        for part in (why, *saved, str(self.output), "new plan"):
                            self.assertIn(part, refused["message"])
                for path in self.output.glob("banana_*"):
                    path.unlink()

    def test_the_prompt_says_when_an_edit_changes_the_shape(self) -> None:
        self.image.write_bytes(png(1600, 900))
        arguments, extra, _ = self.cases()["banana_edit"]
        planned = call_tool(
            "banana_plan", {**arguments, **extra, "aspect_ratio": "1:1"}
        )
        summary = json.loads(planned["content"][0]["text"])["approval"]["summary"]
        self.assertIn("ratio 1:1, but the source is 1600 x 900", summary)

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        assert response is not None
        result: dict[str, Any] = response["result"]
        return result

    def hook(
        self, tool: str, arguments: dict[str, Any], mode: str = "default"
    ) -> dict[str, Any]:
        """Run the hook file as Claude Code does: event on stdin, answer on stdout."""
        event = {
            "tool_name": f"mcp__plugin_banana-claude_banana__{tool}",
            "permission_mode": mode,
            "tool_input": arguments,
        }
        out = io.StringIO()
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode("utf-8")))
        with mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out):
            self.assertEqual(approval_mcp.main(), 0)
        answer: dict[str, Any] = json.loads(out.getvalue())["hookSpecificOutput"]
        return answer

    def error(self, result: dict[str, Any]) -> dict[str, Any]:
        self.assertTrue(result["isError"])
        error: dict[str, Any] = json.loads(result["content"][0]["text"])
        return error

    def test_paid_tools_refuse_without_an_approval(self) -> None:
        for tool in PAID_TOOLS:
            with self.subTest(tool=tool):
                arguments = self.plan(tool)
                error = self.error(self.call(tool, arguments))
                self.assertEqual(error["code"], "approval_required")
                self.assertIn(
                    paid_gate.gate_command("approve", arguments["approval_id"]),
                    error["message"],
                )
                unknown = self.call(tool, {**arguments, "approval_id": "0" * 24})
                self.assertEqual(self.error(unknown)["code"], "approval_refused")
        self.provider.assert_not_called()

    def test_plan_prompt_and_paid_tool_end_to_end(self) -> None:
        for tool, (_, _, count) in self.cases().items():
            with self.subTest(tool=tool):
                self.provider.reset_mock()
                arguments = self.plan(tool)
                answer = self.hook(tool, arguments)
                self.assertEqual(answer["permissionDecision"], "ask")
                self.assertIn("usual price", answer["permissionDecisionReason"])
                approved = answer["updatedInput"]
                self.assertIn("usual price", approved["you_are_approving"])

                result = self.call(tool, approved)
                self.assertFalse(result["isError"], result["content"][0])
                self.assertEqual(self.provider.call_count, count)
                self.assertNotIn(approved["approval_ticket"], json.dumps(result))
                self.assertNotIn(approval_gate.TICKET_ENV, os.environ)

                again = self.error(self.call(tool, approved))
                self.assertEqual(again["code"], "approval_refused")
                self.assertIn("used already", again["message"])
                self.assertEqual(self.provider.call_count, count)

    def test_the_prompt_of_the_edit_tool_names_the_file(self) -> None:
        for project, marked in ((self.home, False), (self.output, True)):
            with (
                self.subTest(marked=marked),
                mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project)}),
            ):
                arguments = self.plan("banana_edit")
                answer = self.hook("banana_edit", arguments)
                shown = answer["permissionDecisionReason"]
                self.assertIn(f"'{self.image.name}' ({len(PNG_1X1)} bytes)", shown)
                self.assertIn(str(self.image.parent.resolve()), shown)
                self.assertEqual("OUTSIDE the working folder" in shown, marked)
                approved = answer["updatedInput"]
                self.assertFalse(self.call("banana_edit", approved)["isError"])

    def test_a_terminal_approval_works_without_a_ticket(self) -> None:
        for tool, (_, _, count) in self.cases().items():
            with self.subTest(tool=tool):
                self.provider.reset_mock()
                arguments = self.plan(tool)
                with self.person_said_yes():
                    self.assertFalse(self.call(tool, arguments)["isError"])
                self.assertEqual(self.provider.call_count, count)

    def test_a_changed_request_is_refused_after_the_yes(self) -> None:
        for tool in PAID_TOOLS:
            approved = self.hook(tool, self.plan(tool))["updatedInput"]
            changes: dict[str, dict[str, Any]] = {
                "folder": {"output_dir": str(self.home / "other")}
            }
            if tool == "banana_portfolio_generate":
                changes["prompt"] = {"prompts": ["Direct", "Else"]}
                changes["model"] = {"models": ["gemini-nano-banana-2.1"]}
            else:
                changes["prompt"] = {"prompt": "Something else"}
                changes["model"] = {"model": "gemini-nano-banana-2.1"}
            if tool == "banana_generate":
                changes["size"] = {"image_size": "2K"}
            for label, change in changes.items():
                with self.subTest(tool=tool, change=label):
                    error = self.error(self.call(tool, {**approved, **change}))
                    self.assertEqual(error["code"], "approval_refused")
                    self.assertIn("differs from the approved plan", error["message"])
        approved = self.hook("banana_edit", self.plan("banana_edit"))["updatedInput"]
        self.image.write_bytes(PNG_1X1 + b"\0")
        error = self.error(self.call("banana_edit", approved))
        self.assertIn("differs from the approved plan", error["message"])
        self.provider.assert_not_called()

    def test_the_hook_denies_what_no_person_can_answer(self) -> None:
        for tool in PAID_TOOLS:
            arguments = self.plan(tool)
            for field in ("approval_ticket", "you_are_approving"):
                with self.subTest(tool=tool, field=field):
                    answer = self.hook(tool, {**arguments, field: "filled in"})
                    self.assertEqual(answer["permissionDecision"], "deny")
                    self.assertNotIn("updatedInput", answer)
            with self.subTest(tool=tool, mode="bypassPermissions"):
                answer = self.hook(tool, arguments, mode="bypassPermissions")
                self.assertEqual(answer["permissionDecision"], "deny")
                self.assertNotIn("updatedInput", answer)
                self.assertIn(" approve ", answer["permissionDecisionReason"])

    def test_hooks_file_names_exactly_the_paid_tools(self) -> None:
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text("utf-8"))
        server = next(
            iter(json.loads((ROOT / ".mcp.json").read_text("utf-8"))["mcpServers"])
        )
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text("utf-8"))
        entries = hooks["hooks"]["PreToolUse"]
        shells = "Bash|PowerShell"
        matchers = [entry["matcher"] for entry in entries if entry["matcher"] != shells]
        self.assertIn("Write|Edit|MultiEdit|NotebookEdit", matchers)
        response = handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert response is not None
        matched = {
            tool["name"]
            for tool in response["result"]["tools"]
            for matcher in matchers
            if re.fullmatch(
                matcher, f"mcp__plugin_{plugin['name']}_{server}__{tool['name']}"
            )
        }
        self.assertEqual(matched, set(PAID_TOOLS))
        shell = [
            hook["if"]
            for entry in entries
            if entry["matcher"] == shells
            for hook in entry["hooks"]
            if "approval_mcp.py" in hook["command"]
        ]
        self.assertEqual(shell, [f"{s}(*approval_mcp*)" for s in shells.split("|")])

    def test_relative_paths_reach_the_paid_call_as_they_were_approved(self) -> None:
        """The plan alone is not enough: the paid call resolves them once more."""
        for tool, (arguments, extra, attempts) in self.cases().items():
            with self.subTest(tool=tool):
                arguments["output_dir"] = "out"
                if "references" in arguments:
                    arguments["references"][0]["path"] = self.image.name
                with mock.patch.dict(
                    os.environ, {"CLAUDE_PROJECT_DIR": str(self.home)}
                ):
                    planned = call_tool(PAID_TOOLS[tool], {**arguments, **extra})
                    document = json.loads(planned["content"][0]["text"])
                    with self.person_said_yes():
                        result = self.call(
                            tool, {**arguments, "approval_id": document["approval_id"]}
                        )
                self.assertFalse(result["isError"], result)
                saved = [
                    path
                    for path in (self.home / "out").glob("banana_*")
                    if path.suffix != ".json"
                ]
                self.assertEqual(len(saved), attempts)
                self.assertEqual(self.provider.call_count, attempts)
                self.provider.reset_mock()
                for path in (self.home / "out").glob("banana_*"):
                    path.unlink()

    def test_the_ratio_comes_from_the_picture_after_a_style(self) -> None:
        style, photo = self.home / "style.png", self.home / "photo.png"
        style.write_bytes(png(500, 500))
        photo.write_bytes(png(1600, 900))
        brief = visual_brief(reference=True)
        brief["output"]["aspect_ratio"] = "16:9"
        (given,) = brief["references"]
        brief["references"] = [{**given, "role": "style"}, given]
        plan = build_plan(
            operation="edit",
            prompt="Change the color",
            model="gemini-3-pro-image",
            reference_paths=[
                {"path": str(style), **REFERENCE, "role": "style"},
                {"path": str(photo), **REFERENCE},
            ],
            visual_brief=brief,
            destination=self.output,
        )
        self.assertIn("reference 2", plan["aspect_ratio_note"])
        self.assertIn(
            "shape: ratio 16:9 comes from reference 2 of 2: 'photo.png' (1600 x 900)",
            paid_gate.gate_request(plan)["details"],
        )

    def test_the_prompt_says_when_the_source_could_not_be_compared(self) -> None:
        heic = self.home / "photo.heic"
        heic.write_bytes(b"\0\0\0\x18ftypheic\0\0\0\0mif1heic")
        plan = build_plan(
            operation="edit",
            prompt="Change the color",
            reference_paths=[{"path": str(heic), **REFERENCE}],
            visual_brief=visual_brief(reference=True),
            aspect_ratio="1:1",
            destination=self.output,
        )
        details = paid_gate.gate_request(plan)["details"]
        self.assertIn("ratio 1:1, not compared with the source", "\n".join(details))

    def test_the_prompt_names_the_picture_that_sets_the_ratio(self) -> None:
        arguments, extra, _ = self.cases()["banana_edit"]
        logo, photo = self.home / "logo.png", self.home / "photo.png"
        logo.write_bytes(png(500, 500))
        photo.write_bytes(png(1600, 900))
        (reference,) = arguments["references"]
        arguments["references"] = [
            {**reference, "path": str(logo)},
            {**reference, "path": str(photo)},
        ]
        brief = arguments["visual_brief"]
        brief["references"] = brief["references"] * 2
        planned = call_tool("banana_plan", {**arguments, **extra})
        summary = json.loads(planned["content"][0]["text"])["approval"]["summary"]
        self.assertIn(
            "ratio 1:1 comes from reference 1 of 2: 'logo.png' (500 x 500)", summary
        )
        planned = call_tool(
            "banana_plan", {**arguments, **extra, "aspect_ratio": "1:1"}
        )
        summary = json.loads(planned["content"][0]["text"])["approval"]["summary"]
        self.assertNotIn("comes from", summary)

    def test_every_file_that_a_hook_starts_is_there(self) -> None:
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text("utf-8"))["hooks"]
        commands = [
            hook["command"]
            for entries in hooks.values()
            for entry in entries
            for hook in entry["hooks"]
        ]
        self.assertTrue(commands)
        for command in commands:
            (name,) = re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([^\"]+)\"", command)
            self.assertTrue((ROOT / name).is_file(), name)

    @unittest.skipIf(os.name == "nt", "runs the command in sh")
    def test_a_crash_of_the_paid_tool_hook_is_reported_and_blocks_nothing(self) -> None:
        """Exit 0 hid the crash. Exit 2, Python's code for a missing file, blocks."""
        hooks = json.loads((ROOT / "hooks/hooks.json").read_text("utf-8"))["hooks"]
        (command,) = [
            hook["command"]
            for entry in hooks["PreToolUse"]
            if entry["matcher"].startswith("mcp__")
            for hook in entry["hooks"]
        ]
        script = self.home / "skills/banana/scripts/approval_mcp.py"
        script.parent.mkdir(parents=True)

        def run() -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["/bin/sh", "-c", command],
                env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(self.home)},
                input="{}",
                text=True,
                capture_output=True,
                check=False,
                timeout=20,
            )

        missing = run()
        self.assertEqual((missing.returncode, missing.stdout), (1, ""))
        self.assertIn("approval_mcp.py", missing.stderr)
        script.write_text("raise RuntimeError('broken')\n", "utf-8")
        crashed = run()
        self.assertEqual((crashed.returncode, crashed.stdout), (1, ""))
        self.assertIn("broken", crashed.stderr)
        script.write_text("print('{}')\n", "utf-8")
        self.assertEqual((run().returncode, run().stdout), (0, "{}\n"))

    def test_the_server_does_not_run_as_a_planned_command(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py"), "--plan", "a" * 24],
            input="",
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("run by the Banana tool", result.stderr)


@unittest.skipIf(os.name == "nt", "needs POSIX signals")
class StoppedCallTests(PaidGateTestCase):
    def test_a_stop_by_timeout_prints_the_billing_warning(self) -> None:
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

        def answer(*_args: Any, **_kwargs: Any) -> FakeResponse:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
            return FakeResponse(completed_response())

        self.provider.side_effect = answer
        arguments = [
            "generate.py",
            "--prompt",
            "a mug",
            "--output-dir",
            str(self.output),
        ]
        with (
            mock.patch.object(sys, "argv", [*arguments, "--plan", "0" * 24]),
            mock.patch.object(generate, "approve_or_exit", lambda *_a: "0" * 24),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(generate.main(), 1)
        error = json.loads(stderr.getvalue())
        self.assertEqual(error["code"], "interrupted")
        self.assertIn("may still have been billed", error["message"])


@unittest.skipIf(os.name == "nt", "needs POSIX signals")
class StoppedPortfolioTests(PaidGateTestCase):
    """Ctrl-C must stop the calls that were not sent yet."""

    def setUp(self) -> None:
        super().setUp()
        # A shell starts background jobs with Ctrl-C ignored.
        old = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, old)

    def run_and_stop(self, *, stop_twice: bool = False) -> dict[str, Any]:
        self.sent = 0
        main_thread = threading.main_thread().ident
        assert main_thread is not None
        release = threading.Event()

        def finish_open_calls() -> None:
            # They write to the ledger, so they must end before its folder goes away.
            release.set()
            for thread in threading.enumerate():
                if thread.name.startswith("banana-portfolio"):
                    thread.join(10)

        self.addCleanup(finish_open_calls)

        def answer(*_args: Any, **_kwargs: Any) -> FakeResponse:
            self.sent += 1
            if self.sent == 2:
                signal.pthread_kill(main_thread, signal.SIGINT)
                time.sleep(0.3)
                if stop_twice:
                    signal.pthread_kill(main_thread, signal.SIGINT)
                    release.wait(5)
            return FakeResponse(completed_response())

        self.provider.side_effect = answer
        plan = portfolio.build_portfolio_plan(
            prompts=["a", "b", "c"],
            models=["gemini-nano-banana-3", "gemini-3-pro-image"],
            destination=self.output,
            workers=1,
            visual_brief=visual_brief(reference=False),
        )
        with contextlib.redirect_stderr(io.StringIO()) as self.stderr:
            return portfolio.execute_portfolio(
                portfolio=plan, approve=lambda _plan: "0" * 24
            )

    def test_ctrl_c_sends_nothing_more_and_lists_every_item(self) -> None:
        result = self.run_and_stop()
        self.assertEqual(self.sent, 2)
        self.assertTrue(result["interrupted"])
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["results"]), 2)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["unanswered"], [])
        self.assertEqual(len(result["unsent"]), 4)
        for item in result["results"]:
            self.assertTrue(Path(item["artifacts"][0]["path"]).is_file())
        self.assertIn("4 not sent", self.stderr.getvalue())

    def test_second_ctrl_c_names_the_call_that_may_be_billed(self) -> None:
        result = self.run_and_stop(stop_twice=True)
        self.assertEqual(self.sent, 2)
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(len(result["unsent"]), 4)
        self.assertEqual(len(result["unanswered"]), 1)
        self.assertIn("may still have been billed", result["unanswered"][0]["message"])


if __name__ == "__main__":
    unittest.main()
