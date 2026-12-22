"""Turn a Banana plan into a request for the shared approval gate.

The scripts and the MCP server use the same request, so what the person approves
and what is sent cannot drift apart. The gate itself is approval_gate.py.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shlex
import signal
import sys
import textwrap
from collections.abc import Sequence
from typing import Any, NoReturn

import approval_gate
from banana_core import PROVIDER_API_HOST, BananaError

APP = "banana-claude"
ACTIONS = {
    "generate": "generate 1 picture",
    "edit": "edit 1 picture",
    "continue": "continue 1 stored picture",
}
REMOVED_FLAGS = (
    "--execute and --confirm were removed in 4.0.0. Nothing was sent. Run the command "
    "without them: it prints a plan with the price and the command that asks the "
    "person for approval."
)


def gate_request(plan: dict[str, Any]) -> dict[str, Any]:
    """Return the gate's request for one build_plan plan or one portfolio plan.

    The gate compares every value again right before the call, so a request that
    changed after the approval is refused.
    """
    items = plan.get("items")
    if items:
        action = f"generate {len(items)} picture{'s' if len(items) > 1 else ''}"
        prompts = {f"prompt {item['variant']}": item["prompt"] for item in items}
        first = items[0]["plan"]
    else:
        action = ACTIONS[plan["operation"]]
        prompts = {"prompt": plan["prompt"]}
        first = plan
    # Everything but the content itself, so a new plan field is covered on its own.
    params = {
        key: value
        for key, value in plan.items()
        if key
        not in {
            "items",
            "prompt",
            "previous_interaction_id",
            "references",
            "visual_brief",
        }
    }
    params["references"] = [reference["sha256"] for reference in first["references"]]
    if items:
        params["items"] = [item["plan"]["request_fingerprint"] for item in items]
    price = f"usual price ${plan['estimated_image_output_usd']:.4f}"
    if first["web_search"] or first["image_search"]:
        # The gate prints "at most" with the ceiling, and Search has no ceiling.
        price += " plus Google Search, which is not in the limit"
    return {
        "app": APP,
        "action": f"{action}, {price}",
        "target": PROVIDER_API_HOST,
        "items": plan["provider_attempt_count"],
        "max_cost_usd": plan["cost_ceiling_usd"],
        "details": _details(plan, first, prompts),
        "params": params,
        "inputs": {
            **prompts,
            "visual_brief": json.dumps(first["visual_brief"], sort_keys=True),
            "previous_interaction_id": first["previous_interaction_id"] or "",
        },
    }


def _details(
    plan: dict[str, Any], first: dict[str, Any], prompts: dict[str, str]
) -> list[str]:
    """What the person reads, the most important lines first, at most 20 lines."""
    items = plan.get("items") or [{"plan": plan}]
    models = dict.fromkeys(item["plan"]["model"] for item in items)
    thinking = (
        f", {first['thinking_level']} thinking" if first["thinking_level"] else ""
    )
    background = "" if first["background"] == "auto" else f", {first['background']}"
    saved_prompt = ", with the prompt text" if first["record_prompt"] else ""
    lines = [
        f"model: {', '.join(models)}",
        f"size: {first['image_size']}, ratio {first['aspect_ratio']}, "
        f"{first['output_mime_type']}{background}{thinking}",
        f"saves to{saved_prompt}: {first['output_directory']}",
        *(f"{name}: {text}" for name, text in prompts.items()),
    ]
    if first["video_url"]:
        lines.append(f"sends video link: {first['video_url']}")
    if first["previous_interaction_id"]:
        lines.append("continues an earlier request that Google stored")

    if first["store"]:
        days = first["provider_storage_retention_default_days"]
        last = [
            f"storage: Google keeps this request, {days} days by default. "
            "Banana cannot see the setting of your project"
        ]
    else:
        last = ["storage: Google is asked not to store this request"]
    searches = [
        name
        for name, active in (
            ("web", first["web_search"]),
            ("images", first["image_search"]),
        )
        if active
    ]
    if searches:
        last.append(
            f"Google Search is on ({', '.join(searches)}): Google keeps the prompt and "
            f"the results for {first['search_provider_retention_days']} days, always"
        )
    last.extend(
        textwrap.wrap(f"cost limit: {plan['cost_ceiling_note']}".rstrip("."), 195)
    )

    references = first["references"]
    room = max(1, approval_gate.PROMPT_LINES - len(lines) - len(last))
    single = len(references) if len(references) <= room else room - 1
    lines.extend(
        f"sends reference {index}: {reference['disclosure_alias']} "
        f"({reference['role']}, {reference['purpose']})"
        for index, reference in enumerate(references[:single], start=1)
    )
    if references[single:]:
        aliases = ", ".join(item["disclosure_alias"] for item in references[single:])
        lines.append(f"sends {len(references) - single} more references: {aliases}")
    return [*lines, *last]


def gate_command(verb: str, plan_id: str) -> str:
    """The gate's own command line, spelled exactly as the gate prints it."""
    path = os.path.abspath(approval_gate.__file__)
    quoted = shlex.quote(path)
    if os.name == "nt":
        path = path.replace("\\", "/")
        quoted = f'"{path}"' if shlex.quote(path) != path else path
    return f"python3 {quoted} {verb} {plan_id}"


