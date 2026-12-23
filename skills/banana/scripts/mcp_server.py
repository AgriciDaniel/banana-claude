#!/usr/bin/env python3
"""Bundled stdio MCP server for Banana Claude.

The server has no third-party runtime dependencies. Free plan tools store a
costed plan. The paid tools refuse unless a person approved exactly that plan.

It answers MCP 2026-07-28, where each request stands alone, and beside it the
older versions that start with `initialize`.
"""

from __future__ import annotations

import json
import math
import os
import sys
from typing import Any, BinaryIO

# `python3 -I` leaves the script's own folder out of the path.
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from banana_core import (
    MAX_PROMPT_CHARS,
    BananaError,
    build_plan,
    checked_public_plan,
    enforce_json_nesting_limit,
    execute_image,
    load_catalog,
    validate_approval_text,
)
from paid_gate import approve_tool_call, tool_plan
from portfolio import (
    build_portfolio_plan,
    checked_public_portfolio_plan,
    execute_portfolio,
)
from typeset import compose_image, typeset_image

SERVER_NAME = "banana-claude"
SERVER_VERSION = "4.0.0"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
LATEST_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {DEFAULT_PROTOCOL_VERSION, LATEST_PROTOCOL_VERSION}
)
# Versions without a handshake: every request names its version in `_meta`.
STATELESS_PROTOCOL_VERSIONS = ("2026-07-28",)
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_CLIENT = "io.modelcontextprotocol/clientInfo"
META_SERVER = "io.modelcontextprotocol/serverInfo"
# The tool list changes only with a new release, so one hour is safe.
CACHE_HINTS = {"ttlMs": 3_600_000, "cacheScope": "public"}
MAX_CONTENT_LENGTH = 1_048_576
# Base64 characters. A larger picture is saved and named, but not sent inline.
MAX_INLINE_IMAGE_CHARS = 14_000_000
MAX_HEADER_LINE_LENGTH = 8_192
MAX_HEADER_LINES = 64
MAX_REQUEST_ID_LENGTH = 256
MAX_METHOD_NAME_LENGTH = 128
MAX_TOOL_NAME_LENGTH = 128
MAX_FINITE_FLOAT_INTEGER = int(sys.float_info.max)
MAX_PATH_LENGTH = 4_096
MAX_SETTING_LENGTH = 128


REFERENCE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "minLength": 1,
            "maxLength": MAX_PATH_LENGTH,
            "description": "PNG, JPEG, WebP, HEIC, or HEIF. A relative path starts at the project folder.",
        },
        "disclosure_alias": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
        },
        "role": {"type": "string", "enum": ["object", "character", "style"]},
        "purpose": {"type": "string", "minLength": 1, "maxLength": 120},
        "subject_id": {"type": "string", "minLength": 1, "maxLength": 120},
    },
    "required": ["path", "disclosure_alias", "role", "purpose"],
    "additionalProperties": False,
}

REFERENCE_AUTHORITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rights_or_license": {
            "type": "string",
            "enum": ["affirmed", "not_applicable", "unresolved"],
        },
        "identity_or_likeness": {
            "type": "string",
            "enum": ["affirmed", "not_applicable", "unresolved"],
        },
        "customer_or_private_asset": {
            "type": "string",
            "enum": ["affirmed", "not_applicable", "unresolved"],
        },
        "endorsement_or_representation": {
            "type": "string",
            "enum": ["affirmed", "not_applicable", "unresolved"],
        },
        "provider_transmission": {
            "type": "string",
            "enum": ["affirmed", "unresolved"],
        },
        "intended_use": {"type": "string", "minLength": 1, "maxLength": 4096},
    },
    "required": [
        "rights_or_license",
        "identity_or_likeness",
        "customer_or_private_asset",
        "endorsement_or_representation",
        "provider_transmission",
        "intended_use",
    ],
    "additionalProperties": False,
}

VISUAL_BRIEF_REFERENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "disclosure_alias": {
            "type": "string",
            "minLength": 1,
            "maxLength": 120,
        },
        "role": {"type": "string", "enum": ["object", "character", "style"]},
        "purpose": {"type": "string", "minLength": 1, "maxLength": 120},
        "subject_id": {
            "oneOf": [
                {"type": "string", "minLength": 1, "maxLength": 120},
                {"const": None},
            ]
        },
        "authority": REFERENCE_AUTHORITY_SCHEMA,
    },
    "required": [
        "disclosure_alias",
        "role",
        "purpose",
        "subject_id",
        "authority",
    ],
    "additionalProperties": False,
}

