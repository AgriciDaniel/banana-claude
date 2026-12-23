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
from pathlib import Path
from typing import Any, NoReturn

import approval_gate
from banana_core import PROVIDER_API_HOST, BananaError, earlier_results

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


def _earlier(plan: dict[str, Any]) -> dict[str, Any]:
    return earlier_results(
        item["plan"] for item in plan.get("items") or [{"plan": plan}]
    )


def gate_request(
    plan: dict[str, Any],
    working_folder: str | None = None,
    earlier: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the gate's request for one build_plan plan or one portfolio plan.

    The gate compares every value again right before the call, so a request that
    changed after the approval is refused. A file outside the working folder is
    marked. The default is the current folder, which the gate restores for `run`.
    `earlier` are the saved pictures to show. The default is to look for them now.
    """
    earlier = earlier or _earlier(plan)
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
    params["earlier_results"] = earlier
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
        "details": _details(
            plan, first, prompts, working_folder or os.getcwd(), earlier
        ),
        "params": params,
        "inputs": {
            **prompts,
            "visual_brief": json.dumps(first["visual_brief"], sort_keys=True),
            "previous_interaction_id": first["previous_interaction_id"] or "",
        },
    }


def readable_size(size: int) -> str:
    if size >= 1_000_000:
        return f"{size / 1_000_000:.1f} MB"
    return f"{size / 1_000:.1f} KB" if size >= 1_000 else f"{size} bytes"


# The gate turns every double quote in a line into a single one.
_INNER_QUOTES = {"'": r"\'", "\\": r"\\"} | dict.fromkeys(
    map(chr, approval_gate.QUOTES), r"\'"
)


def _quoted(text: str) -> str:
    """In quotes, so that a file name cannot pose as another part of the line."""
    return f"'{text.translate(str.maketrans(_INNER_QUOTES))}'"


def _reference_lines(
    references: list[dict[str, Any]], room: int, working_folder: str
) -> list[str]:
    """Name every file that leaves the computer: place, name, size, folder.

    The alias comes from the model, so it stands last. When one line for each file
    does not fit, files of one folder share lines without their alias. When that does
    not fit either, the gate shows no prompt and sends the person to the terminal.
    """
    base = Path(working_folder).resolve()
    single = []
    folders: dict[tuple[str, str], list[str]] = {}
    for index, reference in enumerate(references, start=1):
        path = Path(reference["path"])
        outside = (
            "" if path.is_relative_to(base) else " from OUTSIDE the working folder"
        )
        file = f"{_quoted(path.name)} ({readable_size(reference['bytes'])})"
        folder = f"folder {_quoted(str(path.parent))}"
        single.append(
            f"sends reference {index}{outside}: {file}, {folder}, "
            f"as {_quoted(reference['disclosure_alias'])} "
            f"({reference['role']}, {_quoted(reference['purpose'])})"
        )
        folders.setdefault((outside, folder), []).append(file)
    if len(single) <= room:
        return single
    shared = []
    for (outside, folder), files in folders.items():
        fitting: list[str] = []
        for file in files:
            line = f"sends{outside}: {', '.join([*fitting, file])}, {folder}"
            if fitting and len(line) > 200:
                shared.append(f"sends{outside}: {', '.join(fitting)}, {folder}")
                fitting = []
            fitting.append(file)
        shared.append(f"sends{outside}: {', '.join(fitting)}, {folder}")
    return shared if len(shared) <= room else single


def _details(
    plan: dict[str, Any],
    first: dict[str, Any],
    prompts: dict[str, str],
    working_folder: str,
    earlier: dict[str, Any],
) -> list[str]:
    """What the person reads, the most important lines first, at most 20 lines."""
    items = plan.get("items") or [{"plan": plan}]
    models = dict.fromkeys(item["plan"]["model"] for item in items)
    thinking = (
        f", {first['thinking_level']} thinking" if first["thinking_level"] else ""
    )
    background = "" if first["background"] == "auto" else f", {first['background']}"
    shape = ""
    ratio_line = []
    source = first["edit_source"]
    if source and not source["size"]:
        shape = ", not compared with the source"
    elif source:
        size = "{} x {}".format(*source["size"])
        if not source["fits"]:
            shape = f", but the source is {size}"
        if source["sets_the_ratio"] and len(first["references"]) > 1:
            # The file name, because the alias comes from the model.
            file = Path(first["references"][source["reference"] - 1]["path"]).name
            ratio_line = [
                f"shape: ratio {first['aspect_ratio']} comes from reference "
                f"{source['reference']} of {len(first['references'])}: "
                f"{_quoted(file[:80])} ({size})"
            ]
    saved_prompt = ", with the prompt text" if first["record_prompt"] else ""
    already_paid = []
    if saved := earlier["saved"]:
        count = f"{len(saved)} picture{'s' if len(saved) > 1 else ''}"
        whose = (
            f", for {earlier['requests_already_paid']} of these {len(items)} requests"
            if len(items) > 1
            else " of this same request"
        )
        already_paid = [
            f"ALREADY PAID AND SAVED: {count}{whose}, the newest is {saved[0]}"
        ]
    elif similar := earlier["similar"]:
        already_paid = [
            "A SIMILAR PICTURE MAY ALREADY BE PAID, its file lacks some settings: "
            f"{similar[0]}"
        ]
    lines = [
        *already_paid,
        f"model: {', '.join(models)}",
        f"size: {first['image_size']}, ratio {first['aspect_ratio']}{shape}, "
        f"{first['output_mime_type']}{background}{thinking}",
        *ratio_line,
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

    room = approval_gate.PROMPT_LINES - len(lines) - len(last)
    lines.extend(_reference_lines(first["references"], room, working_folder))
    return [*lines, *last]


def _isolated() -> bool:
    return bool(sys.flags.isolated)


def gate_command(verb: str, plan_id: str) -> str:
    """The gate's own command line, spelled exactly as the gate prints it."""
    path = os.path.abspath(approval_gate.__file__)
    quoted = shlex.quote(path)
    if os.name == "nt":
        path = path.replace("\\", "/")
        quoted = f'"{path}"' if shlex.quote(path) != path else path
    # An approved run is isolated exactly when the script that made the plan was.
    flag = "-I " if verb == "run" and _isolated() else ""
    return f"python3 {flag}{quoted} {verb} {plan_id}"


def make_plan(
    plan: dict[str, Any], working_folder: str | None = None
) -> dict[str, Any]:
    """Store the request and return plan_id, summary, expires_in_seconds, approve_command."""
    try:
        made: dict[str, Any] = approval_gate.make_plan(
            **gate_request(plan, working_folder)
        )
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


def _names(pictures: list[str]) -> str:
    more = f" and {len(pictures) - 10} more" if len(pictures) > 10 else ""
    return f"{', '.join(pictures[:10])}{more}"


def _authorize(
    plan_id: str,
    plan: dict[str, Any],
    working_folder: str | None = None,
    ticket: str | None = None,
) -> None:
    """Use up the approval for exactly this plan. Else raise GateError and say why.

    The gate compares every value. Only the list of saved pictures is taken from the
    approved plan, as the person saw it: a file that went away, or that is only
    similar, is no reason to refuse. A picture of this same request that was saved
    since then is one, for example of a stopped call. It would be paid twice.
    """
    now = shown = _earlier(plan)
    try:
        approved = approval_gate.load_plan(plan_id)["core"]["params"]
        if approved.get("request_fingerprint") == plan["request_fingerprint"]:
            shown = approved.get("earlier_results") or now
        if set(now["saved"]) - set(shown["saved"]):
            raise approval_gate.GateError(
                "a picture of this same request was saved after the plan was made, so "
                "it is already paid"
            )
        approval_gate.authorize(
            plan_id, **gate_request(plan, working_folder, shown), ticket=ticket
        )
    except approval_gate.GateError as exc:
        error = f"{exc}. Nothing was sent."
        if now["saved"] and exc.code != approval_gate.EXIT_NOT_APPROVED:
            error += (
                f" Already paid and saved in {plan['output_directory']}: "
                f"{_names(now['saved'])}. Show the person first. Only if they want to "
                "pay for another one, make a new plan. It lists the picture under "
                "earlier_results."
            )
        raise approval_gate.GateError(error, exc.code) from exc


def approve_or_exit(plan_id: str, plan: dict[str, Any]) -> str:
    """Use up the approval for exactly this plan. Else print why and exit 2, 3 or 4."""
    try:
        _authorize(plan_id, plan)
    except approval_gate.GateError as exc:
        error = str(exc)
        if exc.code == approval_gate.EXIT_NOT_APPROVED:
            error += (
                f" In Claude Code with the plugin, run: {gate_command('run', plan_id)} "
                "Otherwise the person runs this in their own terminal window: "
                f"{gate_command('approve', plan_id)}"
            )
        else:
            error += " For a new plan, run the same command again without --plan."
        print(
            json.dumps(
                {"status": "refused", "network_called": False, "error": error}, indent=2
            )
        )
        raise SystemExit(exc.code) from exc
    return plan_id


# ---------------------------------------------------------------- for the MCP server


def _project_folder() -> str | None:
    """Claude Code names the project for its servers. Their own folder can differ."""
    return os.environ.get("CLAUDE_PROJECT_DIR") or None


def tool_plan(
    plan: dict[str, Any], public: dict[str, Any], paid_tools: str
) -> dict[str, Any]:
    """Return the public plan for the MCP client, with the id of the stored plan."""
    made = make_plan(plan, _project_folder())
    first = f"{public['key_note']} Do that first. " if "key_note" in public else ""
    earlier = public["earlier_results"]
    if earlier["saved"]:
        first += (
            f"Already paid and saved: {_names(earlier['saved'])}. Show the person and "
            "ask if they want to pay again. "
        )
    elif earlier["similar"]:
        first += (
            f"A similar picture may already be paid: {_names(earlier['similar'])}. Show "
            "the person and let them decide. "
        )
    return {
        "approval_summary": public["approval_summary"],
        "approval_id": made["plan_id"],
        "approval": {
            "summary": made["summary"],
            "expires_in_seconds": made["expires_in_seconds"],
            "next": (
                f"{first}Show the person the plan and the price. Then call "
                f"{paid_tools} with the "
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
        _authorize(plan_id, plan, _project_folder(), ticket)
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
            f"{exc} {next_step}",
            details={"provider_called": False},
        ) from exc
    return plan_id