def make_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Store the request and return plan_id, summary, expires_in_seconds, approve_command."""
    try:
        made: dict[str, Any] = approval_gate.make_plan(**gate_request(plan))
    except approval_gate.GateError as exc:
        raise BananaError(
            "approval_unavailable",
            f"No approval plan could be stored: {exc}. Nothing was sent.",
            details={"provider_called": False},
        ) from exc
    return made


# ---------------------------------------------------------------- for the scripts


class _RemovedFlag(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> NoReturn:
        parser.exit(2, f"{parser.prog}: error: {REMOVED_FLAGS}\n")


def add_approval_arguments(parser: argparse.ArgumentParser) -> None:
    approval_gate.add_plan_argument(parser)
    for flag, count in (("--execute", 0), ("--confirm", "?")):
        parser.add_argument(
            flag, action=_RemovedFlag, nargs=count, help=argparse.SUPPRESS
        )


def use_utf8_output() -> None:
    """Keep a paid result printable when the console or pipe uses another encoding."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def treat_stop_as_ctrl_c() -> None:
    """Let a stop signal, for example from a timeout, end with a message."""

    def stop(_signal: int, _frame: object) -> NoReturn:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)


def print_plan_and_exit(plan: dict[str, Any], public: dict[str, Any]) -> NoReturn:
    """Print one JSON document with both plans and exit 3. Nothing was sent."""
    made = make_plan(plan)
    document = {
        "network_called": False,
        "approval": {
            "status": "approval_required",
            "note": "Nothing was sent or spent. A person has to approve.",
            "plan_id": made["plan_id"],
            "summary": made["summary"],
            "expires_in_seconds": made["expires_in_seconds"],
            "next": {
                "in_claude_code_with_the_plugin": gate_command("run", made["plan_id"]),
                "otherwise_the_person_runs_in_their_own_terminal_window": made[
                    "approve_command"
                ],
            },
        },
        "plan": public,
    }
    print(json.dumps(document, indent=2, ensure_ascii=False))
    raise SystemExit(approval_gate.EXIT_NOT_APPROVED)


def approve_or_exit(plan_id: str, plan: dict[str, Any]) -> str:
    """Use up the approval for exactly this plan. Else print why and exit 2, 3 or 4."""
    try:
        approval_gate.authorize(plan_id, **gate_request(plan))
    except approval_gate.GateError as exc:
        error = f"{exc}. Nothing was sent."
        if exc.code == approval_gate.EXIT_NOT_APPROVED:
            error += (
                f" In Claude Code with the plugin, run: {gate_command('run', plan_id)} "
                "Otherwise the person runs this in their own terminal window: "
                f"{gate_command('approve', plan_id)}"
            )
        print(
            json.dumps(
                {"status": "refused", "network_called": False, "error": error}, indent=2
            )
        )
        raise SystemExit(exc.code) from exc
    return plan_id


# ---------------------------------------------------------------- for the MCP server


def tool_plan(
    plan: dict[str, Any], public: dict[str, Any], paid_tools: str
) -> dict[str, Any]:
    """Return the public plan for the MCP client, with the id of the stored plan."""
    made = make_plan(plan)
    return {
        "approval_summary": public["approval_summary"],
        "approval_id": made["plan_id"],
        "approval": {
            "summary": made["summary"],
            "expires_in_seconds": made["expires_in_seconds"],
            "next": (
                f"Show the person the plan and the price. Then call {paid_tools} with the "
                "same arguments and this approval_id: Claude Code asks the person. If the "
                "call is refused because nobody could be asked, the person runs this in "
                f"their own terminal window, and you call it again: {made['approve_command']}"
            ),
        },
        **public,
    }


def approve_tool_call(plan_id: str, ticket: str | None, plan: dict[str, Any]) -> str:
    """Use up the approval for exactly this plan. Else raise BananaError."""
    try:
        approval_gate.authorize(plan_id, **gate_request(plan), ticket=ticket)
    except approval_gate.GateError as exc:
        if exc.code == approval_gate.EXIT_NOT_APPROVED:
            code = "approval_required"
            next_step = (
                "Ask the person to run this in their own terminal window (a `!` command "
                "will not work), then call this tool again with the same arguments: "
                f"{gate_command('approve', plan_id)}"
            )
        else:
            code = "approval_refused"
            next_step = "Make a new plan with the plan tool and show it to the person."
        raise BananaError(
            code,
            f"{exc}. Nothing was sent. {next_step}",
            details={"provider_called": False},
        ) from exc
    return plan_id