VISUAL_BRIEF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "The frozen brief that the user accepted. Needed for an edit, references, Search, a video, a continuation, and a portfolio. Its output and references must match the request.",
    "properties": {
        "schema_version": {"const": "banana.visual-brief.v1"},
        "goal": {"type": "string", "minLength": 1, "maxLength": 4096},
        "facts": {
            "type": "array",
            "maxItems": 64,
            "items": {"type": "string", "minLength": 1, "maxLength": 4096},
        },
        "locks": {
            "type": "array",
            "maxItems": 64,
            "items": {"type": "string", "minLength": 1, "maxLength": 4096},
        },
        "freedoms": {
            "type": "array",
            "maxItems": 64,
            "items": {"type": "string", "minLength": 1, "maxLength": 4096},
        },
        "direction": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["creative", "preserve", "not_applicable"],
                },
                "thesis": {
                    "oneOf": [
                        {"type": "string", "minLength": 1, "maxLength": 4096},
                        {"const": None},
                    ]
                },
                "signature": {
                    "oneOf": [
                        {"type": "string", "minLength": 1, "maxLength": 4096},
                        {"const": None},
                    ]
                },
                "avoid": {
                    "oneOf": [
                        {"type": "string", "minLength": 1, "maxLength": 4096},
                        {"const": None},
                    ]
                },
            },
            "required": ["mode", "thesis", "signature", "avoid"],
            "additionalProperties": False,
        },
        "composition": {
            "type": "array",
            "maxItems": 64,
            "items": {"type": "string", "minLength": 1, "maxLength": 4096},
        },
        "rendering": {
            "type": "array",
            "maxItems": 64,
            "items": {"type": "string", "minLength": 1, "maxLength": 4096},
        },
        "typography": {
            "type": "object",
            "properties": {
                "exact_copy": {
                    "type": "array",
                    "maxItems": 64,
                    "items": {"type": "string", "minLength": 1, "maxLength": 4096},
                },
                "instructions": {
                    "type": "array",
                    "maxItems": 64,
                    "items": {"type": "string", "minLength": 1, "maxLength": 4096},
                },
            },
            "required": ["exact_copy", "instructions"],
            "additionalProperties": False,
        },
        "references": {
            "type": "array",
            "maxItems": 14,
            "items": VISUAL_BRIEF_REFERENCE_SCHEMA,
        },
        "output": {
            "type": "object",
            "properties": {
                "aspect_ratio": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                },
                "image_size": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                    "description": "The size itself, such as 1K. Not auto.",
                },
                "mime_type": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                },
                "delivery_notes": {
                    "type": "array",
                    "maxItems": 64,
                    "items": {"type": "string", "minLength": 1, "maxLength": 4096},
                },
            },
            "required": [
                "aspect_ratio",
                "image_size",
                "mime_type",
                "delivery_notes",
            ],
            "additionalProperties": False,
        },
        "review_tests": {
            "type": "array",
            "minItems": 1,
            "maxItems": 64,
            "items": {"type": "string", "minLength": 1, "maxLength": 4096},
        },
    },
    "required": [
        "schema_version",
        "goal",
        "facts",
        "locks",
        "freedoms",
        "direction",
        "composition",
        "rendering",
        "typography",
        "references",
        "output",
        "review_tests",
    ],
    "additionalProperties": False,
}

TEXT_LAYER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "type": {"const": "text"},
        "name": {"type": "string"},
        "text": {"type": "string", "minLength": 1, "maxLength": 20000},
        "x": {"type": "number"},
        "y": {"type": "number"},
        "font_size": {"type": "number", "exclusiveMinimum": 0},
        "font_family": {
            "type": "string",
            "maxLength": 200,
            "default": "sans-serif",
        },
        "font_file": {"type": "string", "maxLength": MAX_PATH_LENGTH},
        "font_weight": {"type": "string", "default": "normal"},
        "fill": {"type": "string", "default": "#ffffff"},
        "anchor": {
            "type": "string",
            "enum": ["start", "middle", "end"],
            "default": "start",
        },
        "line_height": {"type": "number", "exclusiveMinimum": 0, "default": 1.2},
        "letter_spacing": {"type": "number", "default": 0},
        "opacity": {"type": "number", "minimum": 0, "maximum": 1, "default": 1},
        "rotation": {"type": "number", "default": 0},
    },
    "required": ["type", "text", "x", "y", "font_size"],
    "additionalProperties": False,
}

IMAGE_LAYER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "type": {"const": "image"},
        "name": {"type": "string"},
        "path": {"type": "string", "minLength": 1, "maxLength": MAX_PATH_LENGTH},
        "x": {"type": "number"},
        "y": {"type": "number"},
        "width": {"type": "number", "exclusiveMinimum": 0},
        "height": {"type": "number", "exclusiveMinimum": 0},
        "fit": {
            "type": "string",
            "enum": ["contain", "cover", "stretch"],
            "default": "contain",
        },
        "opacity": {"type": "number", "minimum": 0, "maximum": 1, "default": 1},
        "rotation": {"type": "number", "default": 0},
    },
    "required": ["type", "path", "x", "y", "width", "height"],
    "additionalProperties": False,
}


