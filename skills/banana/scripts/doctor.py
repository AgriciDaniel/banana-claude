#!/usr/bin/env python3
"""Installation and configuration checks for Banana Claude.

Read-only, except --move-old-copies, which asks in the person's own terminal.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

# `python3 -I` leaves the script's own folder out of the path.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from banana_core import (
    CATALOG_PATH,
    BananaError,
    SecretSafeArgumentParser,
    load_catalog,
    output_directory,
)
from legacy_cleanup import CleanupError, inspect_state

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
PLUGIN_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_MANIFEST = PLUGIN_ROOT / ".claude-plugin" / "plugin.json"
MCP_CONFIG = PLUGIN_ROOT / ".mcp.json"
STANDALONE_MARKER = SKILL_DIR / ".banana-claude-install.json"
PLUGIN_USER_CONFIG_ENV = "CLAUDE_PLUGIN_OPTION_GOOGLE_AI_API_KEY"


# Earlier installers left these in the skills folder, where Claude Code loads them.
# A 3.x copy pays without a person's approval.
OLD_COPY_PREFIXES = ("banana.backup-", "banana.removed-")
EXIT_NOT_APPROVED = 3


def _skills_folder() -> Path:
    return Path.home() / ".claude" / "skills"


def old_copies() -> list[Path]:
    """Backups and removed copies that Claude Code still loads as skills."""
    folder = _skills_folder()
    return sorted(
        path.parent
        for path in folder.glob("*/SKILL.md")
        if path.parent.name.startswith(OLD_COPY_PREFIXES)
    )


def _outdated_standalone() -> Path | None:
    """The active standalone skill, when it is older than the approval gate."""
    skill = _skills_folder() / "banana"
    try:
        marker = json.loads(
            (skill / STANDALONE_MARKER.name).read_text(encoding="utf-8")
        )
        old = int(str(marker["version"]).split(".")[0]) < 4
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return skill if old else None


def move_command() -> str:
    return f"python3 -I {shlex.quote(os.path.abspath(__file__))} --move-old-copies"


def move_old_copies() -> int:
    """Name the old copies, and move them out after a typed yes. Nothing is deleted."""
    copies = old_copies()
    if not copies:
        return 0
    target = Path.home() / ".claude" / "banana-backups"
    print("Claude Code still loads these old Banana copies as skills:")
    for copy in copies:
        print(f"  {copy}")
    print("A 3.x copy can make paid calls without asking you.")
    in_terminal = sys.stdin.isatty() and sys.stdout.isatty()
    if os.environ.get("CLAUDE_CODE_CHILD_SESSION") or not in_terminal:
        print(f"To move them to {target}, run this in your own terminal window:")
        print(f"  {move_command()}")
        return EXIT_NOT_APPROVED
    print(f"\nTo move them to {target}, type 'move' and press enter.")
    print("Anything else leaves them where they are.")
    try:
        answer = input("> ").strip()
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer != "move":
        print("Nothing was moved.")
        return EXIT_NOT_APPROVED
    failed = False
    for copy in copies:
        try:
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            destination = target / copy.name
            number = 1
            while os.path.lexists(destination):
                number += 1
                destination = target / f"{copy.name}-{number}"
            copy.rename(destination)
            print(f"Moved to {destination}")
        except OSError as exc:
            failed = True
            print(f"Not moved: {copy} ({exc.strerror}). Move it by hand.")
    return 1 if failed else 0


def _check(name: str, passed: bool | None, detail: str) -> dict[str, Any]:
    """One result. `passed` is None when this process cannot do the check."""
    status = "not_checked" if passed is None else "pass" if passed else "fail"
    return {"name": name, "status": status, "passed": passed, "detail": detail}


def _nearest_existing_path(path: Path) -> Path:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def run_checks() -> list[dict[str, Any]]:
    plugin_mode = PLUGIN_MANIFEST.is_file() and MCP_CONFIG.is_file()
    standalone_mode = STANDALONE_MARKER.is_file()
    checks = [
        _check(
            "python_version",
            sys.version_info >= (3, 11),
            f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        ),
        _check(
            "installation_layout",
            plugin_mode or standalone_mode,
            "plugin"
            if plugin_mode
            else "standalone"
            if standalone_mode
            else "unrecognized",
        ),
        _check(
            "plugin_manifest",
            PLUGIN_MANIFEST.is_file() or standalone_mode,
            str(PLUGIN_MANIFEST)
            if PLUGIN_MANIFEST.is_file()
            else "not applicable to standalone install",
        ),
        _check(
            "bundled_mcp_config",
            MCP_CONFIG.is_file() or standalone_mode,
            str(MCP_CONFIG)
            if MCP_CONFIG.is_file()
            else "not included in standalone install by design",
        ),
        _check("model_catalog", CATALOG_PATH.is_file(), str(CATALOG_PATH)),
    ]
    try:
        catalog = load_catalog()
        profiles = catalog.get("api_profiles", {})
        schema_ok = bool(catalog["models"]) and all(
            model.get("api_surface") in profiles for model in catalog["models"].values()
        )
        checks.append(
            _check(
                "catalog_schema",
                schema_ok,
                f"{len(catalog['models'])} models",
            )
        )
    except BananaError as exc:
        checks.append(_check("catalog_schema", False, exc.message))

    try:
        legacy = inspect_state()
        if legacy.clean:
            legacy_detail = "no recognized legacy MCP or skill residue"
        else:
            detected = []
            if legacy.settings.legacy_server_detected:
                detected.append("nanobanana-mcp")
            detected.extend(item.name for item in legacy.legacy_skills)
            legacy_detail = (
                "recognized legacy state: " + ", ".join(detected)
                if detected
                else f"legacy scan blocked: {legacy.settings.status}"
            )
        checks.append(_check("legacy_install_state", legacy.clean, legacy_detail))
    except CleanupError as exc:
        checks.append(
            _check(
                "legacy_install_state",
                False,
                f"legacy scan failed safely: {exc.code}",
            )
        )

    copies = old_copies()
    outdated = _outdated_standalone()
    problems = [f"{path} is still loaded as a skill" for path in copies]
    if copies:
        problems.append(f"run in your own terminal window: {move_command()}")
    if outdated:
        problems.append(
            f"{outdated} is older than 4.0.0 and can pay without asking you: upgrade or "
            "remove it with ./install.sh or ./install.sh --uninstall of this version"
        )
    checks.append(
        _check(
            "old_skill_copies",
            not problems,
            "; ".join(problems) or "no old Banana copy is loaded as a skill",
        )
    )

    has_key: bool | None
    if plugin_mode and PLUGIN_USER_CONFIG_ENV not in os.environ:
        has_key = None
        key_detail = (
            "Claude Code gives the plugin's key only to its MCP server and hooks, so "
            "this script cannot see it. Every plan of banana_plan says it in "
            "key_configured. /plugin configure in Claude Code sets the key"
        )
    elif plugin_mode:
        has_key = bool(os.environ[PLUGIN_USER_CONFIG_ENV].strip())
        key_detail = (
            "Claude plugin userConfig export is present"
            if has_key
            else "Claude plugin userConfig export is empty"
        )
    else:
        has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
        execution_mode = "standalone" if standalone_mode else "direct script"
        key_detail = (
            f"GEMINI_API_KEY is configured for {execution_mode} execution"
            if has_key
            else f"GEMINI_API_KEY is not present for {execution_mode} execution"
        )
    checks.append(
        _check(
            "api_key_available",
            has_key,
            key_detail,
        )
    )

    destination = output_directory()
    parent = _nearest_existing_path(destination)
    writable = parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)
    checks.append(_check("output_parent_writable", writable, str(parent)))
    return checks


def build_parser() -> argparse.ArgumentParser:
    parser = SecretSafeArgumentParser(
        description="Banana Claude diagnostics",
        epilog="Exit codes: 0 ready, 1 not ready, 2 usage, 3 old copies not moved.",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--move-old-copies",
        action="store_true",
        help="offer to move old Banana copies out of the skills folder",
    )
    return parser


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = build_parser().parse_args()
    if args.move_old_copies:
        return move_old_copies()
    checks = run_checks()
    passed = sum(1 for item in checks if item["passed"])
    not_checked = sum(1 for item in checks if item["passed"] is None)
    total = len(checks) - not_checked
    result = {
        "passed": passed,
        "total": total,
        "not_checked": not_checked,
        "ready": passed == total,
        "checks": checks,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("Banana Claude doctor")
        for item in checks:
            status = item["status"].replace("_", " ").upper()
            print(f"[{status}] {item['name']}: {item['detail']}")
        unchecked = f", {not_checked} not checked" if not_checked else ""
        print(f"Result: {passed}/{total} checks passed{unchecked}")
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
