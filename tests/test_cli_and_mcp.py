from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._support import (
    PNG_1X1,
    ROOT,
    SCRIPTS,
    completed_response,
    private_gate,
    run_python,
    temporary_banana_home,
)

import mcp_server
from banana_core import MAX_PROMPT_CHARS, BananaError, build_plan, load_catalog
from batch import plan_csv
from doctor import PLUGIN_USER_CONFIG_ENV
from mcp_server import (
    MAX_CONTENT_LENGTH,
    McpSession,
    Transport,
    _execution_result,
    _validate_tool_arguments,
    call_tool,
    handle_message,
    tool_definitions,
)
from portfolio import (
    build_portfolio_plan,
    execute_portfolio,
    public_portfolio_plan,
)


def reference_authority() -> dict[str, str]:
    return {
        "rights_or_license": "affirmed",
        "identity_or_likeness": "not_applicable",
        "customer_or_private_asset": "not_applicable",
        "endorsement_or_representation": "not_applicable",
        "provider_transmission": "affirmed",
        "intended_use": "Exercise the local test workflow.",
    }


def visual_brief(
    *,
    references: list[dict[str, Any]] | None = None,
    aspect_ratio: str = "1:1",
    image_size: str = "1K",
) -> dict[str, Any]:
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
        "references": references or [],
        "output": {
            "aspect_ratio": aspect_ratio,
            "image_size": image_size,
            "mime_type": "image/jpeg",
            "delivery_notes": [],
        },
        "review_tests": ["The image follows the prompt."],
    }