COMMON_PLAN_PROPERTIES: dict[str, Any] = {
    "prompt": {
        "type": "string",
        "minLength": 1,
        "maxLength": MAX_PROMPT_CHARS,
        "description": "The frozen visual prompt. The user accepts the brief separately and later approves spend and data transfer.",
    },
    "model": {
        "type": "string",
        "maxLength": MAX_SETTING_LENGTH,
        "description": "A model ID from banana_models.",
    },
    "aspect_ratio": {
        "type": "string",
        "maxLength": MAX_SETTING_LENGTH,
        "description": "Width to height, one of the model's ratios in banana_models. Left out, an edit takes the ratio closest to its source, and everything else is 1:1. Repeat it in a continuation.",
    },
    "image_size": {
        "type": "string",
        "maxLength": MAX_SETTING_LENGTH,
        "default": "auto",
        "description": "One of the model's sizes in banana_models. Sets the price. auto is 1K.",
    },
    "references": {
        "type": "array",
        "maxItems": 14,
        "items": REFERENCE_ITEM_SCHEMA,
        "default": [],
        "description": "Pictures that are sent to Google. The source of an edit is the first one that is not a style.",
    },
    "visual_brief": VISUAL_BRIEF_SCHEMA,
    "thinking_level": {
        "type": "string",
        "enum": ["minimal", "medium", "high"],
        "description": "Leave it out for the model's default. More thinking costs more.",
    },
    "web_search": {
        "type": "boolean",
        "default": False,
        "description": "Let the model search the web for current facts. Costs extra per query.",
    },
    "image_search": {
        "type": "boolean",
        "default": False,
        "description": "Let the model search for pictures as a reference. Costs extra per query.",
    },
    "store": {
        "type": "boolean",
        "default": False,
        "description": "Let Google keep the request, needed only to continue the picture later.",
    },
    "mime_type": {
        "type": "string",
        "enum": ["image/jpeg", "image/png"],
        "default": "image/jpeg",
        "description": "PNG only where the model supports it.",
    },
    "output_dir": {
        "type": "string",
        "maxLength": MAX_PATH_LENGTH,
        "description": "Folder for the pictures. A relative path starts at the project folder. Leave it out for the default folder.",
    },
    "label": {
        "type": "string",
        "default": "image",
        "description": "Part of the file name. Cut to 80 characters.",
    },
    "record_prompt": {
        "type": "boolean",
        "default": False,
        "description": "Store the raw prompt in the local metadata sidecar. This is off by default.",
    },
}


SINGLE_PLAN_PROPERTIES: dict[str, Any] = {
    **COMMON_PLAN_PROPERTIES,
    "background": {
        "type": "string",
        "enum": ["auto", "opaque", "transparent"],
        "default": "auto",
        "description": "Transparent needs mime_type image/png and a model that supports it.",
    },
    "video_url": {
        "type": "string",
        "maxLength": 2048,
        "description": "Public YouTube link to make a picture from. Not every model takes one.",
    },
    "previous_interaction_id": {
        "type": "string",
        "maxLength": 512,
        "description": "The id of a picture made with store true, to continue it. Plan it with operation continue.",
    },
}

PORTFOLIO_PLAN_PROPERTIES: dict[str, Any] = {
    "prompts": {
        "type": "array",
        "items": {"type": "string", "maxLength": MAX_PROMPT_CHARS},
        "minItems": 1,
        "maxItems": 3,
        "description": "One prompt per variant. Each prompt runs on each model.",
    },
    "models": {
        "type": "array",
        "items": {"type": "string", "maxLength": MAX_SETTING_LENGTH},
        "minItems": 1,
        "maxItems": 3,
        "description": "Model IDs from banana_models.",
    },
    **{
        name: COMMON_PLAN_PROPERTIES[name]
        for name in (
            "aspect_ratio",
            "image_size",
            "references",
            "visual_brief",
            "output_dir",
            "mime_type",
            "record_prompt",
        )
    },
    "workers": {
        "type": "integer",
        "minimum": 1,
        "maximum": 3,
        "default": 3,
        "description": "How many requests run at the same time.",
    },
}

ADDED_BY_THE_PROMPT = "Added by the permission prompt. Never fill this in."
APPROVAL_PROPERTIES: dict[str, Any] = {
    "approval_id": {
        "type": "string",
        "maxLength": 128,
        "description": "The approval_id of the plan that the person saw. It works once, for exactly that plan.",
    },
    "approval_ticket": {
        "type": "string",
        "maxLength": 256,
        "description": ADDED_BY_THE_PROMPT,
    },
    "you_are_approving": {
        "type": "string",
        "maxLength": 20_000,
        "description": ADDED_BY_THE_PROMPT,
    },
}


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _hints(
    *, read_only: bool = False, idempotent: bool = False, open_world: bool = False
) -> dict[str, bool]:
    """All four hints. No Banana tool deletes or overwrites a file."""
    return {
        "readOnlyHint": read_only,
        "destructiveHint": False,
        "idempotentHint": idempotent,
        "openWorldHint": open_world,
    }


def tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "banana_models",
            "description": "Return the checked-in Gemini image model catalog, capabilities, routes, pricing, and verification date. No network call.",
            "inputSchema": _schema({}, []),
            "annotations": _hints(read_only=True, idempotent=True),
        },
        {
            "name": "banana_plan",
            "description": "Check and cost one generation, edit, or continuation and store the plan for 15 minutes. This never calls Google. Show the returned plan and price to the user before you call the paid tool.",
            "inputSchema": _schema(
                {
                    **SINGLE_PLAN_PROPERTIES,
                    "operation": {
                        "type": "string",
                        "enum": ["generate", "edit", "continue"],
                        "default": "generate",
                        "description": "edit for banana_edit, the other two for banana_generate.",
                    },
                },
                ["prompt"],
            ),
            "annotations": _hints(),
        },
        {
            "name": "banana_generate",
            "description": "Make one paid Gemini image generation or continuation attempt. Needs the approval_id of a banana_plan with the same arguments. Claude Code asks the user, and without their yes the server refuses.",
            "inputSchema": _schema(
                {**SINGLE_PLAN_PROPERTIES, **APPROVAL_PROPERTIES},
                ["prompt", "approval_id"],
            ),
            "annotations": _hints(open_world=True),
            "_meta": {"anthropic/requiresUserInteraction": True},
        },
        {
            "name": "banana_edit",
            "description": "Make one paid edit attempt on reference images. Needs the approval_id of a banana_plan with operation edit and the same arguments. Claude Code asks the user, and without their yes the server refuses.",
            "inputSchema": _schema(
                {**SINGLE_PLAN_PROPERTIES, **APPROVAL_PROPERTIES},
                ["prompt", "approval_id", "references", "visual_brief"],
            ),
            "annotations": _hints(open_world=True),
            "_meta": {"anthropic/requiresUserInteraction": True},
        },
        {
            "name": "banana_portfolio_plan",
            "description": "Check and cost a comparison of up to three prompts and three Gemini image models and store one plan for 15 minutes. This never calls Google.",
            "inputSchema": _schema(
                PORTFOLIO_PLAN_PROPERTIES, ["prompts", "models", "visual_brief"]
            ),
            "annotations": _hints(),
        },
        {
            "name": "banana_portfolio_generate",
            "description": "Run one planned portfolio in parallel, up to nine paid Gemini requests. Needs the approval_id of a banana_portfolio_plan with the same arguments. Claude Code asks the user, and without their yes the server refuses.",
            "inputSchema": _schema(
                {**PORTFOLIO_PLAN_PROPERTIES, **APPROVAL_PROPERTIES},
                ["prompts", "models", "visual_brief", "approval_id"],
            ),
            "annotations": _hints(open_world=True),
            "_meta": {"anthropic/requiresUserInteraction": True},
        },
        {
            "name": "banana_typeset",
            "description": "Create a local, self-contained deterministic SVG with one exact text block or ordered text and trusted raster logo/art layers. No Google call and no silent overwrite. A trusted PNG or JPEG render is required before automated visual review.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "image": {"type": "string", "maxLength": MAX_PATH_LENGTH},
                    "text": {"type": "string", "minLength": 1, "maxLength": 20000},
                    "layers": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 64,
                        "items": {"oneOf": [TEXT_LAYER_SCHEMA, IMAGE_LAYER_SCHEMA]},
                    },
                    "output": {"type": "string", "maxLength": MAX_PATH_LENGTH},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "font_size": {"type": "number", "exclusiveMinimum": 0},
                    "font_family": {
                        "type": "string",
                        "maxLength": 200,
                        "default": "sans-serif",
                    },
                    "font_file": {"type": "string", "maxLength": MAX_PATH_LENGTH},
                    "font_weight": {"type": "string", "default": "normal"},
                    "fill": {"type": "string", "default": "#ffffff"},
                    "anchor": {
                        "type": "string",
                        "enum": ["start", "middle", "end"],
                        "default": "start",
                    },
                    "line_height": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 1.2,
                    },
                },
                "required": ["image"],
                "oneOf": [
                    {"required": ["layers"]},
                    {"required": ["text", "x", "y", "font_size"]},
                ],
                "additionalProperties": False,
            },
            # The second call with the same arguments finds the file and refuses.
            "annotations": _hints(idempotent=True),
        },
    ]


def _text_result(value: Any, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {"type": "text", "text": json.dumps(value, indent=2, ensure_ascii=False)}
        ],
        "isError": is_error,
    }


def _execution_result(result: dict[str, Any]) -> dict[str, Any]:
    public_result = dict(result)
    attributed_images: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if isinstance(public_result.get("results"), list):
        public_items: list[dict[str, Any]] = []
        for raw_item in public_result["results"]:
            item = dict(raw_item)
            image_contents = item.pop("image_contents", [])
            artifacts = item.get("artifacts", [])
            if len(image_contents) != len(artifacts):
                raise BananaError(
                    "mcp_image_attribution_mismatch",
                    "Returned images could not be matched to their saved artifacts.",
                )
            for output_index, (image, artifact) in enumerate(
                zip(image_contents, artifacts, strict=True), start=1
            ):
                attributed_images.append(
                    (
                        image,
                        {
                            "variant_id": item["variant_id"],
                            "model": item["plan"]["model"],
                            "provider_output_index": output_index,
                            "artifact_path": artifact["path"],
                            "artifact_sha256": artifact["sha256"],
                        },
                    )
                )
            public_items.append(item)
        public_result["results"] = public_items
    else:
        image_contents = public_result.pop("image_contents", [])
        artifacts = public_result.get("artifacts", [])
        if len(image_contents) != len(artifacts):
            raise BananaError(
                "mcp_image_attribution_mismatch",
                "Returned images could not be matched to their saved artifacts.",
            )
        for output_index, (image, artifact) in enumerate(
            zip(image_contents, artifacts, strict=True), start=1
        ):
            attributed_images.append(
                (
                    image,
                    {
                        "variant_id": "single",
                        "model": public_result["plan"]["model"],
                        "provider_output_index": output_index,
                        "artifact_path": artifact["path"],
                        "artifact_sha256": artifact["sha256"],
                    },
                )
            )
    content = [
        {
            "type": "text",
            "text": json.dumps(public_result, indent=2, ensure_ascii=False),
        }
    ]
    for image, attribution in attributed_images:
        content.append(
            {
                "type": "text",
                "text": json.dumps(
                    {"image_attribution": attribution},
                    separators=(",", ":"),
                    ensure_ascii=False,
                ),
            }
        )
        if len(image["data"]) > MAX_INLINE_IMAGE_CHARS:
            content.append(
                {
                    "type": "text",
                    "text": "This picture is saved, but too large to show here. "
                    f"Open the file to review it: {attribution['artifact_path']}",
                }
            )
            continue
        content.append(
            {"type": "image", "data": image["data"], "mimeType": image["mime_type"]}
        )
    return {"content": content, "isError": False}


