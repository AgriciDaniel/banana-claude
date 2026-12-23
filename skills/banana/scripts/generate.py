#!/usr/bin/env python3
"""Plan or run one Gemini image generation.

Without --plan this sends nothing: it prints a plan with the price and exits 3.
The paid call runs only after a person approved exactly that plan, through the
command that the plan names. Credentials are read only from the environment.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

# `python3 -I` leaves the script's own folder out of the path.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from banana_core import (
    BananaError,
    SecretSafeArgumentParser,
    build_plan,
    build_reference_specs,
    checked_public_plan,
    execute_image,
    load_visual_brief_file,
)
from paid_gate import (
    add_approval_arguments,
    approve_or_exit,
    print_plan_and_exit,
    treat_stop_as_ctrl_c,
    use_utf8_output,
)


def build_parser() -> argparse.ArgumentParser:
    parser = SecretSafeArgumentParser(
        description="Plan or run a Gemini image generation",
        epilog="Exit codes: 0 done, 1 error, 2 usage, 3 needs approval, "
        "4 plan unknown, expired, used or changed.",
    )
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--model", help="Model ID, the catalog default if left out")
    parser.add_argument("--aspect-ratio", default="1:1")
    parser.add_argument("--resolution", default="auto")
    parser.add_argument(
        "--reference",
        action="append",
        default=[],
        help="Reference image path, repeatable",
    )
    parser.add_argument(
        "--reference-name",
        action="append",
        default=[],
        help="Non-sensitive disclosure alias aligned by reference order",
    )
    parser.add_argument(
        "--reference-role",
        action="append",
        choices=["object", "character", "style"],
        default=[],
    )
    parser.add_argument(
        "--reference-purpose",
        action="append",
        default=[],
        help="Purpose aligned by reference order",
    )
    parser.add_argument(
        "--reference-subject-id",
        action="append",
        default=[],
        help="Subject label aligned by reference order",
    )
    parser.add_argument(
        "--video-url",
        help=(
            "HTTPS YouTube watch or short URL syntax, not for Lite or Pro; "
            "existence, public status, and Google accessibility are user-asserted, "
            "not preflighted; an inaccessible URL can consume the one paid attempt"
        ),
    )
    parser.add_argument("--previous-interaction-id")
    parser.add_argument("--thinking", choices=["minimal", "medium", "high"])
    parser.add_argument("--web-search", action="store_true")
    parser.add_argument("--image-search", action="store_true")
    parser.add_argument(
        "--store",
        action="store_true",
        help="Allow provider-side storage for continuation",
    )
    parser.add_argument(
        "--mime-type",
        choices=["image/jpeg", "image/png"],
        default="image/jpeg",
        help="PNG only where the model supports it",
    )
    parser.add_argument(
        "--background",
        choices=["auto", "opaque", "transparent"],
        default="auto",
        help="Transparent needs --mime-type image/png and a model that supports it",
    )
    parser.add_argument("--output-dir")
    parser.add_argument("--brief-file", help="UTF-8 JSON banana.visual-brief.v1 file")
    parser.add_argument("--label", default="generation")
    parser.add_argument(
        "--record-prompt",
        action="store_true",
        help="Store raw prompt in the local metadata sidecar",
    )
    add_approval_arguments(parser)
    return parser


def main() -> int:
    use_utf8_output()
    treat_stop_as_ctrl_c()
    args = build_parser().parse_args()
    operation = "continue" if args.previous_interaction_id else "generate"
    try:
        references = build_reference_specs(
            args.reference,
            names=args.reference_name,
            roles=args.reference_role,
            purposes=args.reference_purpose,
            subject_ids=args.reference_subject_id,
        )
        visual_brief = (
            load_visual_brief_file(args.brief_file) if args.brief_file else None
        )
        request: dict[str, Any] = {
            "operation": operation,
            "prompt": args.prompt,
            "model": args.model,
            "aspect_ratio": args.aspect_ratio,
            "image_size": args.resolution,
            "reference_paths": references,
            "video_url": args.video_url,
            "previous_interaction_id": args.previous_interaction_id,
            "thinking_level": args.thinking,
            "web_search": args.web_search,
            "image_search": args.image_search,
            "store": args.store,
            "mime_type": args.mime_type,
            "background": args.background,
            "destination": args.output_dir,
            "label": args.label,
            "record_prompt": args.record_prompt,
            "visual_brief": visual_brief,
        }
        if not args.plan:
            plan = build_plan(**request)
            print_plan_and_exit(plan, checked_public_plan(plan))
        result = execute_image(
            approve=lambda plan: approve_or_exit(args.plan, plan), **request
        )
        result.pop("image_contents", None)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except BananaError as exc:
        print(json.dumps(exc.as_dict()), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