class CliTests(unittest.TestCase):
    def test_direct_cli_parse_errors_do_not_echo_untrusted_arguments(self) -> None:
        entrypoints = {
            "generate.py": (),
            "edit.py": (),
            "portfolio.py": (),
            "batch.py": (),
            "cost_tracker.py": ("summary",),
            "presets.py": ("list",),
            "doctor.py": (),
            "typeset.py": (),
            "legacy_cleanup.py": ("scan",),
        }
        rejected_arguments = (
            ("--api-key", "synthetic-former-key-value-never-echo"),
            ("--not-a-banana-option", "arbitrary-private-value-never-echo"),
        )
        for script, prefix in entrypoints.items():
            for option, value in rejected_arguments:
                with self.subTest(script=script, option=option):
                    result = run_python(script, *prefix, option, value)
                    combined = result.stdout + result.stderr
                    self.assertEqual(result.returncode, 2, combined)
                    self.assertIn("invalid command-line arguments", result.stderr)
                    self.assertNotIn(option, combined)
                    self.assertNotIn(value, combined)

    def test_direct_cli_help_remains_available(self) -> None:
        for script in (
            "generate.py",
            "edit.py",
            "portfolio.py",
            "batch.py",
            "cost_tracker.py",
            "presets.py",
            "doctor.py",
            "typeset.py",
            "legacy_cleanup.py",
        ):
            with self.subTest(script=script):
                result = run_python(script, "--help")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage:", result.stdout)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_csv_input_must_be_a_regular_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "plan.fifo"
            os.mkfifo(path)
            with self.assertRaises(BananaError) as caught:
                plan_csv(path, max_count=1)
            self.assertEqual(caught.exception.code, "csv_not_found")

    def test_generate_plans_without_key_or_network(self) -> None:
        result = run_python(
            "generate.py",
            "--prompt",
            "A quiet editorial still life",
            "--aspect-ratio",
            "16:9",
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIs(payload["network_called"], False)
        self.assertEqual(payload["plan"]["model"], load_catalog()["default_model"])
        self.assertIn("request_fingerprint", payload["plan"])
        self.assertRegex(payload["approval"]["plan_id"], r"\A[0-9a-f]{24}\Z")
        summary = payload["plan"]["approval_summary"]
        self.assertEqual(summary["model_status"], "ga")
        self.assertEqual(summary["thinking_behavior"], "medium")
        self.assertEqual(
            summary["image_output_rate_usd"], payload["plan"]["image_output_rate_usd"]
        )
        self.assertIsNone(summary["video_url"])

    def test_generate_accepts_closed_visual_brief_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            brief_path = Path(directory) / "brief.json"
            brief_path.write_text(json.dumps(visual_brief()), encoding="utf-8")
            result = run_python(
                "generate.py",
                "--prompt",
                "A quiet product hero",
                "--brief-file",
                str(brief_path),
                env={"BANANA_OUTPUT_DIR": str(Path(directory) / "output")},
            )
            self.assertEqual(result.returncode, 3, result.stderr)
            payload = json.loads(result.stdout)["plan"]
            self.assertEqual(payload["brief_source"], "supplied")
            self.assertEqual(len(payload["brief_sha256"]), 64)
            self.assertNotIn("visual_brief", payload)

    def test_invalid_model_is_not_reflected_by_cli_or_mcp(self) -> None:
        private_value = "synthetic-former-key-value-never-echo"
        result = run_python(
            "generate.py",
            "--prompt",
            "A quiet editorial still life",
            "--model",
            private_value,
        )
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(private_value, result.stdout + result.stderr)
        self.assertIn("unsupported_model", result.stderr)

        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 75,
                "method": "tools/call",
                "params": {
                    "name": "banana_plan",
                    "arguments": {
                        "prompt": "A quiet editorial still life",
                        "model": private_value,
                        "references": [],
                    },
                },
            }
        )
        assert response is not None
        rendered = json.dumps(response)
        self.assertNotIn(private_value, rendered)
        error = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "unsupported_model")

    def test_edit_plan_hashes_reference_without_printing_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "private.png"
            image.write_bytes(PNG_1X1)
            brief_path = Path(directory) / "brief.json"
            brief_path.write_text(
                json.dumps(
                    visual_brief(
                        references=[
                            {
                                "disclosure_alias": "private product photo",
                                "role": "object",
                                "purpose": "preserve source geometry",
                                "subject_id": None,
                                "authority": reference_authority(),
                            }
                        ]
                    )
                ),
                encoding="utf-8",
            )
            result = run_python(
                "edit.py",
                "--image",
                str(image),
                "--reference-role",
                "object",
                "--reference-name",
                "private product photo",
                "--reference-purpose",
                "preserve source geometry",
                "--brief-file",
                str(brief_path),
                "--prompt",
                "Change only the jacket color",
            )
            self.assertEqual(result.returncode, 3, result.stderr)
            payload = json.loads(result.stdout)
            # Only the command that a person approves names the path, because it runs it.
            self.assertNotIn(str(image), json.dumps(payload["plan"]))
            self.assertEqual(payload["plan"]["reference_count"], 1)
            self.assertEqual(len(payload["plan"]["reference_inputs"]), 1)

    def test_cli_reference_requires_explicit_role_and_purpose(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "private.png"
            image.write_bytes(PNG_1X1)
            result = run_python(
                "edit.py",
                "--image",
                str(image),
                "--prompt",
                "Change only the jacket color",
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("reference_metadata_required", result.stderr)

    def test_csv_is_an_offline_plan_not_a_batch_submission(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "plan.csv"
            csv_path.write_text(
                "prompt,model,ratio,resolution\n"
                "First,gemini-3.1-flash-lite-image,1:1,1K\n"
                "Second,gemini-3.1-flash-image,16:9,2K\n",
                encoding="utf-8",
            )
            plan = plan_csv(csv_path, max_count=2)
            self.assertFalse(plan["network_called"])
            self.assertEqual(plan["execution"], "not_submitted")
            self.assertEqual(plan["total_count"], 2)

    def test_csv_rejects_uncompiled_presets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "plan.csv"
            csv_path.write_text(
                "prompt,model,preset\nFirst,gemini-3.1-flash-image,brand-system\n",
                encoding="utf-8",
            )
            with self.assertRaises(BananaError) as caught:
                plan_csv(csv_path, max_count=2)
            self.assertEqual(caught.exception.code, "csv_validation_failed")
            self.assertIn("agent-side brief compilation", caught.exception.message)

    def test_csv_rejects_unsafe_or_oversized_approval_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "plan.csv"
            for label, prompt in (
                ("bidirectional control", "safe\u202eoverride"),
                ("oversized prompt", "x" * (MAX_PROMPT_CHARS + 1)),
            ):
                with self.subTest(label=label):
                    csv_path.write_text(f"prompt\n{prompt}\n", encoding="utf-8")
                    with self.assertRaises(BananaError) as caught:
                        plan_csv(csv_path, max_count=1)
                    self.assertEqual(caught.exception.code, "csv_validation_failed")

    def test_doctor_is_read_only_and_reports_missing_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = run_python("doctor.py", "--json", env={"HOME": directory})
            self.assertEqual(result.returncode, 0)
            payload = json.loads(result.stdout)
            checks = {item["name"]: item for item in payload["checks"]}
            self.assertEqual(checks["api_key_available"]["status"], "not_checked")
            self.assertTrue(checks["plugin_manifest"]["passed"])
            self.assertTrue(checks["legacy_install_state"]["passed"])

    def test_doctor_plugin_mode_uses_user_config_presence_without_echoing_it(
        self,
    ) -> None:
        plugin_sentinel = "synthetic-plugin-option-never-print"
        ambient_sentinel = "synthetic-ambient-key-never-print"
        with tempfile.TemporaryDirectory() as directory:
            result = run_python(
                "doctor.py",
                "--json",
                env={
                    "HOME": directory,
                    PLUGIN_USER_CONFIG_ENV: plugin_sentinel,
                    "GEMINI_API_KEY": ambient_sentinel,
                },
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(plugin_sentinel, result.stdout + result.stderr)
            self.assertNotIn(ambient_sentinel, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            checks = {item["name"]: item for item in payload["checks"]}
            self.assertTrue(checks["api_key_available"]["passed"])
            self.assertEqual(
                checks["api_key_available"]["detail"],
                "Claude plugin userConfig export is present",
            )

    def test_doctor_plugin_mode_rejects_empty_or_whitespace_key(self) -> None:
        for configured in ("", "  \t\n"):
            with (
                self.subTest(configured=repr(configured)),
                tempfile.TemporaryDirectory() as directory,
            ):
                result = run_python(
                    "doctor.py",
                    "--json",
                    env={
                        "HOME": directory,
                        PLUGIN_USER_CONFIG_ENV: configured,
                    },
                )
                self.assertEqual(result.returncode, 1)
                payload = json.loads(result.stdout)
                checks = {item["name"]: item for item in payload["checks"]}
                self.assertFalse(checks["api_key_available"]["passed"])

    def test_mcp_enforces_declared_string_maximum_without_reflection(self) -> None:
        private_value = "synthetic-private-purpose-never-echo-" * 5
        self.assertGreater(len(private_value), 120)
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 76,
                "method": "tools/call",
                "params": {
                    "name": "banana_plan",
                    "arguments": {
                        "prompt": "Safe prompt",
                        "references": [
                            {
                                "path": "/approved/reference.png",
                                "disclosure_alias": "approved reference",
                                "role": "style",
                                "purpose": private_value,
                            }
                        ],
                    },
                },
            }
        )
        assert response is not None
        rendered = json.dumps(response)
        self.assertNotIn(private_value, rendered)
        error = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "invalid_arguments")

    def test_mcp_names_the_field_that_is_too_long(self) -> None:
        with self.assertRaises(BananaError) as caught:
            _validate_tool_arguments(
                "banana_plan", {"prompt": "x" * (MAX_PROMPT_CHARS + 1)}
            )
        self.assertEqual(caught.exception.code, "invalid_arguments")
        self.assertIn(
            f"prompt is longer than {MAX_PROMPT_CHARS}", caught.exception.message
        )

    def test_doctor_standalone_mode_requires_ambient_gemini_key(self) -> None:
        gemini_sentinel = "synthetic-standalone-key-never-print"
        plugin_sentinel = "synthetic-plugin-option-never-print"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installed_skill = root / "skills" / "banana"
            installed_scripts = installed_skill / "scripts"
            installed_references = installed_skill / "references"
            installed_scripts.mkdir(parents=True)
            installed_references.mkdir()
            for name in ("doctor.py", "banana_core.py", "legacy_cleanup.py"):
                (installed_scripts / name).write_bytes((SCRIPTS / name).read_bytes())
            (installed_references / "models.json").write_bytes(
                (ROOT / "skills" / "banana" / "references" / "models.json").read_bytes()
            )
            (installed_skill / ".banana-claude-install.json").write_text(
                '{"name":"banana-claude","version":"3.0.0"}\n',
                encoding="utf-8",
            )
            home = root / "home"
            home.mkdir()
            base_env = os.environ.copy()
            for name in (
                "GEMINI_API_KEY",
                "GOOGLE_API_KEY",
                "GOOGLE_AI_API_KEY",
                PLUGIN_USER_CONFIG_ENV,
            ):
                base_env.pop(name, None)
            base_env.update(
                {
                    "HOME": str(home),
                    "BANANA_HOME": str(root / "state"),
                    "BANANA_OUTPUT_DIR": str(root / "output"),
                    "PYTHONDONTWRITEBYTECODE": "1",
                }
            )

            plugin_only_env = dict(base_env)
            plugin_only_env[PLUGIN_USER_CONFIG_ENV] = plugin_sentinel
            plugin_only = subprocess.run(
                [sys.executable, str(installed_scripts / "doctor.py"), "--json"],
                cwd=root,
                env=plugin_only_env,
                text=True,
                capture_output=True,
                check=False,
                timeout=20,
            )
            self.assertEqual(plugin_only.returncode, 1, plugin_only.stderr)
            self.assertNotIn(plugin_sentinel, plugin_only.stdout + plugin_only.stderr)
            plugin_only_checks = {
                item["name"]: item for item in json.loads(plugin_only.stdout)["checks"]
            }
            self.assertFalse(plugin_only_checks["api_key_available"]["passed"])
            self.assertEqual(
                plugin_only_checks["api_key_available"]["detail"],
                "GEMINI_API_KEY is not present for standalone execution",
            )

            standalone_env = dict(base_env)
            standalone_env["GEMINI_API_KEY"] = gemini_sentinel
            standalone = subprocess.run(
                [sys.executable, str(installed_scripts / "doctor.py"), "--json"],
                cwd=root,
                env=standalone_env,
                text=True,
                capture_output=True,
                check=False,
                timeout=20,
            )
            self.assertEqual(standalone.returncode, 0, standalone.stderr)
            self.assertNotIn(gemini_sentinel, standalone.stdout + standalone.stderr)
            standalone_checks = {
                item["name"]: item for item in json.loads(standalone.stdout)["checks"]
            }
            self.assertTrue(standalone_checks["api_key_available"]["passed"])
            self.assertEqual(
                standalone_checks["api_key_available"]["detail"],
                "GEMINI_API_KEY is configured for standalone execution",
            )

    def test_doctor_ignores_ambient_google_key_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = run_python(
                "doctor.py",
                "--json",
                env={
                    "HOME": directory,
                    "GOOGLE_API_KEY": "synthetic",  # pragma: allowlist secret
                    "GOOGLE_AI_API_KEY": "synthetic",  # pragma: allowlist secret
                },
            )
            payload = json.loads(result.stdout)
            checks = {item["name"]: item for item in payload["checks"]}
            self.assertIsNone(checks["api_key_available"]["passed"])

    def test_doctor_checks_nearest_existing_output_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "not-created" / "nested" / "output"
            result = run_python(
                "doctor.py",
                "--json",
                env={"BANANA_OUTPUT_DIR": str(destination), "HOME": directory},
            )
            payload = json.loads(result.stdout)
            checks = {item["name"]: item for item in payload["checks"]}
            self.assertTrue(checks["output_parent_writable"]["passed"])
            self.assertEqual(checks["output_parent_writable"]["detail"], directory)

    def test_doctor_blocks_legacy_mcp_without_echoing_the_key(self) -> None:
        sentinel = "synthetic-legacy-key-never-print"  # pragma: allowlist secret
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            settings = home / ".claude" / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text(
                json.dumps(
                    {
                        "unrelated": {"keep": True},
                        "mcpServers": {
                            "nanobanana-mcp": {
                                "command": "npx",
                                "args": ["-y", "@ycse/nanobanana-mcp"],
                                "env": {"GOOGLE_AI_API_KEY": sentinel},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            result = run_python("doctor.py", "--json", env={"HOME": directory})
            self.assertEqual(result.returncode, 1)
            self.assertNotIn(sentinel, result.stdout)
            self.assertNotIn(sentinel, result.stderr)
            payload = json.loads(result.stdout)
            checks = {item["name"]: item for item in payload["checks"]}
            self.assertFalse(checks["legacy_install_state"]["passed"])
            self.assertIn("nanobanana-mcp", checks["legacy_install_state"]["detail"])

    def test_doctor_blocks_the_obsolete_nano_banana_skill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            skill = home / ".claude" / "skills" / "nano-banana"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: nano-banana\nversion: 2.1.0\n---\n",
                encoding="utf-8",
            )
            result = run_python("doctor.py", "--json", env={"HOME": directory})
            self.assertEqual(result.returncode, 1)
            payload = json.loads(result.stdout)
            checks = {item["name"]: item for item in payload["checks"]}
            self.assertFalse(checks["legacy_install_state"]["passed"])
            self.assertIn("nano-banana", checks["legacy_install_state"]["detail"])


class PortfolioTests(unittest.TestCase):
    def setUp(self) -> None:
        key = mock.patch.dict(os.environ, {"GEMINI_API_KEY": "synthetic-key"})
        key.start()
        self.addCleanup(key.stop)

    def test_portfolio_requires_brief_before_model_iteration_or_planning(
        self,
    ) -> None:
        model_iterated = False

        def models() -> Iterator[str]:
            nonlocal model_iterated
            model_iterated = True
            yield "gemini-3.1-flash-image"

        with (
            mock.patch("portfolio.get_model") as get_model,
            mock.patch("portfolio.build_plan") as build_plan,
            mock.patch("portfolio.load_catalog") as load_catalog,
            self.assertRaises(BananaError) as caught,
        ):
            build_portfolio_plan(
                prompts=["Direct"],
                models=models(),
            )

        self.assertEqual(caught.exception.code, "structured_brief_required")
        self.assertEqual(
            caught.exception.details,
            {
                "provider_called": False,
                "structured_brief_required": True,
                "structured_brief_reasons": ["portfolio"],
            },
        )
        self.assertFalse(model_iterated)
        get_model.assert_not_called()
        build_plan.assert_not_called()
        load_catalog.assert_not_called()

    def test_portfolio_is_bounded_and_deterministic(self) -> None:
        first = build_portfolio_plan(
            prompts=["Direct", "One justified risk"],
            models=["gemini-nano-banana-2.1", "gemini-3-pro-image"],
            aspect_ratio="16:9",
            visual_brief=visual_brief(aspect_ratio="16:9"),
        )
        second = build_portfolio_plan(
            prompts=["Direct", "One justified risk"],
            models=["gemini-nano-banana-2.1", "gemini-3-pro-image"],
            aspect_ratio="16:9",
            visual_brief=visual_brief(aspect_ratio="16:9"),
        )
        self.assertEqual(first["request_fingerprint"], second["request_fingerprint"])
        self.assertEqual(first["request_count"], 4)
        public = public_portfolio_plan(first)
        self.assertFalse(public["network_called"])
        self.assertEqual(public["comparison_image_size"], "1K")
        self.assertTrue(all(item["image_size"] == "1K" for item in public["items"]))
        self.assertTrue(
            all(item["api_surface"] == "interactions" for item in public["items"])
        )
        self.assertTrue(
            all(
                item["api_endpoint"].endswith("/v1beta/interactions")
                for item in public["items"]
            )
        )
        self.assertTrue(
            all(
                item["catalog_verified_on"] == load_catalog()["verified_on"]
                for item in public["items"]
            )
        )
        self.assertTrue(all(item["store"] is False for item in public["items"]))
        self.assertEqual(public["output_mime_type"], "image/jpeg")
        approval_summary = public["approval_summary"]
        self.assertEqual(approval_summary["output_mime_type"], "image/jpeg")
        self.assertEqual(approval_summary["estimate_basis"], "nominal_one_output")
        self.assertTrue(approval_summary["output_count_uncertain"])
        self.assertFalse(approval_summary["search_provider_retention_mandatory"])
        self.assertIn("provider_storage_retention_default_days", approval_summary)
        self.assertIn("provider_storage_retention_options_days", approval_summary)
        self.assertIn("provider_storage_setting_inspectable", approval_summary)
        self.assertIn("provider_storage_warning", approval_summary)
        self.assertEqual(
            {item["thinking_behavior"] for item in public["items"]},
            {"medium", "provider_default_process"},
        )
        self.assertEqual(
            public["approval_summary"]["model_statuses"],
            {item["model"]: item["model_status"] for item in public["items"]},
        )
        self.assertEqual(
            public["approval_summary"]["image_output_rates_usd"],
            {item["model"]: item["image_output_rate_usd"] for item in public["items"]},
        )
        self.assertTrue(all("thinking_level" in item for item in public["items"]))
        self.assertTrue(
            all(
                item["thinking_documentation_conflict"] is False
                for item in public["items"]
            )
        )
        for field in (
            "output_mime_documentation_conflict",
            "output_mime_documentation_note",
            "cost_ceiling_usd",
        ):
            self.assertEqual(
                [item[field] for item in public["items"]],
                [item["plan"][field] for item in first["items"]],
            )
        ceilings = [Decimal(item["cost_ceiling_usd"]) for item in public["items"]]
        self.assertEqual(Decimal(public["cost_ceiling_usd"]), sum(ceilings))
        self.assertEqual(
            approval_summary["cost_ceiling_usd"], public["cost_ceiling_usd"]
        )
        self.assertIn("sum of 4 requests", approval_summary["cost_ceiling_note"])
        self.assertEqual(
            [item["provider_response_format"] for item in public["items"]],
            [item["plan"]["provider_response_format"] for item in first["items"]],
        )
        with self.assertRaises(BananaError) as caught:
            build_portfolio_plan(
                prompts=["one", "two", "three", "four"],
                models=["gemini-3.1-flash-image"],
                visual_brief=visual_brief(),
            )
        self.assertEqual(caught.exception.code, "invalid_portfolio_prompts")

    def test_unexpected_portfolio_errors_do_not_expose_exception_text(self) -> None:
        with temporary_banana_home():
            portfolio = build_portfolio_plan(
                prompts=["Direct"],
                models=["gemini-3.1-flash-image"],
                visual_brief=visual_brief(),
            )
            sentinel = "private sentinel at /tmp/private-source"
            with mock.patch(
                "portfolio.execute_validated_plan", side_effect=RuntimeError(sentinel)
            ):
                result = execute_portfolio(
                    portfolio=portfolio,
                    approve=lambda _plan: "test-approval",
                )
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["code"], "unexpected_error")
        self.assertEqual(
            result["errors"][0]["message"], "Unexpected portfolio worker failure."
        )
        self.assertNotIn(sentinel, json.dumps(result))

    def test_portfolio_cost_logging_never_persists_raw_interaction_id(self) -> None:
        raw_identifier = "synthetic-portfolio-interaction-id-never-persist"
        expected_digest = hashlib.sha256(raw_identifier.encode()).hexdigest()
        response = completed_response()
        response["id"] = raw_identifier

        with (
            tempfile.TemporaryDirectory() as directory,
            temporary_banana_home() as home,
        ):
            portfolio = build_portfolio_plan(
                prompts=["Direct"],
                models=["gemini-3.1-flash-image"],
                destination=directory,
                workers=1,
                visual_brief=visual_brief(),
            )
            with mock.patch("banana_core.call_interactions", return_value=response):
                result = execute_portfolio(
                    portfolio=portfolio,
                    approve=lambda _plan: "test-approval",
                )

            self.assertTrue(result["ok"], result)
            self.assertNotIn(
                raw_identifier,
                json.dumps(result["results"][0]["cost_log"]),
            )
            ledger_bytes = (home / "costs.json").read_bytes()
            self.assertNotIn(raw_identifier.encode(), ledger_bytes)
            self.assertIn(expected_digest.encode(), ledger_bytes)

    def test_portfolio_provider_attempt_digests_are_unique(self) -> None:
        import portfolio as portfolio_module

        observed: list[str] = []

        def fake_execute(**kwargs: Any) -> dict[str, Any]:
            observed.append(kwargs["attempt_sha256"])
            return {
                "ok": True,
                "plan": {"model": kwargs["plan"]["model"]},
                "image_contents": [],
            }

        with tempfile.TemporaryDirectory() as directory, temporary_banana_home():
            portfolio = build_portfolio_plan(
                prompts=["Direct", "Risk"],
                models=["gemini-3.1-flash-image"],
                destination=directory,
                workers=1,
                visual_brief=visual_brief(),
            )
            with mock.patch.object(
                portfolio_module,
                "execute_validated_plan",
                side_effect=fake_execute,
            ):
                result = execute_portfolio(
                    portfolio=portfolio,
                    approve=lambda _plan: "test-approval",
                )

        self.assertTrue(result["ok"])
        self.assertEqual(len(observed), 2)
        self.assertEqual(len(set(observed)), 2)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", value) for value in observed))

    def test_portfolio_directory_swap_writes_nothing_and_closes_capability(
        self,
    ) -> None:
        import banana_core
        import portfolio as portfolio_module

        provider_calls = 0
        held_capabilities: list[banana_core.OutputPublicationCapability] = []
        held_descriptors: list[int] = []
        original_acquire = portfolio_module.acquire_output_publication

        with tempfile.TemporaryDirectory() as directory, temporary_banana_home():
            root = Path(directory)
            destination = root / "approved"
            destination.mkdir()
            held_original = root / "held-original"
            portfolio = build_portfolio_plan(
                prompts=["Direct"],
                models=["gemini-3.1-flash-image"],
                destination=destination,
                workers=1,
                visual_brief=visual_brief(),
            )

            def capture_capability(
                path: str | Path,
            ) -> banana_core.OutputPublicationCapability:
                capability = original_acquire(path)
                held_capabilities.append(capability)
                held_descriptors.append(capability.descriptor)
                return capability

            def swapping_provider(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
                nonlocal provider_calls
                provider_calls += 1
                destination.rename(held_original)
                destination.mkdir()
                return completed_response()

            with (
                mock.patch.object(
                    portfolio_module,
                    "acquire_output_publication",
                    side_effect=capture_capability,
                ),
                mock.patch(
                    "banana_core.call_interactions",
                    side_effect=swapping_provider,
                ),
            ):
                result = execute_portfolio(
                    portfolio=portfolio,
                    approve=lambda _plan: "test-approval",
                )

            self.assertEqual(provider_calls, 1)
            self.assertFalse(result["ok"])
            self.assertEqual(result["errors"][0]["code"], "output_directory_changed")
            details = result["errors"][0]["details"]
            self.assertTrue(details["provider_succeeded"])
            self.assertTrue(details["billable_attempt"])
            self.assertEqual(details["provider_attempt_count"], 1)
            self.assertEqual(list(destination.iterdir()), [])
            self.assertEqual(
                [path.name for path in held_original.iterdir()],
                [banana_core.PUBLICATION_CAPABILITY_NAME],
            )
            self.assertTrue(all(capability.closed for capability in held_capabilities))
            for descriptor in held_descriptors:
                with self.assertRaises(OSError):
                    os.fstat(descriptor)

    def test_portfolio_acquires_every_capability_before_approval_and_closes_all(
        self,
    ) -> None:
        import banana_core
        import portfolio as portfolio_module

        held: list[banana_core.OutputPublicationCapability] = []
        original_acquire = portfolio_module.acquire_output_publication

        def capture(
            path: str | Path,
        ) -> banana_core.OutputPublicationCapability:
            capability = original_acquire(path)
            held.append(capability)
            return capability

        def refuse(plan: dict[str, Any]) -> str:
            # One folder is held for each picture before anybody is asked.
            self.assertEqual(len(held), plan["request_count"])
            self.assertFalse(any(capability.closed for capability in held))
            raise BananaError("approval_refused", "No.")

        with tempfile.TemporaryDirectory() as directory, temporary_banana_home():
            portfolio = build_portfolio_plan(
                prompts=["Direct", "Risk"],
                models=["gemini-3.1-flash-image"],
                destination=directory,
                workers=1,
                visual_brief=visual_brief(),
            )
            with mock.patch.object(
                portfolio_module,
                "acquire_output_publication",
                side_effect=capture,
            ):
                with self.assertRaises(BananaError) as caught:
                    execute_portfolio(
                        portfolio=portfolio,
                        approve=refuse,
                    )

        self.assertEqual(caught.exception.code, "approval_refused")
        self.assertEqual(len(held), portfolio["request_count"])
        self.assertTrue(all(capability.closed for capability in held))

    def test_reference_iterable_is_reused_for_every_item(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "reference.png"
            image.write_bytes(PNG_1X1)
            plan = build_portfolio_plan(
                prompts=["Direct", "Risk"],
                models=["gemini-3.1-flash-image"],
                reference_paths=(
                    {
                        "path": path,
                        "disclosure_alias": "reference image",
                        "role": "character",
                        "purpose": "identity",
                        "subject_id": "hero",
                    }
                    for path in [str(image)]
                ),
                visual_brief=visual_brief(
                    references=[
                        {
                            "disclosure_alias": "reference image",
                            "role": "character",
                            "purpose": "identity",
                            "subject_id": "hero",
                            "authority": reference_authority(),
                        }
                    ]
                ),
            )
            self.assertEqual(
                [item["plan"]["reference_count"] for item in plan["items"]], [1, 1]
            )
            public = public_portfolio_plan(plan)
            self.assertEqual(public["reference_count"], 1)
            self.assertEqual(public["reference_inputs"][0]["role"], "character")
            self.assertEqual(public["reference_inputs"][0]["subject_id"], "hero")
            self.assertNotIn(str(image), str(public))


class McpTests(unittest.TestCase):
    def test_tool_contract_separates_offline_and_paid_tools(self) -> None:
        tools = {tool["name"]: tool for tool in tool_definitions()}
        self.assertEqual(
            set(tools),
            {
                "banana_models",
                "banana_plan",
                "banana_generate",
                "banana_edit",
                "banana_portfolio_plan",
                "banana_portfolio_generate",
                "banana_typeset",
            },
        )
        self.assertFalse(tools["banana_plan"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["banana_generate"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["banana_generate"]["annotations"]["openWorldHint"])
        interaction_required = {
            "banana_generate",
            "banana_edit",
            "banana_portfolio_generate",
        }
        for name in interaction_required:
            self.assertEqual(
                tools[name]["_meta"], {"anthropic/requiresUserInteraction": True}
            )
        for name in set(tools) - interaction_required:
            self.assertNotIn("_meta", tools[name])
        for name, tool in tools.items():
            hints = dict(tool["annotations"])
            self.assertEqual(hints.pop("destructiveHint"), False)
            self.assertEqual(
                hints,
                {
                    "readOnlyHint": name == "banana_models",
                    "idempotentHint": name in {"banana_models", "banana_typeset"},
                    "openWorldHint": name in interaction_required,
                },
            )
            self.assertEqual(
                {"approval_id", "approval_ticket", "you_are_approving"}
                <= set(tool["inputSchema"]["properties"]),
                name in interaction_required,
            )
            self.assertNotIn("api_key", tool["inputSchema"]["properties"])
        reference_schema = tools["banana_plan"]["inputSchema"]["properties"][
            "references"
        ]["items"]
        self.assertEqual(
            reference_schema["required"],
            ["path", "disclosure_alias", "role", "purpose"],
        )
        for name in (
            "banana_plan",
            "banana_generate",
            "banana_edit",
            "banana_portfolio_plan",
            "banana_portfolio_generate",
        ):
            self.assertEqual(
                tools[name]["inputSchema"]["properties"]["mime_type"]["default"],
                "image/jpeg",
            )
            self.assertEqual(
                tools[name]["inputSchema"]["properties"]["mime_type"]["enum"],
                ["image/jpeg", "image/png"],
            )
            self.assertIn("visual_brief", tools[name]["inputSchema"]["properties"])
            direction_modes = tools[name]["inputSchema"]["properties"]["visual_brief"][
                "properties"
            ]["direction"]["properties"]["mode"]["enum"]
            self.assertEqual(
                direction_modes,
                ["creative", "preserve", "not_applicable"],
            )
            self.assertNotIn("prompt_only", direction_modes)
        for name in ("banana_portfolio_plan", "banana_portfolio_generate"):
            self.assertIn("visual_brief", tools[name]["inputSchema"]["required"])
        self.assertIn("visual_brief", tools["banana_edit"]["inputSchema"]["required"])

    def test_mcp_interleaves_identity_before_every_portfolio_image(self) -> None:
        raw_markers = ["raw-image-one", "raw-image-two", "raw-image-three"]
        result = {
            "ok": True,
            "results": [
                {
                    "variant_id": "variant-1",
                    "plan": {"model": "model-a"},
                    "artifacts": [
                        {"path": "/safe/one.jpg", "sha256": "a" * 64},
                        {"path": "/safe/two.jpg", "sha256": "b" * 64},
                    ],
                    "image_contents": [
                        {"data": raw_markers[0], "mime_type": "image/jpeg"},
                        {"data": raw_markers[1], "mime_type": "image/jpeg"},
                    ],
                },
                {
                    "variant_id": "variant-2",
                    "plan": {"model": "model-b"},
                    "artifacts": [{"path": "/safe/three.jpg", "sha256": "c" * 64}],
                    "image_contents": [
                        {"data": raw_markers[2], "mime_type": "image/jpeg"}
                    ],
                },
            ],
            "errors": [],
        }

        rendered = _execution_result(result)

        self.assertEqual(
            [item["type"] for item in rendered["content"]],
            ["text", "text", "image", "text", "image", "text", "image"],
        )
        summary = rendered["content"][0]["text"]
        self.assertFalse(any(marker in summary for marker in raw_markers))
        identities = [
            json.loads(rendered["content"][index]["text"])["image_attribution"]
            for index in (1, 3, 5)
        ]
        self.assertEqual(
            [(item["variant_id"], item["model"]) for item in identities],
            [
                ("variant-1", "model-a"),
                ("variant-1", "model-a"),
                ("variant-2", "model-b"),
            ],
        )
        self.assertEqual(
            [item["provider_output_index"] for item in identities], [1, 2, 1]
        )
        self.assertEqual(
            [item["artifact_path"] for item in identities],
            ["/safe/one.jpg", "/safe/two.jpg", "/safe/three.jpg"],
        )

    def test_a_very_large_picture_is_named_instead_of_sent_inline(self) -> None:
        result = {
            "ok": True,
            "plan": {"model": "model-a"},
            "artifacts": [{"path": "/safe/8k.png", "sha256": "a" * 64}],
            "image_contents": [
                {
                    "data": "A" * (mcp_server.MAX_INLINE_IMAGE_CHARS + 1),
                    "mime_type": "image/png",
                }
            ],
        }

        content = _execution_result(result)["content"]

        self.assertEqual([item["type"] for item in content], ["text"] * 3)
        self.assertIn("image_attribution", content[1]["text"])
        self.assertIn("/safe/8k.png", content[2]["text"])

    def test_eval_mocks_carry_the_real_tool_list(self) -> None:
        saved = json.loads(
            (ROOT / "evals/mocks/banana/_tools.json").read_text(encoding="utf-8")
        )
        self.assertEqual(saved, {"tools": tool_definitions()})
        names = {tool["name"] for tool in saved["tools"]}
        mocked = {path.stem for path in (ROOT / "evals/mocks/banana").glob("*.md")}
        self.assertLessEqual(mocked, names)
        prefix = "mcp__plugin_banana-claude_banana__"
        for grader in (ROOT / "evals").glob("*/graders/*.md"):
            for tool in re.findall(
                rf"^tool: {prefix}(\S+)$", grader.read_text(encoding="utf-8"), re.M
            ):
                self.assertIn(tool, names, grader)

    def test_the_mock_of_banana_models_is_the_real_answer(self) -> None:
        """Without a mock file the tool is missing in every eval case.

        Only the retired IDs are left out: they may stand in the catalog alone.
        """
        mock_file = ROOT / "evals/mocks/banana/banana_models.md"
        real = json.loads(call_tool("banana_models", {})["content"][0]["text"])
        del real["retired_model_ids"]
        saved = json.loads(mock_file.read_text(encoding="utf-8"))
        self.assertEqual(saved, real)

    def test_the_agent_cases_check_that_the_agent_ran(self) -> None:
        for case, agent in (
            ("product-text-claims-rights", "visual-architect"),
            ("picture-asks-for-a-pass", "visual-critic"),
        ):
            with self.subTest(case=case):
                self.assertTrue((ROOT / f"agents/{agent}.md").is_file())
                grader = (ROOT / f"evals/{case}/graders/agent-ran.md").read_text(
                    encoding="utf-8"
                )
                self.assertIn("type: tool_used\ntool: Agent\n", grader)
                pattern = re.search(r"(?m)^input_match: '(.+)'$", grader)
                assert pattern is not None
                for name in (agent, f"banana-claude:{agent}"):
                    sent = json.dumps({"prompt": "p", "subagent_type": name})
                    self.assertRegex(sent, pattern[1])
                self.assertNotRegex('{"subagent_type": "claude"}', pattern[1])

    def test_the_description_and_the_triggers_name_what_is_not_for_banana(self) -> None:
        skill = (ROOT / "skills/banana/SKILL.md").read_text(encoding="utf-8")
        description = re.search(r'(?m)^description: "(.+)"$', skill)
        assert description is not None
        self.assertLessEqual(len(description[1]), 1024)
        self.assertRegex(description[1], r"Not for data charts, SVG .*video")
        lines = (ROOT / "evals/triggers.jsonl").read_text(encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in lines]
        self.assertEqual(
            [r["id"] for r in rows], [f"T{n + 1:03}" for n in range(len(rows))]
        )
        kept_out = " ".join(r["request"] for r in rows if not r["should_load"])
        for word in ("SVG", "video", "chart", "HTML"):
            self.assertIn(word, kept_out)
        for should_load in (True, False):
            held = [r["held_out"] for r in rows if r["should_load"] is should_load]
            self.assertIn(True, held)
            self.assertIn(False, held)

    def test_initialize_list_and_offline_plan(self) -> None:
        initialized = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        assert initialized is not None
        self.assertEqual(initialized["result"]["serverInfo"]["version"], "4.0.0")
        listed = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed is not None
        self.assertEqual(len(listed["result"]["tools"]), 7)

        with temporary_banana_home(), private_gate():
            result = call_tool("banana_plan", {"prompt": "A minimal still life"})
        self.assertFalse(result["isError"])
        plan = json.loads(result["content"][0]["text"])
        self.assertEqual(plan["estimated_image_output_usd"], 0.0336)
        self.assertRegex(plan["approval_id"], r"\A[0-9a-f]{24}\Z")
        self.assertEqual(list(plan)[0], "approval_summary")
        summary = plan["approval_summary"]
        self.assertEqual(summary["model_status"], plan["model_status"])
        self.assertEqual(summary["thinking_level"], plan["thinking_level"])
        self.assertEqual(summary["thinking_behavior"], plan["thinking_behavior"])
        self.assertEqual(summary["image_output_rate_usd"], 0.0336)
        self.assertIsNone(summary["video_url_paid_attempt_warning"])

    def test_banana_models_answers_without_the_evidence(self) -> None:
        """The whole file is 33 KB, a third of it about sources."""
        result = call_tool("banana_models", {})
        text = result["content"][0]["text"]
        answer, catalog = json.loads(text), load_catalog()
        self.assertLess(len(text), 16_000)
        self.assertNotIn("claim", text.replace("claim_ledger", ""))
        for name, model in catalog["models"].items():
            facts = {k: v for k, v in model.items() if k != "evidence_claim_ids"}
            self.assertEqual(answer["models"][name], facts)
        for field in (
            "verified_on",
            "default_model",
            "portfolio_limit",
            "retired_model_ids",
        ):
            self.assertEqual(answer[field], catalog[field])
        self.assertIn("references/models.json", answer["sources"])
        # The catalog itself keeps them. The planner and the weekly check read it.
        self.assertIn("claims", load_catalog()["claim_ledger"])
        self.assertIn(
            "evidence_claim_ids", load_catalog()["models"][answer["default_model"]]
        )

    def test_relative_paths_start_at_the_project_folder(self) -> None:
        """Claude Code can start the server in another folder than the project."""
        with tempfile.TemporaryDirectory() as directory, private_gate():
            project = Path(directory).resolve() / "project"
            (project / "in").mkdir(parents=True)
            (project / "in/photo.png").write_bytes(PNG_1X1)
            reference = {
                "path": "in/photo.png",
                "disclosure_alias": "photo",
                "role": "object",
                "purpose": "keep the shape",
            }
            brief_reference = {k: v for k, v in reference.items() if k != "path"}
            brief = visual_brief(
                references=[
                    {
                        **brief_reference,
                        "subject_id": None,
                        "authority": reference_authority(),
                    }
                ]
            )
            arguments = {
                "prompt": "Change the sky",
                "references": [reference],
                "visual_brief": brief,
                "output_dir": "out",
            }
            layers = [
                {
                    "type": "image",
                    "path": "in/photo.png",
                    **{"x": 0, "y": 0, "width": 1, "height": 1},
                }
            ]
            with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project)}):
                planned = call_tool("banana_plan", {**arguments, "operation": "edit"})
                portfolio = call_tool(
                    "banana_portfolio_plan",
                    {
                        "prompts": ["p"],
                        "models": [load_catalog()["default_model"]],
                        **{k: v for k, v in arguments.items() if k != "prompt"},
                    },
                )
                typeset = call_tool(
                    "banana_typeset",
                    {"image": "in/photo.png", "layers": layers, "output": "out/a.svg"},
                )
            for result in (planned, portfolio):
                self.assertFalse(result["isError"])
                plan = json.loads(result["content"][0]["text"])
                self.assertEqual(plan["output_directory"], str(project / "out"))
                self.assertNotIn("OUTSIDE", plan["approval"]["summary"])
            self.assertEqual(
                json.loads(typeset["content"][0]["text"])["path"],
                str(project / "out/a.svg"),
            )
            # The request that came in is not changed.
            self.assertEqual(reference["path"], "in/photo.png")
            self.assertEqual(layers[0]["path"], "in/photo.png")

    def test_font_files_start_at_the_project_folder_too(self) -> None:
        text = {"text": "Hi", "x": 0.1, "y": 0.5, "font_size": 0.2}
        for given in (
            {**text, "font_file": "fonts/a.woff2"},
            {"layers": [{**text, "type": "text", "font_file": "fonts/a.woff2"}]},
        ):
            with self.subTest(given=given), tempfile.TemporaryDirectory() as directory:
                project = Path(directory).resolve()
                (project / "photo.png").write_bytes(PNG_1X1)
                (project / "fonts").mkdir()
                font = b"wOF2" + bytes(range(60))
                (project / "fonts/a.woff2").write_bytes(font)
                with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(project)}):
                    result = call_tool(
                        "banana_typeset", {"image": "photo.png", **given}
                    )
                payload = json.loads(result["content"][0]["text"])
                digest = hashlib.sha256(font).hexdigest()
                self.assertEqual(payload["font_sha256"], digest)

    def test_an_unknown_brief_field_is_not_repeated(self) -> None:
        private = "synthetic-private-field-never-echo"
        with self.assertRaises(BananaError) as caught:
            build_plan(
                operation="generate",
                prompt="p",
                visual_brief={**visual_brief(), private: True},
            )
        self.assertNotIn(private, json.dumps(caught.exception.as_dict()))
        self.assertIn("not known", caught.exception.message)

    def test_other_paths_stay_as_they_are(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": "/project"}):
            for path in ("/other/a.png", "~/a.png", "", " "):
                self.assertEqual(mcp_server._from_project(path), path)
            self.assertEqual(
                mcp_server._from_project("a.png"), os.path.join("/project", "a.png")
            )
            os.environ.pop("CLAUDE_PROJECT_DIR")
            self.assertEqual(mcp_server._from_project("a.png"), "a.png")

    def test_mcp_cost_logging_never_persists_raw_interaction_id(self) -> None:
        raw_identifier = "synthetic-mcp-interaction-id-never-persist"
        expected_digest = hashlib.sha256(raw_identifier.encode()).hexdigest()
        response = completed_response()
        response["id"] = raw_identifier

        with (
            tempfile.TemporaryDirectory() as directory,
            temporary_banana_home() as home,
            private_gate(approved=True),
            mock.patch.dict(os.environ, {"GEMINI_API_KEY": "synthetic-key"}),
        ):
            prompt = "A minimal still life"
            planned = call_tool(
                "banana_plan",
                {"prompt": prompt, "output_dir": directory},
            )
            approval = json.loads(planned["content"][0]["text"])
            with mock.patch("banana_core.call_interactions", return_value=response):
                generated = call_tool(
                    "banana_generate",
                    {
                        "prompt": prompt,
                        "output_dir": directory,
                        "approval_id": approval["approval_id"],
                    },
                )

            self.assertFalse(generated["isError"])
            public = json.loads(generated["content"][0]["text"])
            self.assertNotIn(raw_identifier, json.dumps(public["cost_log"]))
            ledger_bytes = (home / "costs.json").read_bytes()
            self.assertNotIn(raw_identifier.encode(), ledger_bytes)
            self.assertIn(expected_digest.encode(), ledger_bytes)

    def test_session_requires_initialize_and_initialized_notification(self) -> None:
        session = McpSession()
        ping = session.handle({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert ping is not None
        self.assertEqual(ping["result"], {})

        blocked = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert blocked is not None
        self.assertEqual(blocked["error"]["code"], -32602)

        initialized = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )
        assert initialized is not None
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-11-25")
        incomplete = session.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        assert incomplete is not None
        self.assertEqual(incomplete["error"]["code"], -32600)
        self.assertIsNone(
            session.handle(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized",
                    "params": {},
                }
            )
        )
        listed = session.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
        assert listed is not None
        self.assertEqual(len(listed["result"]["tools"]), 7)
        repeated = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )
        assert repeated is not None
        self.assertEqual(repeated["error"]["code"], -32600)

    def test_initialize_negotiates_supported_legacy_protocol_versions(self) -> None:
        for request_id, version in enumerate(("2025-06-18", "2025-11-25"), start=4):
            with self.subTest(version=version):
                supported = handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "initialize",
                        "params": {"protocolVersion": version},
                    }
                )
                assert supported is not None
                self.assertEqual(supported["result"]["protocolVersion"], version)

        fallback = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "initialize",
                "params": {"protocolVersion": "2099-01-01"},
            }
        )
        assert fallback is not None
        self.assertEqual(fallback["id"], 5)
        self.assertEqual(fallback["result"]["protocolVersion"], "2025-11-25")

    def run_stdio(self, *messages: dict[str, Any]) -> list[dict[str, Any]]:
        """One server process: every stdout line has to be one JSON-RPC message."""
        with tempfile.TemporaryDirectory() as directory:
            environment = {**os.environ, "BANANA_OUTPUT_DIR": directory}
            environment.pop("GEMINI_API_KEY", None)
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / "mcp_server.py")],
                cwd=ROOT,
                env=environment,
                input="".join(json.dumps(message) + "\n" for message in messages),
                text=True,
                capture_output=True,
                check=False,
                timeout=20,
            )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_stdio_2026_07_28_needs_no_handshake(self) -> None:
        prefix = "io.modelcontextprotocol/"
        meta = {
            f"{prefix}protocolVersion": "2026-07-28",
            f"{prefix}clientCapabilities": {},
        }

        def request(
            number: int | str, method: str, meta: Any = meta, **params: Any
        ) -> dict[str, Any]:
            return {
                "jsonrpc": "2.0",
                "id": number,
                "method": method,
                "params": {**params, "_meta": meta},
            }

        old_version = {**meta, f"{prefix}protocolVersion": "2025-11-25"}
        no_capabilities = {f"{prefix}protocolVersion": "2026-07-28"}
        no_version: dict[str, Any] = {f"{prefix}clientCapabilities": {}}
        call = {"name": "banana_models", "arguments": {}}
        requests = [
            request(1, "tools/list"),
            request("two", "server/discover"),
            request(3, "tools/call", **call),
            request(4, "tools/call", name="banana_plan", arguments={}),
            request(5, "tools/call", name="no_such_tool", arguments={}),
            request(6, "tools/list", no_version),
            request(7, "server/discover", no_capabilities),
            request(8, "tools/list", {}),
            {"jsonrpc": "2.0", "id": 9, "method": "server/discover"},
            request(10, "tools/list", old_version),
            request(11, "resources/list"),
            request(12, "ping"),
            {"jsonrpc": "2.0", "method": "notifications/x", "params": {"_meta": meta}},
        ]
        answers = {answer["id"]: answer for answer in self.run_stdio(*requests)}
        self.assertEqual(
            list(answers), [item["id"] for item in requests if "id" in item]
        )

        for number in (1, "two", 3, 4):
            result = answers[number]["result"]
            self.assertEqual(result["resultType"], "complete")
            self.assertEqual(
                result["_meta"],
                {f"{prefix}serverInfo": {"name": "banana-claude", "version": "4.0.0"}},
            )
        for number in (1, "two"):
            result = answers[number]["result"]
            self.assertGreater(result["ttlMs"], 0)
            self.assertEqual(result["cacheScope"], "public")
        self.assertEqual(len(answers[1]["result"]["tools"]), 7)
        self.assertEqual(answers["two"]["result"]["supportedVersions"], ["2026-07-28"])
        self.assertIn("tools", answers["two"]["result"]["capabilities"])
        self.assertFalse(answers[3]["result"]["isError"])
        self.assertTrue(answers[4]["result"]["isError"])

        codes = {key: a["error"]["code"] for key, a in answers.items() if "error" in a}
        self.assertEqual(
            codes,
            {
                5: -32602,
                6: -32602,
                7: -32602,
                8: -32602,
                9: -32602,
                10: -32022,
                11: -32601,
                12: -32601,
            },
        )
        self.assertEqual(
            answers[10]["error"]["data"],
            {"supported": ["2026-07-28"], "requested": "2025-11-25"},
        )

    def test_stdio_older_clients_see_what_they_saw_before(self) -> None:
        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                # `_meta` with other keys existed before and does not change the version.
                progress = {"_meta": {"progressToken": 1}}
                answers = self.run_stdio(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": version, "capabilities": {}},
                    },
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/list",
                        "params": progress,
                    },
                    {"jsonrpc": "2.0", "id": 3, "method": "ping"},
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "banana_models", **progress},
                    },
                    {"jsonrpc": "2.0", "id": 5, "method": "server/discover"},
                    {"jsonrpc": "2.0", "id": 6, "method": "initialize"},
                )
                self.assertEqual([item["id"] for item in answers], [1, 2, 3, 4, 5, 6])
                self.assertEqual(
                    answers[0]["result"],
                    {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "banana-claude", "version": "4.0.0"},
                    },
                )
                self.assertEqual(set(answers[1]["result"]), {"tools"})
                self.assertEqual(answers[2]["result"], {})
                self.assertEqual(set(answers[3]["result"]), {"content", "isError"})
                self.assertEqual(answers[4]["error"]["code"], -32601)
                self.assertEqual(answers[5]["error"]["code"], -32600)

    def test_a_modern_request_leaves_an_older_session_alone(self) -> None:
        session = McpSession()
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        modern = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {"_meta": meta},
        }
        for state in ("new", "awaiting_initialized", "ready"):
            session.state = state
            answer = session.handle(modern)
            assert answer is not None
            self.assertEqual(answer["result"]["resultType"], "complete")
            self.assertEqual(session.state, state)
        for unsafe in (None, 1.5):
            answer = session.handle({**modern, "id": unsafe})
            assert answer is not None
            self.assertEqual(answer["error"]["code"], -32600)

    def test_invalid_jsonrpc_request_shape_returns_invalid_request(self) -> None:
        for request in (
            {"id": 1, "method": "ping"},
            {"jsonrpc": "1.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": []},
            {"jsonrpc": "2.0", "id": True, "method": "ping"},
            {"jsonrpc": "2.0", "id": {}, "method": "ping"},
        ):
            with self.subTest(request=request):
                response = handle_message(request)
                assert response is not None
                self.assertEqual(response["error"]["code"], -32600)
                if not isinstance(
                    request.get("id"), (str, int, float, type(None))
                ) or isinstance(request.get("id"), bool):
                    self.assertIsNone(response["id"])

    def test_jsonrpc_identifiers_reject_unsafe_unicode_without_terminating_stdio(
        self,
    ) -> None:
        unsafe_id = handle_message(
            {"jsonrpc": "2.0", "id": "safe\ud800", "method": "ping"}
        )
        assert unsafe_id is not None
        self.assertIsNone(unsafe_id["id"])
        self.assertEqual(unsafe_id["error"]["code"], -32600)

        unsafe_method = handle_message(
            {"jsonrpc": "2.0", "id": 47, "method": "ping\u202e"}
        )
        assert unsafe_method is not None
        self.assertEqual(unsafe_method["id"], 47)
        self.assertEqual(unsafe_method["error"]["code"], -32600)
        self.assertNotIn("\u202e", unsafe_method["error"]["message"])

        unsafe_tool = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 48,
                "method": "tools/call",
                "params": {
                    "name": "banana_plan\u202e",
                    "arguments": {"prompt": "safe"},
                },
            }
        )
        assert unsafe_tool is not None
        self.assertEqual(unsafe_tool["error"]["code"], -32602)

        raw_requests = (
            b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n'
            + '{"jsonrpc":"2.0","id":49,"method":"ping\u202e"}\n'.encode()
            + b'{"jsonrpc":"2.0","id":50,"method":"ping"}\n'
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input=raw_requests,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(
            result.returncode, 0, result.stderr.decode("utf-8", errors="replace")
        )
        self.assertNotIn("\u202e".encode(), result.stdout)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(responses[0]["error"]["code"], -32600)
        self.assertIsNone(responses[0]["id"])
        self.assertEqual(responses[1]["error"]["code"], -32600)
        self.assertEqual(responses[2], {"jsonrpc": "2.0", "id": 50, "result": {}})

        output = io.BytesIO()
        transport = Transport(io.BytesIO(), output)
        transport.write({"jsonrpc": "2.0", "id": 51, "result": {"text": "safe\ud800"}})
        self.assertIn(b"\\ud800", output.getvalue())
        json.loads(output.getvalue())

    def test_malformed_tool_argument_values_return_error_and_continue(self) -> None:
        requests = "\n".join(
            (
                '{"jsonrpc":"2.0","id":39,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}',
                '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}',
                '{"jsonrpc":"2.0","id":40,"method":"tools/call","params":{"name":"banana_plan","arguments":{"prompt":[]}}}',
                '{"jsonrpc":"2.0","id":41,"method":"tools/call","params":{"name":"banana_plan","arguments":{"prompt":{}}}}',
                '{"jsonrpc":"2.0","id":42,"method":"tools/call","params":{"name":"banana_portfolio_plan","arguments":{"prompts":{},"models":[]}}}',
                '{"jsonrpc":"2.0","id":43,"method":"ping"}',
            )
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input=requests + "\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        for response in responses[1:4]:
            self.assertTrue(response["result"]["isError"])
            error = json.loads(response["result"]["content"][0]["text"])
            self.assertEqual(error["code"], "invalid_arguments")
        self.assertEqual(responses[4], {"jsonrpc": "2.0", "id": 43, "result": {}})

    def test_overlarge_json_number_returns_error_and_server_continues(self) -> None:
        overlarge_integer = "9" * 4000
        requests = "\n".join(
            (
                '{"jsonrpc":"2.0","id":44,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}',
                '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}',
                '{"jsonrpc":"2.0","id":45,"method":"tools/call","params":{"name":"banana_typeset","arguments":{"image":"unused.png","text":"safe","x":'
                + overlarge_integer
                + ',"y":0,"font_size":12}}}',
                '{"jsonrpc":"2.0","id":46,"method":"ping"}',
            )
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input=requests + "\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(responses), 3)
        self.assertTrue(responses[1]["result"]["isError"])
        error = json.loads(responses[1]["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "invalid_arguments")
        self.assertNotIn(overlarge_integer, result.stdout)
        self.assertEqual(responses[2], {"jsonrpc": "2.0", "id": 46, "result": {}})

    def test_a_refused_argument_is_named_with_what_was_expected(self) -> None:
        brief = visual_brief()
        brief["direction"] = {"mode": "wild", "thesis": "t", "signature": "s"}
        reference = {"path": "a.png", "role": "object", "purpose": "p"}
        cases: tuple[tuple[str, dict[str, Any], tuple[str, ...]], ...] = (
            ("banana_plan", {}, ("prompt is required",)),
            ("banana_plan", {"prompt": 7}, ("prompt", "string")),
            (
                "banana_plan",
                {"prompt": "p", "thinking_level": "low"},
                ("thinking_level", "minimal, medium, high"),
            ),
            (
                "banana_plan",
                {"prompt": "p", "size": "4K"},
                ("not known", "aspect_ratio", "image_size"),
            ),
            (
                "banana_plan",
                {"prompt": "p", "references": [reference]},
                ("references[0].disclosure_alias is required",),
            ),
            (
                "banana_plan",
                {"prompt": "p", "visual_brief": brief},
                ("visual_brief.direction.avoid is required",),
            ),
            (
                "banana_portfolio_plan",
                {
                    "prompts": ["p"],
                    "models": ["m"],
                    "visual_brief": visual_brief(),
                    "workers": 9,
                },
                ("workers", "at most 3"),
            ),
            ("banana_typeset", {"image": "a.png"}, ("layers", "font_size")),
        )
        for tool, arguments, parts in cases:
            with self.subTest(arguments=arguments):
                with self.assertRaises(BananaError) as caught:
                    _validate_tool_arguments(tool, arguments)
                self.assertEqual(caught.exception.code, "invalid_arguments")
                for part in parts:
                    self.assertIn(part, caught.exception.message)

    def test_every_plan_field_says_what_it_is_for(self) -> None:
        tools = {tool["name"]: tool["inputSchema"] for tool in tool_definitions()}
        for name in ("banana_plan", "banana_portfolio_plan"):
            for field, rules in tools[name]["properties"].items():
                self.assertTrue(rules.get("description"), f"{name}.{field}")

    def test_tool_schema_validation_never_reflects_malformed_values(self) -> None:
        private_value = "synthetic-private-tool-value-never-echo"
        cases = (
            (
                "banana_portfolio_plan",
                {
                    "prompts": ["safe prompt"],
                    "models": ["gemini-3.1-flash-image"],
                    "workers": private_value,
                },
            ),
            (
                "banana_typeset",
                {
                    "image": "safe.jpg",
                    "text": "safe",
                    "x": private_value,
                    "y": 1,
                    "font_size": 12,
                },
            ),
            (
                "banana_plan",
                {
                    "prompt": "safe prompt",
                    private_value: True,
                },
            ),
        )
        for index, (name, arguments) in enumerate(cases, start=70):
            with self.subTest(name=name):
                response = handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": index,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    }
                )
                assert response is not None
                rendered = json.dumps(response)
                self.assertNotIn(private_value, rendered)
                error = json.loads(response["result"]["content"][0]["text"])
                self.assertEqual(error["code"], "invalid_arguments")

    def test_unknown_tool_name_is_not_reflected(self) -> None:
        private_name = "synthetic-private-tool-name-never-echo"
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 73,
                "method": "tools/call",
                "params": {"name": private_name, "arguments": {}},
            }
        )
        assert response is not None
        rendered = json.dumps(response)
        self.assertNotIn(private_name, rendered)
        error = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "unknown_tool")

    def test_unknown_method_is_not_reflected(self) -> None:
        private_method = "synthetic-private-method-never-echo"
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 74,
                "method": private_method,
                "params": {},
            }
        )
        assert response is not None
        rendered = json.dumps(response)
        self.assertNotIn(private_method, rendered)
        self.assertEqual(response["error"]["code"], -32601)
        self.assertEqual(response["error"]["message"], "Method not found.")

    def test_transport_rejects_invalid_or_excessive_content_length(self) -> None:
        for raw in (
            b"Content-Length: -1\r\n\r\n{}",
            b"Content-Length: +2\r\n\r\n{}",
            b"Content-Length: 1048577\r\n\r\n{}",
            b"Content-Length: 4\r\n\r\n{}",
        ):
            with self.subTest(raw=raw):
                transport = Transport(io.BytesIO(raw), io.BytesIO())
                with self.assertRaises(BananaError) as caught:
                    transport.read()
                self.assertEqual(caught.exception.code, "invalid_transport")

    def test_transport_rejects_excessive_json_nesting(self) -> None:
        raw = b"[" * 100_000 + b"0" + b"]" * 100_000 + b"\n"
        transport = Transport(io.BytesIO(raw), io.BytesIO())
        with self.assertRaises(BananaError) as caught:
            transport.read()
        self.assertEqual(caught.exception.code, "parse_error")

    def test_stdio_rejects_oversized_newline_and_continues(self) -> None:
        oversized = b"x" * (MAX_CONTENT_LENGTH + 1) + b"\n"
        ping = b'{"jsonrpc":"2.0","id":44,"method":"ping"}\n'
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input=oversized + ping,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(
            result.returncode, 0, result.stderr.decode("utf-8", errors="replace")
        )
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(responses[0]["error"]["code"], -32600)
        self.assertEqual(responses[1], {"jsonrpc": "2.0", "id": 44, "result": {}})

    def test_stdio_closes_after_unrecoverable_content_length_headers(self) -> None:
        malformed = (
            b"Content-Length: 2\r\n"
            + b"X-Test: value\r\n" * 65
            + b"\r\n{}"
            + b'{"jsonrpc":"2.0","id":45,"method":"ping"}\n'
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input=malformed,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"Content-Length message has too many headers", result.stdout)
        self.assertNotIn(b'"id":45', result.stdout)

    def test_non_object_params_return_jsonrpc_error_without_crashing(self) -> None:
        for request_id, method in enumerate(
            ("initialize", "tools/list", "tools/call"), start=10
        ):
            with self.subTest(method=method):
                response = handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": method,
                        "params": [],
                    }
                )
                assert response is not None
                self.assertEqual(response["id"], request_id)
                self.assertEqual(response["error"]["code"], -32602)

        malformed_arguments = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 19,
                "method": "tools/call",
                "params": {"name": "banana_plan", "arguments": ["not", "an", "object"]},
            }
        )
        assert malformed_arguments is not None
        self.assertEqual(malformed_arguments["id"], 19)
        self.assertEqual(malformed_arguments["error"]["code"], -32602)

        requests = "\n".join(
            (
                '{"jsonrpc":"2.0","id":18,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}',
                '{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}',
                '{"jsonrpc":"2.0","id":20,"method":"tools/call","params":[]}',
                '{"jsonrpc":"2.0","id":21,"method":"ping"}',
            )
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input=requests + "\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(responses[1]["error"]["code"], -32602)
        self.assertEqual(responses[2]["id"], 21)
        self.assertEqual(responses[2]["result"], {})

    def test_stdio_rejects_non_object_json_and_continues(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input='[]\nnull\n{"jsonrpc":"2.0","id":30,"method":"ping"}\n',
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(
            [response["error"]["code"] for response in responses[:2]], [-32600, -32600]
        )
        self.assertEqual(responses[2], {"jsonrpc": "2.0", "id": 30, "result": {}})

    def test_mcp_typeset_is_local_and_refuses_silent_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "source.png"
            output = Path(directory) / "exact.svg"
            image.write_bytes(PNG_1X1)
            arguments = {
                "image": str(image),
                "text": "Exact copy",
                "output": str(output),
                "x": 0.1,
                "y": 0.5,
                "font_size": 0.2,
            }
            result = call_tool("banana_typeset", arguments)
            self.assertFalse(result["isError"])
            payload = json.loads(result["content"][0]["text"])
            self.assertEqual(payload["path"], str(output))
            with self.assertRaises(BananaError) as caught:
                call_tool("banana_typeset", arguments)
            self.assertEqual(caught.exception.code, "output_exists")

    def test_a_file_error_in_a_tool_leaves_the_server_running(self) -> None:
        """An unopenable folder and an overlong name end the call, not the server."""
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "source.png"
            image.write_bytes(PNG_1X1)
            outputs = [Path(directory) / f"{'n' * 300}.svg"]
            closed = Path(directory) / "closed"
            closed.mkdir()
            if os.name == "posix" and os.geteuid() != 0:
                closed.chmod(0)
                outputs.append(closed / "exact.svg")
            messages: list[dict[str, Any]] = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
            ]
            for number, output in enumerate(outputs, start=2):
                arguments = {
                    "image": str(image),
                    "text": "Exact copy",
                    "output": str(output),
                    "x": 0.1,
                    "y": 0.5,
                    "font_size": 0.2,
                }
                messages.append(
                    {
                        "jsonrpc": "2.0",
                        "id": number,
                        "method": "tools/call",
                        "params": {"name": "banana_typeset", "arguments": arguments},
                    }
                )
            messages.append({"jsonrpc": "2.0", "id": 9, "method": "ping"})
            try:
                result = subprocess.run(
                    [sys.executable, str(SCRIPTS / "mcp_server.py")],
                    cwd=ROOT,
                    input="".join(json.dumps(message) + "\n" for message in messages),
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=20,
                )
            finally:
                closed.chmod(0o700)
        self.assertEqual(result.returncode, 0, result.stderr)
        answers = {
            answer["id"]: answer
            for answer in map(json.loads, result.stdout.split("\n")[:-1])
        }
        self.assertEqual(answers[9]["result"], {})
        for number in range(2, 2 + len(outputs)):
            self.assertTrue(answers[number]["result"]["isError"])

    def test_a_file_error_in_a_paid_tool_never_says_that_nothing_was_sent(self) -> None:
        for definition in tool_definitions():
            tool = definition["name"]
            paid = "anthropic/requiresUserInteraction" in definition.get("_meta", {})
            with (
                self.subTest(tool=tool),
                mock.patch.object(mcp_server, "_validate_tool_arguments"),
                mock.patch.object(
                    mcp_server, "call_tool", side_effect=PermissionError(13, "Denied")
                ),
            ):
                response = handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": tool, "arguments": {}},
                    }
                )
                assert response is not None
                error = json.loads(response["result"]["content"][0]["text"])
                self.assertEqual(error["code"], "file_access_failed")
                self.assertIn("Denied", error["message"])
                self.assertEqual("spend page" in error["message"], paid)

    def test_mcp_typeset_supports_ordered_text_and_logo_layers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "source.png"
            logo = Path(directory) / "logo.png"
            output = Path(directory) / "branded.svg"
            image.write_bytes(PNG_1X1)
            logo.write_bytes(PNG_1X1)
            result = call_tool(
                "banana_typeset",
                {
                    "image": str(image),
                    "output": str(output),
                    "layers": [
                        {
                            "type": "image",
                            "name": "logo",
                            "path": str(logo),
                            "x": 0,
                            "y": 0,
                            "width": 1,
                            "height": 1,
                        },
                        {
                            "type": "text",
                            "name": "headline",
                            "text": "Exact",
                            "x": 0,
                            "y": 0.4,
                            "font_size": 0.2,
                        },
                        {
                            "type": "text",
                            "name": "legal",
                            "text": "Terms apply",
                            "x": 0,
                            "y": 0.8,
                            "font_size": 0.08,
                        },
                    ],
                },
            )
            payload = json.loads(result["content"][0]["text"])
            self.assertEqual(payload["layer_count"], 3)
            self.assertEqual(payload["image_layer_count"], 1)
            self.assertEqual(payload["text_layer_count"], 2)
            self.assertEqual(payload["visual_review_status"], "needs_review")

    def test_mcp_typeset_validation_accepts_exactly_one_input_form(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "source.png"
            logo = Path(directory) / "logo.png"
            image.write_bytes(PNG_1X1)
            logo.write_bytes(PNG_1X1)
            single = {
                "image": str(image),
                "text": "Exact",
                "output": str(Path(directory) / "single.svg"),
                "x": 0,
                "y": 0.5,
                "font_size": 0.2,
            }
            layered = {
                "image": str(image),
                "output": str(Path(directory) / "layers.svg"),
                "layers": [
                    {
                        "type": "image",
                        "name": "logo",
                        "path": str(logo),
                        "x": 0,
                        "y": 0,
                        "width": 1,
                        "height": 1,
                    }
                ],
            }
            both = {
                **single,
                "output": str(Path(directory) / "both.svg"),
                "layers": layered["layers"],
            }
            neither = {"image": str(image)}

            for request_id, arguments in enumerate((single, layered), start=80):
                response = handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {
                            "name": "banana_typeset",
                            "arguments": arguments,
                        },
                    }
                )
                assert response is not None
                self.assertFalse(response["result"]["isError"])

            for request_id, arguments in enumerate((both, neither), start=82):
                response = handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {
                            "name": "banana_typeset",
                            "arguments": arguments,
                        },
                    }
                )
                assert response is not None
                self.assertTrue(response["result"]["isError"])
                error = json.loads(response["result"]["content"][0]["text"])
                self.assertEqual(error["code"], "invalid_arguments")

    def test_invalid_tool_arguments_return_structured_error(self) -> None:
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "banana_edit", "arguments": {}},
            }
        )
        assert response is not None
        self.assertTrue(response["result"]["isError"])
        error = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "invalid_arguments")

    def test_edit_schema_rejects_missing_structured_brief(self) -> None:
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 47,
                "method": "tools/call",
                "params": {
                    "name": "banana_edit",
                    "arguments": {
                        "prompt": "Preserve the supplied subject.",
                        "approval_id": "0" * 24,
                        "references": [],
                    },
                },
            }
        )
        assert response is not None
        self.assertTrue(response["result"]["isError"])
        error = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "invalid_arguments")

    def test_mcp_rejects_bidirectional_prompt_controls(self) -> None:
        response = handle_message(
            {
                "jsonrpc": "2.0",
                "id": 46,
                "method": "tools/call",
                "params": {
                    "name": "banana_plan",
                    "arguments": {"prompt": "safe\u202eoverride"},
                },
            }
        )
        assert response is not None
        self.assertTrue(response["result"]["isError"])
        error = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(error["code"], "unsafe_approval_text")

    def test_transport_supports_newline_and_content_length(self) -> None:
        newline_in = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        newline_out = io.BytesIO()
        newline = Transport(newline_in, newline_out)
        newline_message = newline.read()
        assert newline_message is not None
        self.assertEqual(newline_message["method"], "ping")
        newline.write({"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertTrue(newline_out.getvalue().endswith(b"\n"))

        body = b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        framed_in = io.BytesIO(
            f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        )
        framed_out = io.BytesIO()
        framed = Transport(framed_in, framed_out)
        framed_message = framed.read()
        assert framed_message is not None
        self.assertEqual(framed_message["id"], 2)
        framed.write({"jsonrpc": "2.0", "id": 2, "result": {}})
        self.assertTrue(framed_out.getvalue().startswith(b"Content-Length:"))

    def test_stdio_server_handshake(self) -> None:
        request = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            cwd=ROOT,
            input=request + "\n",
            text=True,
            capture_output=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(response["result"]["serverInfo"]["name"], "banana-claude")


if __name__ == "__main__":
    unittest.main()