def _schema_value_matches(value: Any, schema: dict[str, Any]) -> bool:
    if "const" in schema and value != schema["const"]:
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    required = schema.get("required")
    if required is not None:
        if (
            not isinstance(required, list)
            or not isinstance(value, dict)
            or any(field not in value for field in required)
        ):
            return False
    if "oneOf" in schema:
        alternatives = schema["oneOf"]
        if not isinstance(alternatives, list):
            return False
        if (
            sum(
                bool(isinstance(item, dict) and _schema_value_matches(value, item))
                for item in alternatives
            )
            != 1
        ):
            return False

    expected_type = schema.get("type")
    if expected_type == "object":
        if not isinstance(value, dict):
            return False
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            return False
        if schema.get("additionalProperties") is False and any(
            field not in properties for field in value
        ):
            return False
        return all(
            field not in properties
            or (
                isinstance(properties[field], dict)
                and _schema_value_matches(item, properties[field])
            )
            for field, item in value.items()
        )
    if expected_type == "array":
        if not isinstance(value, list):
            return False
        minimum = schema.get("minItems")
        maximum = schema.get("maxItems")
        if isinstance(minimum, int) and len(value) < minimum:
            return False
        if isinstance(maximum, int) and len(value) > maximum:
            return False
        item_schema = schema.get("items")
        return bool(
            item_schema is None
            or (
                isinstance(item_schema, dict)
                and all(_schema_value_matches(item, item_schema) for item in value)
            )
        )
    if expected_type == "string":
        return bool(
            isinstance(value, str)
            and (
                not isinstance(schema.get("minLength"), int)
                or len(value) >= schema["minLength"]
            )
            and (
                not isinstance(schema.get("maxLength"), int)
                or len(value) <= schema["maxLength"]
            )
        )
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return False
    elif expected_type == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        if isinstance(value, float) and not math.isfinite(value):
            return False
        if isinstance(value, int) and abs(value) > MAX_FINITE_FLOAT_INTEGER:
            return False
    elif expected_type is not None:
        return False

    if expected_type in {"integer", "number"}:
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        exclusive_minimum = schema.get("exclusiveMinimum")
        if isinstance(minimum, (int, float)) and value < minimum:
            return False
        if isinstance(maximum, (int, float)) and value > maximum:
            return False
        if isinstance(exclusive_minimum, (int, float)) and value <= exclusive_minimum:
            return False
    return True


def _expected(schema: dict[str, Any]) -> str:
    """Say in words what a schema takes."""
    if "oneOf" in schema:
        return " or ".join(_expected(item) for item in schema["oneOf"])
    if "const" in schema:
        return json.dumps(schema["const"])
    if "enum" in schema:
        return f"one of {', '.join(schema['enum'])}"
    if "required" in schema:
        return f"an object with {', '.join(schema['required'])}"
    text = {
        "array": "a list",
        "boolean": "true or false",
        "integer": "a whole number",
        "number": "a number",
        "object": "an object",
        "string": "a string",
    }[schema["type"]]
    limits = [
        f"{words} {schema[key]}{unit}"
        for key, words, unit in (
            ("minLength", "at least", " characters"),
            ("maxLength", "at most", " characters"),
            ("minItems", "at least", " items"),
            ("maxItems", "at most", " items"),
            ("minimum", "at least", ""),
            ("exclusiveMinimum", "more than", ""),
            ("maximum", "at most", ""),
        )
        if key in schema
    ]
    return f"{text}, {' and '.join(limits)}" if limits else text


def _schema_problem(value: Any, schema: dict[str, Any], path: str = "") -> str:
    """Name the first field that does not match. Never repeats what was sent."""
    if schema.get("type") == "object" and isinstance(value, dict):
        properties = schema["properties"]
        if any(field not in properties for field in value):
            known = [
                field
                for field, rules in properties.items()
                if rules.get("description") != ADDED_BY_THE_PROMPT
            ]
            return (
                f"{path or 'The call'} has a field that is not known. "
                f"Known fields: {', '.join(known)}"
            )
        prefix = f"{path}." if path else ""
        for field in schema.get("required", []):
            if field not in value:
                return f"{prefix}{field} is required"
        for field, item in value.items():
            if not _schema_value_matches(item, properties[field]):
                return _schema_problem(item, properties[field], prefix + field)
    if schema.get("type") == "array" and isinstance(value, list):
        for index, item in enumerate(value):
            if not _schema_value_matches(item, schema["items"]):
                return _schema_problem(item, schema["items"], f"{path}[{index}]")
    return f"{path or 'The call'} must be {_expected(schema)}"


def _validate_tool_arguments(name: str, arguments: dict[str, Any]) -> None:
    schema = next(
        (
            tool["inputSchema"]
            for tool in tool_definitions()
            if tool.get("name") == name
        ),
        None,
    )
    if not isinstance(schema, dict):
        raise BananaError("unknown_tool", "Unknown MCP tool name.")
    if not _schema_value_matches(arguments, schema):
        for field, rules in schema["properties"].items():
            value, limit = arguments.get(field), rules.get("maxLength")
            if isinstance(value, str) and limit is not None and len(value) > limit:
                raise BananaError(
                    "invalid_arguments",
                    f"{field} is longer than {limit} characters. Shorten it and try again.",
                )
        raise BananaError(
            "invalid_arguments",
            f"{_schema_problem(arguments, schema)}. Correct it and try again.",
        )


def _from_project(path: str) -> str:
    """A relative path starts at the project, wherever this server was started."""
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not project or not path.strip() or path.startswith("~"):
        return path
    return os.path.join(project, path)


def _with_project_paths(arguments: dict[str, Any]) -> dict[str, Any]:
    """The same arguments, a copy, for the plan and for the paid call."""
    changed = dict(arguments)
    for field in ("output_dir", "image", "output", "font_file"):
        if field in changed:
            changed[field] = _from_project(changed[field])
    for field, key in (
        ("references", "path"),
        ("layers", "path"),
        ("layers", "font_file"),
    ):
        if field in changed:
            changed[field] = [
                {**item, key: _from_project(item[key])} if key in item else item
                for item in changed[field]
            ]
    return changed


def _models_answer() -> dict[str, Any]:
    """The catalog without its evidence, which only a check of the facts needs."""

    def facts(entry: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in entry.items() if k != "evidence_claim_ids"}

    catalog = {
        key: value
        for key, value in load_catalog().items()
        if key not in {"claim_ledger", "catalog_field_provenance", "sources"}
    }
    for group in ("api_profiles", "models"):
        catalog[group] = {name: facts(item) for name, item in catalog[group].items()}
    catalog["provider_policies"] = facts(catalog["provider_policies"])
    catalog["sources"] = (
        "Google's documentation, read on verified_on. The page of each fact is in "
        "references/models.json of the banana skill."
    )
    return catalog


def _single_request(arguments: dict[str, Any], operation: str) -> dict[str, Any]:
    """The keywords of build_plan and execute_image, the same for plan and call."""
    return {
        "operation": operation,
        "prompt": arguments["prompt"],
        "model": arguments.get("model"),
        "aspect_ratio": arguments.get("aspect_ratio"),
        "image_size": arguments.get("image_size", "auto"),
        "reference_paths": arguments.get("references", []),
        "video_url": arguments.get("video_url"),
        "previous_interaction_id": arguments.get("previous_interaction_id"),
        "thinking_level": arguments.get("thinking_level"),
        "web_search": bool(arguments.get("web_search", False)),
        "image_search": bool(arguments.get("image_search", False)),
        "store": bool(arguments.get("store", False)),
        "mime_type": arguments.get("mime_type", "image/jpeg"),
        "background": arguments.get("background", "auto"),
        "destination": arguments.get("output_dir"),
        "label": arguments.get("label", "image"),
        "record_prompt": bool(arguments.get("record_prompt", False)),
        "visual_brief": arguments.get("visual_brief"),
    }


def _portfolio(arguments: dict[str, Any]) -> dict[str, Any]:
    return build_portfolio_plan(
        prompts=arguments["prompts"],
        models=arguments["models"],
        aspect_ratio=arguments.get("aspect_ratio", "1:1"),
        image_size=arguments.get("image_size", "auto"),
        reference_paths=arguments.get("references", []),
        destination=arguments.get("output_dir"),
        workers=int(arguments.get("workers", 3)),
        mime_type=arguments.get("mime_type", "image/jpeg"),
        record_prompt=bool(arguments.get("record_prompt", False)),
        visual_brief=arguments.get("visual_brief"),
    )


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    def approve(plan: dict[str, Any]) -> str:
        return approve_tool_call(
            arguments["approval_id"], arguments.get("approval_ticket"), plan
        )

    arguments = _with_project_paths(arguments)
    if name == "banana_models":
        return _text_result(_models_answer())
    if name == "banana_plan":
        operation = arguments.get("operation", "generate")
        plan = build_plan(**_single_request(arguments, operation))
        paid_tool = "banana_edit" if operation == "edit" else "banana_generate"
        return _text_result(tool_plan(plan, checked_public_plan(plan), paid_tool))
    if name in {"banana_generate", "banana_edit"}:
        operation = "edit" if name == "banana_edit" else "generate"
        if operation == "generate" and arguments.get("previous_interaction_id"):
            operation = "continue"
        return _execution_result(
            execute_image(approve=approve, **_single_request(arguments, operation))
        )
    if name == "banana_portfolio_plan":
        portfolio = _portfolio(arguments)
        return _text_result(
            tool_plan(
                portfolio,
                checked_public_portfolio_plan(portfolio),
                "banana_portfolio_generate",
            )
        )
    if name == "banana_portfolio_generate":
        return _execution_result(
            execute_portfolio(portfolio=_portfolio(arguments), approve=approve)
        )
    if name == "banana_typeset":
        if "layers" in arguments:
            result = compose_image(
                image_path=arguments["image"],
                layers=arguments["layers"],
                output_path=arguments.get("output"),
            )
        else:
            result = typeset_image(
                image_path=arguments["image"],
                text=arguments["text"],
                output_path=arguments.get("output"),
                x=float(arguments["x"]),
                y=float(arguments["y"]),
                font_size=float(arguments["font_size"]),
                font_family=arguments.get("font_family", "sans-serif"),
                font_path=arguments.get("font_file"),
                font_weight=arguments.get("font_weight", "normal"),
                fill=arguments.get("fill", "#ffffff"),
                anchor=arguments.get("anchor", "start"),
                line_height=float(arguments.get("line_height", 1.2)),
            )
        return _text_result(result)
    raise BananaError("unknown_tool", "Unknown MCP tool name.")


class Transport:
    def __init__(self, input_stream: BinaryIO, output_stream: BinaryIO) -> None:
        self.input = input_stream
        self.output = output_stream
        self.framing = "newline"

    def read(self) -> dict[str, Any] | None:
        while True:
            first = self.input.readline(MAX_CONTENT_LENGTH + 2)
            if first == b"":
                return None
            if first in {b"\n", b"\r\n"}:
                continue
            break
        if first.lower().startswith(b"content-length:"):
            if len(first) > MAX_HEADER_LINE_LENGTH:
                if not first.endswith(b"\n"):
                    self._discard_line_remainder()
                raise self._fatal_transport("Content-Length header is too long.")
            value = first.split(b":", 1)[1].strip()
            if not value.isdigit():
                raise self._fatal_transport("Invalid Content-Length header.")
            length = int(value)
            if not 0 < length <= MAX_CONTENT_LENGTH:
                raise self._fatal_transport(
                    "Content-Length is outside the allowed range."
                )
            self.framing = "content-length"
            for _header_index in range(MAX_HEADER_LINES):
                header = self.input.readline(MAX_HEADER_LINE_LENGTH + 1)
                if header == b"":
                    raise self._fatal_transport(
                        "Content-Length message is missing its header terminator."
                    )
                if len(header) > MAX_HEADER_LINE_LENGTH:
                    if not header.endswith(b"\n"):
                        self._discard_line_remainder()
                    raise self._fatal_transport("Content-Length header is too long.")
                if header in {b"\n", b"\r\n"}:
                    break
            else:
                raise self._fatal_transport(
                    "Content-Length message has too many headers."
                )
            raw = self.input.read(length)
            if len(raw) != length:
                raise self._fatal_transport("Content-Length message is truncated.")
        else:
            if first.endswith(b"\r\n"):
                raw = first[:-2]
            elif first.endswith(b"\n"):
                raw = first[:-1]
            else:
                raw = first
            if len(raw) > MAX_CONTENT_LENGTH:
                if not first.endswith(b"\n"):
                    self._discard_line_remainder()
                raise BananaError(
                    "invalid_transport", "Newline message is outside the allowed range."
                )
            raw = raw.strip()
        try:
            enforce_json_nesting_limit(raw)
            message = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise BananaError(
                "parse_error", "Received invalid JSON-RPC input."
            ) from exc
        if not isinstance(message, dict):
            raise BananaError("invalid_request", "JSON-RPC message must be an object.")
        return message

    def _discard_line_remainder(self) -> None:
        """Drain one rejected overlong line without retaining it in memory."""
        while True:
            chunk = self.input.readline(MAX_CONTENT_LENGTH + 2)
            if chunk == b"" or chunk.endswith(b"\n"):
                return

    @staticmethod
    def _fatal_transport(message: str) -> BananaError:
        return BananaError("invalid_transport", message, details={"fatal": True})

    def write(self, message: dict[str, Any]) -> None:
        raw = json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode(
            "utf-8"
        )
        if self.framing == "content-length":
            self.output.write(
                f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw
            )
        else:
            self.output.write(raw + b"\n")
        self.output.flush()


def _jsonrpc_error(
    request_id: Any, code: int, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _safe_protocol_string(value: Any, *, field: str, max_length: int) -> bool:
    if not isinstance(value, str):
        return False
    try:
        checked = validate_approval_text(value, field=field, max_length=max_length)
    except BananaError:
        return False
    return checked == value


def _valid_request_id(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, str):
        return _safe_protocol_string(
            value, field="JSON-RPC request ID", max_length=MAX_REQUEST_ID_LENGTH
        )
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _valid_method(value: Any) -> bool:
    return _safe_protocol_string(
        value, field="JSON-RPC method", max_length=MAX_METHOD_NAME_LENGTH
    )


class McpSession:
    """Serve requests that stand alone, and one older client that sends `initialize`."""

    def __init__(self) -> None:
        self.state = "new"

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        request_id = message.get("id")
        if (
            message.get("jsonrpc") != "2.0"
            or not _valid_method(message.get("method"))
            or ("id" in message and not _valid_request_id(request_id))
        ):
            return handle_message(message)

        method = message["method"]
        if method != "initialize" and _names_its_version(message):
            return _handle_stateless(message)
        if method == "ping":
            return handle_message(message)

        if self.state == "new":
            if method == "initialize" and "id" in message:
                response = handle_message(message)
                if response is not None and "result" in response:
                    self.state = "awaiting_initialized"
                return response
            if "id" not in message:
                return None
            return _jsonrpc_error(
                request_id,
                -32602,
                f"Invalid params: every request needs {META_VERSION} and "
                f"{META_CAPABILITIES} in _meta. Older clients send initialize first.",
            )

        if self.state == "awaiting_initialized":
            if method == "notifications/initialized" and "id" not in message:
                params = message.get("params", {})
                if isinstance(params, dict):
                    self.state = "ready"
                return None
            if "id" not in message:
                return None
            return _jsonrpc_error(
                request_id,
                -32600,
                "Server initialization is incomplete. Send notifications/initialized first.",
            )

        if method == "initialize":
            if "id" not in message:
                return None
            return _jsonrpc_error(request_id, -32600, "Server is already initialized.")
        if method == "notifications/initialized":
            return None
        return handle_message(message)


def _request_meta(message: dict[str, Any]) -> dict[str, Any]:
    params = message.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    return meta if isinstance(meta, dict) else {}


def _names_its_version(message: dict[str, Any]) -> bool:
    """True for a request in the style of 2026-07-28, also when it is incomplete."""
    meta = _request_meta(message)
    return any(key in meta for key in (META_VERSION, META_CAPABILITIES, META_CLIENT))


def _handle_stateless(message: dict[str, Any]) -> dict[str, Any] | None:
    """Answer one MCP 2026-07-28 request. Nothing is remembered between requests."""
    if "id" not in message:
        return None
    request_id = message["id"]
    if not isinstance(request_id, (str, int)):
        return _jsonrpc_error(
            None, -32600, "Invalid Request: the id must be a string or an integer."
        )
    meta = _request_meta(message)
    version = meta.get(META_VERSION)
    if not _safe_protocol_string(
        version, field="MCP protocol version", max_length=64
    ) or not isinstance(meta.get(META_CAPABILITIES), dict):
        return _jsonrpc_error(
            request_id,
            -32602,
            f"Invalid params: _meta needs {META_VERSION} as a string and "
            f"{META_CAPABILITIES} as an object.",
        )
    if version not in STATELESS_PROTOCOL_VERSIONS:
        return _jsonrpc_error(
            request_id,
            -32022,
            "Unsupported protocol version",
            {"supported": list(STATELESS_PROTOCOL_VERSIONS), "requested": version},
        )

    method, params = message["method"], message["params"]
    result: dict[str, Any]
    if method == "server/discover":
        result = {
            "supportedVersions": list(STATELESS_PROTOCOL_VERSIONS),
            "capabilities": {"tools": {"listChanged": False}},
            **CACHE_HINTS,
        }
    elif method == "tools/list":
        result = {"tools": tool_definitions(), **CACHE_HINTS}
    elif method == "tools/call":
        names = {tool["name"] for tool in tool_definitions()}
        if isinstance(params.get("name"), str) and params["name"] not in names:
            return _jsonrpc_error(request_id, -32602, "Unknown tool.")
        response = handle_message(message)
        if response is None or "result" not in response:
            return response
        result = response["result"]
    else:
        return _jsonrpc_error(request_id, -32601, "Method not found.")
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "resultType": "complete",
            **result,
            "_meta": {META_SERVER: {"name": SERVER_NAME, "version": SERVER_VERSION}},
        },
    }


def handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    request_id = message.get("id")
    if (
        message.get("jsonrpc") != "2.0"
        or not _valid_method(message.get("method"))
        or ("id" in message and not _valid_request_id(request_id))
    ):
        return _jsonrpc_error(
            request_id if _valid_request_id(request_id) else None,
            -32600,
            "Invalid Request.",
        )
    if "id" not in message:
        return None
    method = message["method"]
    params = message.get("params", {})
    if not isinstance(params, dict):
        return _jsonrpc_error(request_id, -32602, "Invalid params: expected an object.")
    if method == "initialize":
        requested = params.get("protocolVersion")
        if not isinstance(requested, str):
            return _jsonrpc_error(
                request_id,
                -32602,
                "Invalid initialize params: protocolVersion must be a string.",
            )
        negotiated = (
            requested
            if requested in SUPPORTED_PROTOCOL_VERSIONS
            else LATEST_PROTOCOL_VERSION
        )
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"tools": tool_definitions()},
        }
    if method == "tools/call":
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            return _jsonrpc_error(
                request_id, -32602, "Invalid tools/call arguments: expected an object."
            )
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not _safe_protocol_string(
            tool_name, field="MCP tool name", max_length=MAX_TOOL_NAME_LENGTH
        ):
            return _jsonrpc_error(
                request_id, -32602, "Invalid tools/call name: expected a safe string."
            )
        try:
            _validate_tool_arguments(tool_name, arguments)
            result = call_tool(tool_name, arguments)
        except BananaError as exc:
            result = _text_result(exc.as_dict(), is_error=True)
        except OSError as exc:
            result = _text_result(
                _file_access_error(tool_name, exc).as_dict(), is_error=True
            )
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
            result = _text_result(
                BananaError(
                    "invalid_arguments",
                    "Tool arguments could not be processed safely.",
                ).as_dict(),
                is_error=True,
            )
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    return _jsonrpc_error(request_id, -32601, "Method not found.")


def _file_access_error(tool_name: str, error: OSError) -> BananaError:
    """A file problem ends one call. Raised further it would end the server."""
    message = (
        "A file or folder could not be opened: "
        f"{error.strerror or type(error).__name__}. Check the path and its "
        "permissions, or choose another folder."
    )
    if tool_name in {"banana_generate", "banana_edit", "banana_portfolio_generate"}:
        message += (
            " Look at the spend page, https://aistudio.google.com/spend, before "
            "another try: a request may have been sent."
        )
    return BananaError("file_access_failed", message)


def main() -> int:
    if any(argument.split("=")[0] == "--plan" for argument in sys.argv[1:]):
        # `approval_gate.py run` starts this file again for a plan of the server.
        print(
            "This plan is run by the Banana tool, not by this command. Nothing was "
            "sent. Go back to Claude Code and let it call the paid tool again with "
            "the same approval_id.",
            file=sys.stderr,
        )
        return 2
    transport = Transport(sys.stdin.buffer, sys.stdout.buffer)
    session = McpSession()
    while True:
        try:
            message = transport.read()
            if message is None:
                return 0
            response = session.handle(message)
            if response is not None:
                transport.write(response)
        except BananaError as exc:
            code = -32700 if exc.code == "parse_error" else -32600
            transport.write(_jsonrpc_error(None, code, exc.message))
            if exc.code == "invalid_transport" and exc.details.get("fatal") is True:
                return 1
        except BrokenPipeError:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
