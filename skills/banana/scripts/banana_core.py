#!/usr/bin/env python3
"""Shared, zero-dependency core for Banana Claude.

The core sends each model through Google's Interactions API, keeps
credentials in request headers, validates requested capabilities against a
closed catalog, and writes outputs atomically.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import ctypes
import errno
import hashlib
import http.client
import json
import math
import os
import re
import stat
import struct
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import ROUND_UP, Decimal
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, NamedTuple, NoReturn, cast

if sys.version_info < (3, 11):
    # Every script loads this file first or right after the gate.
    raise SystemExit(
        "Banana needs Python 3.11 or newer, and `python3` is version "
        f"{sys.version_info[0]}.{sys.version_info[1]} here. Install a newer Python "
        "and make sure that `python3` starts it. Nothing was sent."
    )

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
CATALOG_PATH = SKILL_DIR / "references" / "models.json"
DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "banana-claude"
MAX_INLINE_BYTES = 20 * 1024 * 1024
MAX_PROMPT_CHARS = 65_536
# An 8K PNG in base64 can pass 128 MiB, and a refused answer is already paid.
MAX_PROVIDER_RESPONSE_BYTES = 512 * 1024 * 1024
MAX_PROVIDER_ERROR_BYTES = 1 * 1024 * 1024
MAX_JSON_NESTING_DEPTH = 64
PROVIDER_API_HOST = "generativelanguage.googleapis.com"
BIDI_CONTROL_CODEPOINTS = frozenset(
    {0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}
)
TRANSIENT_HTTP_CODES = {408, 429, 500, 502, 503, 504}
# Google advises 300 seconds or more; 4K and 8K at high thinking take minutes.
PROVIDER_TIMEOUT_SECONDS = 300
LARGE_IMAGE_TIMEOUT_SECONDS = 600
UNANSWERED_ATTEMPT_WARNING = (
    "This attempt may still have been billed. Check "
    "https://aistudio.google.com/spend first, where a charge can take up to 24 "
    "hours to show. A new attempt is a new possible charge and needs a new plan."
)
MISSING_KEY_MESSAGE = (
    "No Gemini API key is configured. In Claude Code the user runs "
    "`/plugin configure banana-claude@banana-claude-marketplace`. A script that is "
    "run by hand reads GEMINI_API_KEY."
)
# Windows opens descriptors in text mode unless this flag is set.
O_BINARY = int(getattr(os, "O_BINARY", 0))
SUPPORTED_THINKING_LEVELS = {"minimal", "medium", "high"}
# Usage field names follow Google's Interactions `Usage` reference exactly, so
# persisted keys map 1:1 to the docs.
INTERACTIONS_USAGE_COUNT_KEYS = frozenset(
    {
        "total_input_tokens",
        "total_output_tokens",
        "total_thought_tokens",
        "total_cached_tokens",
        "total_tool_use_tokens",
        "total_tokens",
    }
)
INTERACTIONS_USAGE_MODALITY_KEYS = frozenset(
    {
        "input_tokens_by_modality",
        "output_tokens_by_modality",
        "cached_tokens_by_modality",
        "tool_use_tokens_by_modality",
    }
)
INTERACTIONS_USAGE_MODALITIES = frozenset(
    {"text", "image", "audio", "video", "document"}
)
MAX_USAGE_MODALITY_ENTRIES = 8
MAX_PROVIDER_TOKEN_COUNT = 2**63 - 1
GENERATION_BLOCKED_CODES = frozenset(
    {
        "blocklist",
        "content_blocked",
        "image_other",
        "image_prohibited_content",
        "image_recitation",
        "image_safety",
        "prohibited_content",
        "recitation",
        "safety",
        "spii",
    }
)
# Google's published Interactions error codes. The value is Banana's own code,
# or None when the documented code is only named in a general error.
PROVIDER_ERROR_CODES: dict[str, str | None] = {
    **dict.fromkeys(GENERATION_BLOCKED_CODES, "generation_blocked"),
    "aborted": None,
    "already_exists": None,
    "api_error": "provider_unavailable",
    "authentication": "authentication_failed",
    "cancelled": None,
    "deadline_exceeded": "provider_unavailable",
    "failed_precondition": "billing_required",
    "invalid_request": None,
    "language": "unsupported_language",
    "malformed_function_call": None,
    "malformed_tool_call": None,
    "missing_thought_signature": None,
    "model_not_found": "model_not_found",
    "no_image": "no_image",
    "not_found": None,
    "out_of_range": None,
    "parameter_unknown": None,
    "payment_required": "billing_required",
    "permission_denied": "authentication_failed",
    "quota_exceeded": "quota_exceeded",
    "rate_limit_exceeded": "rate_limited",
    "service_unavailable": "provider_unavailable",
    "too_many_requests": "rate_limited",
    "too_many_tool_calls": None,
    "unexpected_tool_call": None,
    "unimplemented": None,
}
PROVIDER_ERROR_MESSAGES = {
    "authentication_failed": (
        "Google rejected the API key or its permissions. Check the key at "
        "https://aistudio.google.com/apikey. A new key can need up to one minute "
        "before it works. Google no longer accepts unrestricted standard keys, so an "
        "old key may need to be replaced."
    ),
    "billing_required": (
        "Google needs working billing for this project. Check billing and prepaid "
        "credit at https://aistudio.google.com/billing, then make a new plan."
    ),
    "generation_blocked": (
        "Google blocked this image under its content policy. Change the request "
        "before you make a new plan."
    ),
    "model_not_found": (
        "Google does not offer the requested model to this project. Choose another "
        "model from the Banana catalog, then make a new plan."
    ),
    "no_image": (
        "The model could not generate an image. Change the request, then make a "
        "new plan."
    ),
    "provider_unavailable": (
        "Google's service failed or is overloaded. Wait, then make a new plan."
    ),
    "quota_exceeded": (
        "The daily quota of this project is used up. Wait until it resets or ask "
        "Google for a higher quota. Another attempt today will fail too."
    ),
    "rate_limited": (
        "Google limits how fast this project may send requests and, for some "
        "accounts, how much it may spend in 10 minutes. Wait, then make a new plan."
    ),
    # https://aistudio.google.com/docs/api-errors and the limitations in
    # https://aistudio.google.com/docs/image-generation, both read on 2026-12-23.
    "unsupported_language": (
        "Google does not support a language in this request. It names these as the "
        "best for pictures: EN, ar-EG, de-DE, es-MX, fr-FR, hi-IN, id-ID, it-IT, "
        "ja-JP, ko-KR, pt-BR, ru-RU, ua-UA, vi-VN, zh-CN. Write the prompt in one of "
        "them, then make a new plan. Text in another language can be added exactly "
        "with banana_typeset."
    ),
}
INTERACTION_FAILURE_STATUSES = frozenset(
    {"CANCELLED", "EXPIRED", "FAILED", "INCOMPLETE", "REQUIRES_ACTION"}
)
REFERENCE_ROLE_KEYS = {
    "object": "objects",
    "character": "characters",
    "style": "styles",
}
REFERENCE_AUTHORITY_CATEGORY_FIELDS = (
    "rights_or_license",
    "identity_or_likeness",
    "customer_or_private_asset",
    "endorsement_or_representation",
)
REFERENCE_AUTHORITY_CATEGORY_VALUES = frozenset(
    {"affirmed", "not_applicable", "unresolved"}
)
MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
# What Google takes as an input picture, read on 2026-12-23:
# https://aistudio.google.com/api-reference/interactions-api/create-interaction
REFERENCE_MIME_BY_SUFFIX = {
    **MIME_BY_SUFFIX,
    ".heic": "image/heic",
    ".heif": "image/heif",
}
HEIF_BRANDS = frozenset(
    {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"}
)
EXTENSION_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}
VISUAL_BRIEF_SCHEMA_VERSION = "banana.visual-brief.v1"
MAX_VISUAL_BRIEF_BYTES = 1_048_576
MAX_VISUAL_BRIEF_LIST_ITEMS = 64
MAX_VISUAL_BRIEF_TEXT_CHARS = 65_536
MAX_PUBLICATION_RECEIPT_BYTES = 1_024
# The name that Banana gives a sidecar. The time in it sorts by age.
SAVED_SIDECAR = re.compile(
    r"banana_\d{8}T\d{6}_\d{6}Z_[A-Za-z0-9_-]+\.(?:png|jpg|webp)\.json"
)
MAX_SIDECARS_READ = 200
PUBLICATION_CAPABILITY_NAME = ".banana-publication-capability-v1"
_DESTINATION_IDENTITY_UNCHECKED = object()
VIDEO_URL_SYNTAX_ERROR = (
    "Only HTTPS YouTube watch or short URLs with a syntactically valid "
    "11-character video ID are accepted. This check does not verify that the "
    "video exists, is public, or is accessible to Google."
)
VIDEO_URL_PAID_ATTEMPT_WARNING = (
    "Banana validates only the allowed HTTPS YouTube URL syntax and 11-character "
    "ID shape. It does not preflight whether the video exists, is public, or is "
    "accessible to Google. Passing the URL asserts those conditions. An "
    "inaccessible URL can consume the one paid provider attempt."
)


def enforce_json_nesting_limit(
    raw: str | bytes,
    *,
    max_depth: int = MAX_JSON_NESTING_DEPTH,
) -> None:
    """Reject excessive JSON container depth independently of the parser."""
    if max_depth < 1:
        raise ValueError("JSON nesting limit must be positive.")
    if isinstance(raw, bytes):
        quote: str | int = 0x22
        backslash: str | int = 0x5C
        openings: tuple[str | int, ...] = (0x5B, 0x7B)
        closings: tuple[str | int, ...] = (0x5D, 0x7D)
    else:
        quote = '"'
        backslash = "\\"
        openings = ("[", "{")
        closings = ("]", "}")

    depth = 0
    in_string = False
    escaped = False
    for token in raw:
        if in_string:
            if escaped:
                escaped = False
            elif token == backslash:
                escaped = True
            elif token == quote:
                in_string = False
            continue
        if token == quote:
            in_string = True
        elif token in openings:
            depth += 1
            if depth > max_depth:
                raise ValueError(f"JSON exceeds the {max_depth}-level nesting limit.")
        elif token in closings and depth:
            depth -= 1


class SecretSafeArgumentParser(argparse.ArgumentParser):
    """Reject invalid command lines without repeating untrusted argv text."""

    def error(self, message: str) -> NoReturn:
        """Name the option that is missing or wrong, never the value that was given."""
        if message.startswith(
            ("the following arguments are required: ", "one of the arguments ")
        ):
            safe = message
        elif match := re.match(
            r"argument ([^\s:]+): (expected .*|not allowed with argument .*)?", message
        ):
            safe = f"argument {match[1]}: {match[2] or 'invalid value'}"
        else:
            safe = "unknown option or argument, see --help"
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: invalid command-line arguments: {safe}\n")


class BananaError(RuntimeError):
    """A user-facing error with a stable machine-readable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        http_status: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.http_status = http_status
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "error": True,
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.http_status is not None:
            data["http_status"] = self.http_status
        if self.details:
            data["details"] = self.details
        return data


class OutputPublicationCapability:
    """Caller-owned handle binding an approved path to one directory inode."""

    def __init__(self, directory: Path, descriptor: int) -> None:
        self.directory = directory
        self._descriptor: int | None = descriptor

    @property
    def descriptor(self) -> int:
        if self._descriptor is None:
            raise BananaError(
                "output_capability_closed",
                "The held output publication capability is already closed.",
            )
        return self._descriptor

    @property
    def closed(self) -> bool:
        return self._descriptor is None

    def close(self) -> None:
        descriptor = self._descriptor
        if descriptor is not None:
            self._descriptor = None
            os.close(descriptor)


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    """Load and minimally validate the checked-in model catalog."""
    try:
        with CATALOG_PATH.open("r", encoding="utf-8") as handle:
            catalog = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise BananaError(
            "catalog_unavailable", f"Cannot load model catalog: {exc}"
        ) from exc

    if (
        not isinstance(catalog, dict)
        or not isinstance(catalog.get("models"), dict)
        or not catalog.get("default_model")
    ):
        raise BananaError(
            "catalog_invalid", "Model catalog is missing required fields."
        )
    return cast(dict[str, Any], catalog)


def retired_model_ids() -> frozenset[str]:
    """Return catalog model IDs that Banana no longer routes."""
    retired = load_catalog().get("retired_model_ids", [])
    if not isinstance(retired, list):
        return frozenset()
    return frozenset(item for item in retired if isinstance(item, str))


def get_model(model: str | None = None) -> tuple[str, dict[str, Any]]:
    catalog = load_catalog()
    selected = model or catalog["default_model"]
    info = catalog["models"].get(selected)
    if not info:
        available = ", ".join(sorted(catalog["models"]))
        if selected in retired_model_ids():
            raise BananaError(
                "retired_model",
                f"Model '{selected}' was retired and Banana no longer routes it. "
                f"Use the current default, {catalog['default_model']}, or another "
                f"available model: {available}",
            )
        raise BananaError(
            "unsupported_model",
            f"Unsupported model. Available: {available}",
        )
    return selected, info


def canonical_image_size(value: str) -> str:
    """Map accepted image-size aliases to the catalog spelling."""
    aliases = {
        "0.5k": "512",
        "512px": "512",
        "1k": "1K",
        "2k": "2K",
        "4k": "4K",
        "8k": "8K",
    }
    return aliases.get(value.strip().lower(), value.strip())


def models_supporting_image_size(value: str) -> list[str]:
    """Return routed catalog model IDs, in catalog order, that accept one size."""
    normalized = canonical_image_size(value)
    return [
        model_id
        for model_id, info in load_catalog()["models"].items()
        if normalized in info.get("image_sizes", [])
    ]


def normalize_image_size(value: str | None, model_info: dict[str, Any]) -> str:
    if not value or value.lower() == "auto":
        return str(model_info["default_image_size"])
    normalized = canonical_image_size(value)
    if normalized not in model_info["image_sizes"]:
        supported = ", ".join(model_info["image_sizes"])
        message = f"Image size is not supported by this model. Use: {supported}"
        supporting_models = models_supporting_image_size(normalized)
        if supporting_models:
            message += (
                f". Catalog models that support {normalized}: "
                f"{', '.join(supporting_models)}"
            )
        raise BananaError("unsupported_image_size", message)
    return normalized


def validate_aspect_ratio(value: str, model_info: dict[str, Any]) -> str:
    ratio = value.strip()
    if ratio not in model_info["aspect_ratios"]:
        supported = ", ".join(model_info["aspect_ratios"])
        raise BananaError(
            "unsupported_aspect_ratio",
            f"Aspect ratio is not in Banana's allowlist for this model. Use: {supported}",
        )
    return ratio


def attempt_cost_ceiling(
    model_info: dict[str, Any], *, search: bool
) -> tuple[Decimal, str]:
    """Return the most one attempt can cost without Search, and what that counts.

    Every output token is priced at the image rate, the highest output rate.
    """
    try:
        limits = model_info["token_limits"]
        rates = model_info["token_rates_usd_per_million"]
        output_tokens, input_tokens = int(limits["output"]), int(limits["input"])
        output_rate = Decimal(str(rates["image_output"]))
        input_rate = Decimal(str(rates["input"]))
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise BananaError(
            "price_unavailable",
            "The model catalog has no token limits or rates for this model.",
        ) from exc
    ceiling = (output_tokens * output_rate + input_tokens * input_rate) / 1_000_000
    note = (
        f"The ceiling counts the model's full limits for one request: {output_tokens:,} "
        f"output tokens at ${output_rate:.2f} and {input_tokens:,} input tokens at "
        f"${input_rate:.2f} per million."
    )
    if search:
        policies = load_catalog()["provider_policies"]
        note += (
            " Google Search costs extra and is not in it: "
            f"${policies['search_grounding_usd_per_1000_queries']} per 1,000 search "
            f"queries after {policies['search_grounding_free_queries_per_month']:,} "
            "free ones per month, and one request can run several queries."
        )
    return ceiling.quantize(Decimal("0.0001"), rounding=ROUND_UP), note


def estimate_image_cost(model: str, image_size: str, *, batch: bool = False) -> float:
    _, info = get_model(model)
    normalized_size = normalize_image_size(image_size, info)
    price_tier = "batch" if batch else "standard"
    try:
        return float(info["pricing_usd"][price_tier][normalized_size])
    except (KeyError, TypeError, ValueError) as exc:
        raise BananaError(
            "price_unavailable",
            f"No {price_tier} output price for {model} at {normalized_size}.",
        ) from exc


def output_directory(override: str | Path | None = None) -> Path:
    if override:
        checked = validate_approval_text(
            str(override),
            field="Output directory",
            max_length=4_096,
        )
        return Path(checked).expanduser().resolve()
    configured = os.environ.get("BANANA_OUTPUT_DIR")
    if configured:
        checked = validate_approval_text(
            configured,
            field="BANANA_OUTPUT_DIR",
            max_length=4_096,
        )
        return Path(checked).expanduser().resolve()
    return DEFAULT_OUTPUT_DIR.resolve()


def validate_approval_text(
    value: Any,
    *,
    field: str,
    max_length: int,
    multiline: bool = False,
    error_code: str = "unsafe_approval_text",
) -> str:
    """Validate text whose visible rendering is part of a human approval."""
    if not isinstance(value, str):
        raise BananaError(error_code, f"{field} must be a string.")
    checked = value.strip()
    if not checked:
        raise BananaError(error_code, f"{field} cannot be empty.")
    if len(checked) > max_length:
        raise BananaError(
            error_code, f"{field} exceeds the {max_length}-character client limit."
        )
    allowed_controls = {"\n"} if multiline else set()
    for character in checked:
        codepoint = ord(character)
        category = unicodedata.category(character)
        if codepoint in BIDI_CONTROL_CODEPOINTS:
            raise BananaError(
                error_code,
                f"{field} contains a bidirectional display-control character.",
            )
        if category == "Cs":
            raise BananaError(
                error_code, f"{field} contains an unpaired Unicode surrogate."
            )
        if category == "Cc" and character not in allowed_controls:
            raise BananaError(error_code, f"{field} contains a control character.")
    return checked


def validate_output_mime_type(
    value: str, model_info: dict[str, Any] | None = None
) -> str:
    if value not in {"image/png", "image/jpeg"}:
        raise BananaError(
            "unsupported_output_type",
            "Output MIME type must be image/png or image/jpeg.",
        )
    if model_info is not None and value not in model_info.get("output_mime_types", []):
        supported = ", ".join(model_info.get("output_mime_types", [])) or "none"
        message = f"The selected model supports these output types: {supported}."
        others = [
            model_id
            for model_id, info in load_catalog()["models"].items()
            if value in info.get("output_mime_types", [])
        ]
        if others:
            message += f" Models that support {value}: {', '.join(others)}."
        raise BananaError("unsupported_output_type", message)
    return value


def validate_background(value: str, model_info: dict[str, Any], mime_type: str) -> str:
    allowed = model_info.get("background_options", ["auto"])
    if value not in allowed:
        raise BananaError(
            "unsupported_background",
            f"The selected model supports these background values: {', '.join(allowed)}. "
            "Only a model with native transparency accepts opaque or transparent.",
        )
    if value == "transparent" and mime_type != "image/png":
        raise BananaError(
            "transparent_background_needs_png",
            "A transparent background needs PNG output. Set the output type to image/png.",
        )
    return value


def resolve_provider_response_format(
    *,
    aspect_ratio: str,
    image_size: str,
    output_mime_type: str,
    background: str,
) -> dict[str, Any]:
    """Resolve the exact provider wire object before approval fingerprinting."""
    response_format = {
        "type": "image",
        "mime_type": output_mime_type,
        "aspect_ratio": aspect_ratio,
        "image_size": image_size,
    }
    if background != "auto":
        response_format["background"] = background
    return response_format


def normalize_label(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-")[:80] or "image"


def api_key_from_env() -> str:
    value = os.environ.get("GEMINI_API_KEY")
    if value and value.strip():
        return value.strip()
    raise BananaError(
        "missing_api_key", MISSING_KEY_MESSAGE, details={"provider_called": False}
    )


def key_status() -> dict[str, Any]:
    """Say whether a key is there, never which one, before a person approves."""
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return {"key_configured": True}
    return {"key_configured": False, "key_note": MISSING_KEY_MESSAGE}


def _read_regular_file_bounded(
    path: Path,
    *,
    max_bytes: int,
    unreadable_code: str,
    oversized_code: str,
    label: str,
) -> bytes:
    flags = os.O_RDONLY | O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    descriptor: int | None = None
    try:
        descriptor = os.open(path, flags)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise BananaError(
                unreadable_code, f"{label} must be a regular file: {path}"
            )
        handle = os.fdopen(descriptor, "rb")
        descriptor = None
        with handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        raise BananaError(
            unreadable_code, f"Cannot read {label.lower()}: {path}"
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(raw) > max_bytes:
        raise BananaError(
            oversized_code, f"{label} exceeds the {max_bytes}-byte safety limit: {path}"
        )
    return raw


def _matches_image_signature(data: bytes, mime_type: str) -> bool:
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/webp":
        return len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    if mime_type in {"image/heic", "image/heif"}:
        return data[4:8] == b"ftyp" and data[8:12] in HEIF_BRANDS
    return False


def _jpeg_orientation(raw: bytes) -> int:
    """The EXIF orientation of a JPEG, 1 when it names none."""
    index = 2
    while (
        index + 4 <= len(raw)
        and raw[index] == 0xFF
        and raw[index + 1] not in b"\xda\xd9"
    ):
        length = int.from_bytes(raw[index + 2 : index + 4], "big")
        segment = raw[index + 4 : index + 2 + length]
        if raw[index + 1] == 0xE1 and segment.startswith(b"Exif\0\0"):
            tiff = segment[6:]
            order: Literal["little", "big"] = "big" if tiff[:2] == b"MM" else "little"
            start = int.from_bytes(tiff[4:8], order)
            count = int.from_bytes(tiff[start : start + 2], order)
            for at in range(start + 2, min(start + 2 + count * 12, len(tiff)), 12):
                field = tiff[at : at + 12]
                if int.from_bytes(field[:2], order) == 0x0112:
                    return int.from_bytes(field[8:10], order)
            return 1
        if length < 2:
            break
        index += 2 + length
    return 1


def _shown_size(raw: bytes, mime_type: str) -> tuple[int, int] | None:
    """Width and height as a person sees the picture, or None if not readable."""
    width, height = image_dimensions(raw, mime_type)
    if not width or not height:
        return None
    if mime_type == "image/jpeg" and 5 <= _jpeg_orientation(raw) <= 8:
        return height, width
    return width, height


def _ratio_distance(size: tuple[int, int], ratio: str) -> float:
    """0.0 for the same shape. Twice as wide counts as much as half as wide."""
    width, height = (int(part) for part in ratio.split(":"))
    return abs(math.log(size[0] * height / (size[1] * width)))


def _edit_source(references: list[dict[str, Any]]) -> int:
    """The position of the picture that is edited: the first that is not a style."""
    return next((i for i, r in enumerate(references) if r["role"] != "style"), 0)


def _reference_input(value: str | Path | dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, (str, Path)):
        raise BananaError(
            "reference_metadata_required",
            "Each image reference requires a path, a safe disclosure alias, a role, and a purpose.",
        )
    if not isinstance(value, dict):
        raise BananaError(
            "invalid_reference",
            "Each reference must be a path or a structured reference object.",
        )
    if set(value) - {"path", "disclosure_alias", "role", "purpose", "subject_id"}:
        raise BananaError(
            "invalid_reference",
            "A structured reference contains unsupported fields.",
        )
    raw_path = value.get("path")
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise BananaError(
            "invalid_reference", "A structured reference requires a non-empty path."
        )
    role = value.get("role")
    if role not in REFERENCE_ROLE_KEYS:
        allowed = ", ".join(REFERENCE_ROLE_KEYS)
        raise BananaError(
            "invalid_reference_role", f"Reference role must be one of: {allowed}."
        )
    if value.get("disclosure_alias") is None or value.get("purpose") is None:
        raise BananaError(
            "reference_metadata_required",
            "Each image reference requires a non-sensitive disclosure alias and a non-empty Banana prompt annotation for purpose.",
        )

    normalized: dict[str, Any] = {
        "path": raw_path,
        "role": role,
        "disclosure_alias": None,
        "purpose": None,
        "subject_id": None,
    }
    for field in ("disclosure_alias", "purpose", "subject_id"):
        raw = value.get(field)
        if raw is None:
            continue
        normalized[field] = validate_approval_text(
            raw,
            field=f"Reference {field}",
            max_length=120,
            error_code="invalid_reference_metadata",
        )
    return normalized


def validate_references(
    values: Iterable[str | Path | dict[str, Any]],
    limits: dict[str, Any],
    mime_by_suffix: dict[str, str] = REFERENCE_MIME_BY_SUFFIX,
) -> list[dict[str, Any]]:
    raw_values = list(values)
    total_limit = int(limits.get("banana_policy_total", 0))
    if len(raw_values) > total_limit:
        raise BananaError(
            "too_many_references",
            f"Banana policy allows at most {total_limit} reference images for this route, "
            f"received {len(raw_values)}.",
        )
    references: list[dict[str, Any]] = []
    role_counts = {role: 0 for role in REFERENCE_ROLE_KEYS}
    role_limits = limits.get("banana_policy_by_role", {})
    total_bytes = 0
    for raw_value in raw_values:
        reference_input = _reference_input(raw_value)
        role = str(reference_input["role"])
        role_counts[role] += 1
        role_limit = int(role_limits.get(REFERENCE_ROLE_KEYS[role], 0))
        if role_counts[role] > role_limit:
            raise BananaError(
                f"too_many_{role}_references",
                f"Banana policy allows at most {role_limit} {role} reference images for this route, "
                f"received {role_counts[role]}.",
            )
        path = Path(reference_input["path"]).expanduser().resolve()
        if not path.is_file():
            raise BananaError(
                "reference_not_found", f"Reference image not found: {path}"
            )
        mime_type = mime_by_suffix.get(path.suffix.lower())
        if not mime_type:
            accepted = dict.fromkeys(
                name.removeprefix("image/").upper().replace("WEBP", "WebP")
                for name in mime_by_suffix.values()
            )
            raise BananaError(
                "unsupported_reference_type",
                f"Unsupported reference image type: {path.suffix or '(none)'}. "
                f"Use one of these, or convert the picture first: {', '.join(accepted)}.",
            )
        remaining_bytes = MAX_INLINE_BYTES - total_bytes
        try:
            raw = _read_regular_file_bounded(
                path,
                max_bytes=remaining_bytes,
                unreadable_code="reference_unreadable",
                oversized_code="references_too_large",
                label="Reference image",
            )
        except BananaError as exc:
            if exc.code != "references_too_large":
                raise
            raise BananaError(
                exc.code,
                f"The reference images may have {MAX_INLINE_BYTES // 1024**2} MB "
                f"together, and this one goes over it: {path}. Use fewer or smaller "
                "pictures.",
            ) from exc
        size = len(raw)
        if size < 1:
            raise BananaError("empty_reference", f"Reference image is empty: {path}")
        total_bytes += size
        if not _matches_image_signature(raw[:12], mime_type):
            raise BananaError(
                "invalid_reference_signature",
                f"Reference bytes do not match the declared {mime_type} type: {path}",
            )
        references.append(
            {
                "path": str(path),
                "mime_type": mime_type,
                "bytes": size,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "role": role,
                "disclosure_alias": reference_input["disclosure_alias"],
                "purpose": reference_input["purpose"],
                "subject_id": reference_input["subject_id"],
                "shown_size": _shown_size(raw, mime_type),
            }
        )
    return references


def validate_reference_paths(
    paths: Iterable[str | Path], limit: int
) -> list[dict[str, Any]]:
    """Validate local raster paths for non-provider utilities."""
    return validate_references(
        (
            {
                "path": path,
                "role": "object",
                "disclosure_alias": "local raster input",
                "purpose": "local raster composition",
            }
            for path in paths
        ),
        {
            "banana_policy_total": limit,
            "banana_policy_by_role": {
                "objects": limit,
                "characters": limit,
                "styles": limit,
            },
        },
        MIME_BY_SUFFIX,
    )


def build_reference_specs(
    paths: Iterable[str | Path],
    *,
    names: Iterable[str] = (),
    roles: Iterable[str] = (),
    purposes: Iterable[str] = (),
    subject_ids: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Pair repeatable CLI reference fields without exposing path parsing to callers."""
    path_list = list(paths)
    metadata_lists = {
        "name": list(names),
        "role": list(roles),
        "purpose": list(purposes),
        "subject_id": list(subject_ids),
    }
    for field, values in metadata_lists.items():
        if len(values) > len(path_list):
            raise BananaError(
                "reference_metadata_mismatch",
                f"Received more --reference-{field.replace('_', '-')} values than reference paths.",
            )
    for field in ("name", "role", "purpose"):
        if path_list and len(metadata_lists[field]) != len(path_list):
            raise BananaError(
                "reference_metadata_required",
                f"Every reference requires one aligned --reference-{field.replace('_', '-')} value.",
            )
    specs: list[dict[str, Any]] = []
    for index, path in enumerate(path_list):
        role = metadata_lists["role"][index]
        purpose = metadata_lists["purpose"][index]
        subject_id = (
            metadata_lists["subject_id"][index]
            if index < len(metadata_lists["subject_id"])
            else None
        )
        specs.append(
            {
                "path": path,
                "disclosure_alias": metadata_lists["name"][index],
                "role": role,
                "purpose": purpose,
                "subject_id": subject_id or None,
            }
        )
    return specs


def validate_video_url(video_url: str | None, model_info: dict[str, Any]) -> str | None:
    if not video_url:
        return None
    if not model_info["features"].get("video_input"):
        raise BananaError(
            "video_not_supported",
            "Banana does not route video-to-image input to the selected model.",
        )
    checked_video_url = validate_approval_text(
        video_url,
        field="Video URL",
        max_length=2_048,
    )
    try:
        parsed = urllib.parse.urlsplit(checked_video_url)
        port = parsed.port
    except ValueError as exc:
        raise BananaError(
            "unsupported_video_url",
            VIDEO_URL_SYNTAX_ERROR,
        ) from exc
    hostname = (parsed.hostname or "").lower().rstrip(".")
    video_id: str | None = None
    if (
        parsed.scheme == "https"
        and not parsed.username
        and not parsed.password
        and port in {None, 443}
        and hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}
        and parsed.path == "/watch"
    ):
        candidates = urllib.parse.parse_qs(parsed.query).get("v", [])
        if len(candidates) == 1:
            video_id = candidates[0]
    elif (
        parsed.scheme == "https"
        and not parsed.username
        and not parsed.password
        and port in {None, 443}
        and hostname in {"youtu.be", "www.youtu.be"}
    ):
        path_parts = [part for part in parsed.path.split("/") if part]
        if len(path_parts) == 1:
            video_id = path_parts[0]
    if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise BananaError(
            "unsupported_video_url",
            VIDEO_URL_SYNTAX_ERROR,
        )
    return checked_video_url


def load_visual_brief_file(path: str | Path) -> dict[str, Any]:
    """Read one bounded, regular JSON visual-brief file."""
    raw = _read_regular_file_bounded(
        Path(path).expanduser(),
        max_bytes=MAX_VISUAL_BRIEF_BYTES,
        unreadable_code="visual_brief_unreadable",
        oversized_code="visual_brief_too_large",
        label="Visual brief",
    )
    try:
        enforce_json_nesting_limit(raw)
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise BananaError(
            "invalid_visual_brief",
            "The visual brief file must contain one valid UTF-8 JSON object.",
        ) from exc
    if not isinstance(value, dict):
        raise BananaError(
            "invalid_visual_brief",
            "The visual brief must be one JSON object.",
        )
    return cast(dict[str, Any], value)


def _closed_object(
    value: Any,
    *,
    fields: frozenset[str],
    required: frozenset[str],
    label: str,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise BananaError("invalid_visual_brief", f"{label} must be an object.")
    unknown = set(value) - fields
    missing = required - set(value)
    if unknown or missing:
        raise BananaError(
            "invalid_visual_brief",
            f"{label} does not match the closed {VISUAL_BRIEF_SCHEMA_VERSION} contract."
            + (f" Missing: {', '.join(sorted(missing))}." if missing else "")
            + (
                f" It has a field that is not known. Known: {', '.join(sorted(fields))}."
                if unknown
                else ""
            ),
        )
    return cast(dict[str, Any], value)


def _brief_text(value: Any, *, label: str, max_length: int = 4_096) -> str:
    return validate_approval_text(
        value,
        field=label,
        max_length=max_length,
        multiline=True,
        error_code="invalid_visual_brief",
    )


def _brief_text_list(value: Any, *, label: str) -> list[str]:
    if not isinstance(value, list):
        raise BananaError("invalid_visual_brief", f"{label} must be an array.")
    if len(value) > MAX_VISUAL_BRIEF_LIST_ITEMS:
        raise BananaError(
            "invalid_visual_brief",
            f"{label} exceeds the {MAX_VISUAL_BRIEF_LIST_ITEMS}-item client limit.",
        )
    return [_brief_text(item, label=f"{label} item") for item in value]


def _reference_brief_view(references: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "disclosure_alias": reference["disclosure_alias"],
            "role": reference["role"],
            "purpose": reference["purpose"],
            "subject_id": reference["subject_id"],
        }
        for reference in references
    ]


def _minimal_visual_brief(
    *,
    prompt: str,
    references: list[dict[str, Any]],
    aspect_ratio: str,
    image_size: str,
    mime_type: str,
) -> dict[str, Any]:
    return {
        "schema_version": VISUAL_BRIEF_SCHEMA_VERSION,
        "goal": prompt,
        "facts": [],
        "locks": [],
        "freedoms": [],
        "direction": {
            "mode": "prompt_only",
            "thesis": None,
            "signature": None,
            "avoid": None,
        },
        "composition": [],
        "rendering": [],
        "typography": {"exact_copy": [], "instructions": []},
        "references": _reference_brief_view(references),
        "output": {
            "aspect_ratio": aspect_ratio,
            "image_size": image_size,
            "mime_type": mime_type,
            "delivery_notes": [],
        },
        "review_tests": [
            "The generated image visibly follows the approved prompt and its aesthetic choices are coherent with that prompt."
        ],
    }


def validate_visual_brief(
    value: dict[str, Any],
    *,
    references: list[dict[str, Any]],
    aspect_ratio: str,
    image_size: str,
    mime_type: str,
    allow_prompt_only: bool = False,
) -> dict[str, Any]:
    """Validate and normalize the closed visual-brief contract."""
    brief = _closed_object(
        value,
        fields=frozenset(
            {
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
            }
        ),
        required=frozenset(
            {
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
            }
        ),
        label="Visual brief",
    )
    if brief["schema_version"] != VISUAL_BRIEF_SCHEMA_VERSION:
        raise BananaError(
            "invalid_visual_brief",
            f"Visual brief schema_version must be {VISUAL_BRIEF_SCHEMA_VERSION}.",
        )
    direction = _closed_object(
        brief["direction"],
        fields=frozenset({"mode", "thesis", "signature", "avoid"}),
        required=frozenset({"mode", "thesis", "signature", "avoid"}),
        label="Visual brief direction",
    )
    direction_mode = direction["mode"]
    allowed_direction_modes = {"creative", "preserve", "not_applicable"}
    if allow_prompt_only:
        allowed_direction_modes.add("prompt_only")
    if direction_mode not in allowed_direction_modes:
        raise BananaError(
            "invalid_visual_brief",
            "Visual brief direction mode is not allowed for this brief source.",
        )
    direction_values: dict[str, str | None] = {}
    for field in ("thesis", "signature", "avoid"):
        raw_direction_value = direction[field]
        if direction_mode == "creative":
            direction_values[field] = _brief_text(
                raw_direction_value,
                label=f"Visual brief direction {field}",
            )
        elif raw_direction_value is not None:
            raise BananaError(
                "invalid_visual_brief",
                "Preserve, not_applicable, and prompt_only direction modes require null thesis, signature, and avoid fields.",
            )
        else:
            direction_values[field] = None
    typography = _closed_object(
        brief["typography"],
        fields=frozenset({"exact_copy", "instructions"}),
        required=frozenset({"exact_copy", "instructions"}),
        label="Visual brief typography",
    )
    output = _closed_object(
        brief["output"],
        fields=frozenset({"aspect_ratio", "image_size", "mime_type", "delivery_notes"}),
        required=frozenset(
            {"aspect_ratio", "image_size", "mime_type", "delivery_notes"}
        ),
        label="Visual brief output",
    )
    raw_references = brief["references"]
    if not isinstance(raw_references, list):
        raise BananaError(
            "invalid_visual_brief", "Visual brief references must be an array."
        )
    if len(raw_references) > 14:
        raise BananaError(
            "invalid_visual_brief",
            "Visual brief references exceed the 14-item contract limit.",
        )
    normalized_references: list[dict[str, Any]] = []
    for index, item in enumerate(raw_references, start=1):
        reference = _closed_object(
            item,
            fields=frozenset(
                {"disclosure_alias", "role", "purpose", "subject_id", "authority"}
            ),
            required=frozenset(
                {"disclosure_alias", "role", "purpose", "subject_id", "authority"}
            ),
            label=f"Visual brief reference {index}",
        )
        role = reference["role"]
        if role not in REFERENCE_ROLE_KEYS:
            raise BananaError(
                "invalid_visual_brief",
                "Visual brief reference role is unsupported.",
            )
        subject_id = reference["subject_id"]
        authority = _closed_object(
            reference["authority"],
            fields=frozenset(
                {
                    *REFERENCE_AUTHORITY_CATEGORY_FIELDS,
                    "provider_transmission",
                    "intended_use",
                }
            ),
            required=frozenset(
                {
                    *REFERENCE_AUTHORITY_CATEGORY_FIELDS,
                    "provider_transmission",
                    "intended_use",
                }
            ),
            label=f"Visual brief reference {index} authority",
        )
        normalized_authority: dict[str, str] = {}
        for field in REFERENCE_AUTHORITY_CATEGORY_FIELDS:
            status = authority[field]
            if status not in REFERENCE_AUTHORITY_CATEGORY_VALUES:
                raise BananaError(
                    "invalid_visual_brief",
                    f"Visual brief reference {index} authority {field} is invalid.",
                )
            normalized_authority[field] = str(status)
        provider_transmission = authority["provider_transmission"]
        if provider_transmission not in {"affirmed", "unresolved"}:
            raise BananaError(
                "invalid_visual_brief",
                f"Visual brief reference {index} provider_transmission is invalid.",
            )
        normalized_authority["provider_transmission"] = str(provider_transmission)
        normalized_authority["intended_use"] = _brief_text(
            authority["intended_use"],
            label=f"Visual brief reference {index} authority intended_use",
        )
        if (
            any(
                normalized_authority[field] == "unresolved"
                for field in REFERENCE_AUTHORITY_CATEGORY_FIELDS
            )
            or provider_transmission != "affirmed"
        ):
            raise BananaError(
                "reference_authority_unresolved",
                "Reference authority or provider-transmission permission is unresolved. Obtain an explicit user decision before approval.",
                details={"provider_called": False, "reference_index": index},
            )
        normalized_references.append(
            {
                "disclosure_alias": _brief_text(
                    reference["disclosure_alias"],
                    label=f"Visual brief reference {index} disclosure_alias",
                    max_length=120,
                ),
                "role": role,
                "purpose": _brief_text(
                    reference["purpose"],
                    label=f"Visual brief reference {index} purpose",
                    max_length=120,
                ),
                "subject_id": (
                    _brief_text(
                        subject_id,
                        label=f"Visual brief reference {index} subject_id",
                        max_length=120,
                    )
                    if subject_id is not None
                    else None
                ),
                "authority": normalized_authority,
            }
        )
    normalized: dict[str, Any] = {
        "schema_version": VISUAL_BRIEF_SCHEMA_VERSION,
        "goal": _brief_text(brief["goal"], label="Visual brief goal"),
        "facts": _brief_text_list(brief["facts"], label="Visual brief facts"),
        "locks": _brief_text_list(brief["locks"], label="Visual brief locks"),
        "freedoms": _brief_text_list(brief["freedoms"], label="Visual brief freedoms"),
        "direction": {
            "mode": direction_mode,
            "thesis": direction_values["thesis"],
            "signature": direction_values["signature"],
            "avoid": direction_values["avoid"],
        },
        "composition": _brief_text_list(
            brief["composition"], label="Visual brief composition"
        ),
        "rendering": _brief_text_list(
            brief["rendering"], label="Visual brief rendering"
        ),
        "typography": {
            "exact_copy": _brief_text_list(
                typography["exact_copy"], label="Visual brief exact_copy"
            ),
            "instructions": _brief_text_list(
                typography["instructions"], label="Visual brief typography instructions"
            ),
        },
        "references": normalized_references,
        "output": {
            "aspect_ratio": _brief_text(
                output["aspect_ratio"], label="Visual brief output aspect_ratio"
            ),
            "image_size": _brief_text(
                output["image_size"], label="Visual brief output image_size"
            ),
            "mime_type": _brief_text(
                output["mime_type"], label="Visual brief output mime_type"
            ),
            "delivery_notes": _brief_text_list(
                output["delivery_notes"], label="Visual brief delivery_notes"
            ),
        },
        "review_tests": _brief_text_list(
            brief["review_tests"], label="Visual brief review_tests"
        ),
    }
    comparable_references = [
        {
            "disclosure_alias": reference["disclosure_alias"],
            "role": reference["role"],
            "purpose": reference["purpose"],
            "subject_id": reference["subject_id"],
        }
        for reference in normalized_references
    ]
    differences = [
        f"output.{field} must be {planned}"
        for field, planned in (
            ("aspect_ratio", aspect_ratio),
            ("image_size", image_size),
            ("mime_type", mime_type),
        )
        if normalized["output"][field] != planned
    ]
    if comparable_references != _reference_brief_view(references):
        differences.append(
            "references must repeat the references of the request in the same order, "
            "with the same disclosure_alias, role, purpose, and subject_id"
        )
    if differences:
        raise BananaError(
            "visual_brief_mismatch",
            "The visual brief does not match the resolved settings of the request: "
            f"{'; '.join(differences)}. Correct the brief or the request."
            + (
                " The brief does not set the ratio: pass aspect_ratio when the user "
                "wants the shape in the brief."
                if normalized["output"]["aspect_ratio"] != aspect_ratio
                else ""
            ),
        )
    if not normalized["review_tests"]:
        raise BananaError(
            "invalid_visual_brief",
            "Visual brief review_tests must contain at least one visible test.",
        )
    text_total = sum(len(item) for item in _walk_visual_brief_text(normalized))
    if text_total > MAX_VISUAL_BRIEF_TEXT_CHARS:
        raise BananaError(
            "invalid_visual_brief",
            "Visual brief text exceeds the aggregate client limit.",
        )
    return normalized


def _walk_visual_brief_text(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_visual_brief_text(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_visual_brief_text(item)


def _visual_brief_digest(brief: dict[str, Any]) -> str:
    canonical = json.dumps(
        brief,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def build_plan(
    *,
    operation: str,
    prompt: str,
    model: str | None = None,
    aspect_ratio: str | None = None,
    image_size: str | None = None,
    reference_paths: Iterable[str | Path | dict[str, Any]] = (),
    video_url: str | None = None,
    previous_interaction_id: str | None = None,
    thinking_level: str | None = None,
    web_search: bool = False,
    image_search: bool = False,
    store: bool = False,
    image_count: int = 1,
    batch: bool = False,
    mime_type: str = "image/jpeg",
    background: str = "auto",
    destination: str | Path | None = None,
    label: str = "image",
    record_prompt: bool = False,
    visual_brief: dict[str, Any] | None = None,
    _brief_source: str | None = None,
) -> dict[str, Any]:
    """Validate a request and return a stable, non-secret execution plan."""
    clean_prompt = validate_approval_text(
        prompt,
        field="Prompt",
        max_length=MAX_PROMPT_CHARS,
        multiline=True,
    )
    if operation not in {"generate", "edit", "continue", "portfolio"}:
        raise BananaError("unsupported_operation", "Unsupported operation.")
    if image_count != 1:
        raise BananaError(
            "unsupported_image_count",
            "One provider request produces one planned image. Use a bounded portfolio or a Batch workflow for multiple requests.",
        )

    selected, info = get_model(model)
    size = normalize_image_size(image_size, info)
    ratio = "1:1" if aspect_ratio is None else validate_aspect_ratio(aspect_ratio, info)
    references = validate_references(reference_paths, info["reference_limits"])
    edit_source: dict[str, Any] | None = None
    aspect_ratio_note = None
    if operation == "edit" and references:
        position = _edit_source(references)
        source_size = references[position]["shown_size"]
        if aspect_ratio is None:
            if source_size is None:
                raise BananaError(
                    "aspect_ratio_required",
                    "The width and height of the source picture could not be read, as "
                    "with every HEIC file. Give the aspect_ratio of the edit, for "
                    "example 3:4 for an upright phone photo.",
                )
            ratio = min(
                info["aspect_ratios"], key=partial(_ratio_distance, source_size)
            )
        several = len(references) > 1
        edit_source = {
            "reference": position + 1,
            "size": list(source_size) if source_size else None,
            "sets_the_ratio": aspect_ratio is None,
            "fits": source_size and _ratio_distance(source_size, ratio) <= 0.03,
        }
        name = "The source"
        if several:
            alias = references[position]["disclosure_alias"]
            name += f", reference {position + 1} ({alias}),"
        if source_size is None:
            aspect_ratio_note = (
                f"{name} could not be compared with the ratio {ratio}, because its "
                "width and height cannot be read."
            )
        else:
            size_text = f"{name} is {source_size[0]} x {source_size[1]}"
            notes = []
            if several and aspect_ratio is None:
                notes.append(f"{size_text}, and the ratio {ratio} comes from it.")
            if not edit_source["fits"]:
                notes.append(
                    f"{size_text} and the result is {ratio}, so parts of the picture "
                    "are cut off, added, or squeezed."
                )
            aspect_ratio_note = " ".join(notes) or None
    checked_video_url = validate_video_url(video_url, info)
    video_url_status_disclosure = (
        {
            "existence": "user_asserted",
            "public_status": "user_asserted",
            "google_accessibility": "user_asserted",
            "preflighted": False,
        }
        if checked_video_url is not None
        else None
    )
    video_url_paid_attempt_warning = (
        VIDEO_URL_PAID_ATTEMPT_WARNING if checked_video_url is not None else None
    )
    checked_mime_type = validate_output_mime_type(mime_type, info)
    checked_background = validate_background(background, info, checked_mime_type)
    checked_destination = str(output_directory(destination))
    checked_label = normalize_label(label)
    api_surface = str(info.get("api_surface", ""))
    catalog = load_catalog()
    if api_surface not in catalog.get("api_profiles", {}):
        raise BananaError(
            "catalog_invalid", f"Model '{selected}' has an invalid API surface."
        )
    api_profile = catalog["api_profiles"][api_surface]
    api_endpoint = _validated_provider_api_url(
        str(api_profile.get("url", "")),
        code="catalog_invalid",
        message=f"Model '{selected}' has an invalid Google API endpoint.",
    )

    provider_response_format = resolve_provider_response_format(
        aspect_ratio=ratio,
        image_size=size,
        output_mime_type=checked_mime_type,
        background=checked_background,
    )

    thinking_behavior = (
        f"client_override_{thinking_level}"
        if thinking_level
        else str(
            info["features"].get("thinking_default", "provider_default_not_documented")
        )
    )
    thinking_documentation_conflict = bool(
        info["features"].get("thinking_default_documentation_conflict", False)
    )
    thinking_documentation_note = (
        str(info["features"].get("thinking_default_documentation_note"))
        if thinking_documentation_conflict
        else None
    )
    mime_documentation = api_profile.get("output_mime_documentation", {})
    output_mime_documentation_conflict = bool(
        isinstance(mime_documentation, dict) and mime_documentation.get("png_conflict")
    )
    output_mime_documentation_note = (
        str(mime_documentation.get("note"))
        if output_mime_documentation_conflict
        else None
    )

    if operation == "edit" and not references:
        raise BananaError(
            "missing_reference", "Editing requires at least one reference image."
        )
    checked_previous_interaction_id = (
        validate_approval_text(
            previous_interaction_id,
            field="Previous interaction ID",
            max_length=512,
        )
        if previous_interaction_id is not None
        else None
    )
    if operation == "continue" and not checked_previous_interaction_id:
        raise BananaError(
            "missing_interaction_id", "Continuation requires previous_interaction_id."
        )
    if checked_previous_interaction_id and operation != "continue":
        raise BananaError(
            "operation_mismatch",
            "previous_interaction_id is valid only for a continue operation.",
        )
    if checked_previous_interaction_id and not info["features"].get(
        "server_managed_continuation"
    ):
        raise BananaError(
            "continuation_not_supported",
            "The selected model is not routed for stored multi-turn continuation.",
        )
    if thinking_level:
        if thinking_level not in SUPPORTED_THINKING_LEVELS:
            raise BananaError(
                "invalid_thinking_level",
                "Unsupported thinking level.",
            )
        allowed_levels = info["features"].get("thinking_levels", [])
        if thinking_level not in allowed_levels:
            supported = ", ".join(allowed_levels) if allowed_levels else "none"
            raise BananaError(
                "thinking_not_supported",
                f"The selected model does not support the requested thinking level. Supported configurable levels: {supported}.",
            )
    if web_search and not info["features"].get("web_search"):
        raise BananaError(
            "web_search_not_supported",
            "The selected model does not support Google Search grounding.",
        )
    if image_search and not info["features"].get("image_search"):
        raise BananaError(
            "image_search_not_supported",
            "The selected model does not support Image Search grounding.",
        )
    if checked_previous_interaction_id and not store:
        raise BananaError(
            "continuation_requires_storage",
            "Stored continuation requires store=true on the interaction.",
        )
    if store and not info["features"].get("server_managed_continuation"):
        raise BananaError(
            "storage_not_supported",
            "Banana does not store requests for the selected model. Attach the accepted image as a reference in a new edit instead.",
        )

    grounding_requested = bool(web_search or image_search)
    policies = catalog.get("provider_policies", {})
    search_retention_days = (
        int(policies.get("search_grounding_retention_days", 30))
        if grounding_requested
        else None
    )
    provider_storage_retention_default_days = (
        int(policies.get("interactions_paid_default_retention_days", 55))
        if store
        else None
    )
    provider_storage_retention_options_days = (
        [
            int(value)
            for value in policies.get(
                "interactions_paid_retention_options_days", [7, 14, 28, 55]
            )
        ]
        if store
        else []
    )
    provider_storage_setting_inspectable = (
        bool(policies.get("interactions_retention_setting_client_inspectable", False))
        if store
        else None
    )
    provider_storage_warning = (
        "Banana cannot inspect the project's configured Interactions retention period; "
        "confirm it outside this client before storing."
        if store
        else None
    )

    price_each = estimate_image_cost(selected, size, batch=batch)
    estimated_image_output_usd = round(price_each * image_count, 4)
    cost_ceiling, cost_ceiling_note = attempt_cost_ceiling(
        info, search=grounding_requested
    )
    cost_ceiling_usd = format(cost_ceiling, "f")
    estimate_basis = "nominal_one_output"
    estimate_is_invoice_cap = False
    output_count_uncertain = True
    provider_attempt_count = 1
    structured_brief_reasons = [
        reason
        for required, reason in (
            (operation == "portfolio", "portfolio"),
            (operation == "edit", "edit"),
            (bool(references), "uploaded_references"),
            (bool(web_search or image_search), "search_grounding"),
            (checked_video_url is not None, "video_input"),
            (checked_previous_interaction_id is not None, "stored_continuation"),
        )
        if required
    ]
    structured_brief_required = bool(structured_brief_reasons)
    if visual_brief is None and structured_brief_required:
        raise BananaError(
            "structured_brief_required",
            "This request requires a supplied banana.visual-brief.v1 object before approval.",
            details={
                "provider_called": False,
                "structured_brief_required": True,
                "structured_brief_reasons": structured_brief_reasons,
            },
        )
    brief_source = _brief_source or (
        "supplied" if visual_brief is not None else "planner_minimal"
    )
    if brief_source not in {"supplied", "planner_minimal"}:
        raise BananaError("invalid_visual_brief", "Visual brief source is invalid.")
    resolved_brief = validate_visual_brief(
        (
            visual_brief
            if visual_brief is not None
            else _minimal_visual_brief(
                prompt=clean_prompt,
                references=references,
                aspect_ratio=ratio,
                image_size=size,
                mime_type=checked_mime_type,
            )
        ),
        references=references,
        aspect_ratio=ratio,
        image_size=size,
        mime_type=checked_mime_type,
        allow_prompt_only=brief_source == "planner_minimal",
    )
    for reference, brief_reference in zip(
        references, resolved_brief["references"], strict=True
    ):
        reference["authority"] = brief_reference["authority"]
    brief_sha256 = _visual_brief_digest(resolved_brief)
    canonical = {
        "operation": operation,
        "prompt_sha256": hashlib.sha256(clean_prompt.encode("utf-8")).hexdigest(),
        "model": selected,
        "api_surface": api_surface,
        "api_endpoint": api_endpoint,
        "catalog_verified_on": catalog.get("verified_on"),
        "aspect_ratio": ratio,
        "image_size": size,
        "references": [
            {
                "sha256": ref["sha256"],
                "bytes": ref["bytes"],
                "disclosure_alias": ref["disclosure_alias"],
                "authority": ref["authority"],
                "role": ref["role"],
                "purpose": ref["purpose"],
                "subject_id": ref["subject_id"],
            }
            for ref in references
        ],
        "video_url": checked_video_url,
        "video_url_syntax_validated": checked_video_url is not None,
        "video_url_status_disclosure": video_url_status_disclosure,
        "video_url_paid_attempt_warning": video_url_paid_attempt_warning,
        "previous_interaction_id": checked_previous_interaction_id,
        "thinking_level": thinking_level,
        "thinking_behavior": thinking_behavior,
        "thinking_documentation_conflict": thinking_documentation_conflict,
        "thinking_documentation_note": thinking_documentation_note,
        "web_search": bool(web_search),
        "image_search": bool(image_search),
        "search_provider_retention_days": search_retention_days,
        "provider_storage_retention_default_days": provider_storage_retention_default_days,
        "provider_storage_retention_options_days": provider_storage_retention_options_days,
        "provider_storage_setting_inspectable": provider_storage_setting_inspectable,
        "provider_storage_warning": provider_storage_warning,
        "store": bool(store),
        "image_count": image_count,
        "batch": bool(batch),
        "output_mime_type": checked_mime_type,
        "background": checked_background,
        "provider_response_format": provider_response_format,
        "output_mime_documentation_conflict": output_mime_documentation_conflict,
        "output_mime_documentation_note": output_mime_documentation_note,
        "output_directory": checked_destination,
        "label": checked_label,
        "record_prompt": bool(record_prompt),
        "image_output_rate_usd": price_each,
        "estimated_image_output_usd": estimated_image_output_usd,
        "cost_ceiling_usd": cost_ceiling_usd,
        "cost_ceiling_note": cost_ceiling_note,
        "estimate_basis": estimate_basis,
        "estimate_is_invoice_cap": estimate_is_invoice_cap,
        "output_count_uncertain": output_count_uncertain,
        "provider_attempt_count": provider_attempt_count,
        "brief_sha256": brief_sha256,
        "brief_source": brief_source,
        "structured_brief_required": structured_brief_required,
        "structured_brief_reasons": structured_brief_reasons,
    }
    canonical_bytes = json.dumps(
        canonical, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    request_fingerprint = hashlib.sha256(canonical_bytes).hexdigest()[:24]
    return {
        "request_fingerprint": request_fingerprint,
        "operation": operation,
        "model": selected,
        "model_name": info["display_name"],
        "model_status": info["status"],
        "api_surface": api_surface,
        "api_endpoint": api_endpoint,
        "catalog_verified_on": catalog.get("verified_on"),
        "aspect_ratio": ratio,
        "aspect_ratio_note": aspect_ratio_note,
        "edit_source": edit_source,
        "image_size": size,
        "image_count": image_count,
        "reference_count": len(references),
        "video_input": bool(checked_video_url),
        "video_url_syntax_validated": checked_video_url is not None,
        "video_url_status_disclosure": video_url_status_disclosure,
        "video_url_paid_attempt_warning": video_url_paid_attempt_warning,
        "previous_interaction_id": checked_previous_interaction_id,
        "thinking_level": thinking_level,
        "thinking_behavior": thinking_behavior,
        "thinking_documentation_conflict": thinking_documentation_conflict,
        "thinking_documentation_note": thinking_documentation_note,
        "web_search": bool(web_search),
        "image_search": bool(image_search),
        "search_provider_retention_days": search_retention_days,
        "search_provider_retention_mandatory": grounding_requested,
        "provider_storage_retention_default_days": provider_storage_retention_default_days,
        "provider_storage_retention_options_days": provider_storage_retention_options_days,
        "provider_storage_setting_inspectable": provider_storage_setting_inspectable,
        "provider_storage_warning": provider_storage_warning,
        "store": bool(store),
        "batch": bool(batch),
        "output_mime_type": checked_mime_type,
        "background": checked_background,
        "provider_response_format": provider_response_format,
        "output_mime_documentation_conflict": output_mime_documentation_conflict,
        "output_mime_documentation_note": output_mime_documentation_note,
        "output_directory": checked_destination,
        "label": checked_label,
        "record_prompt": bool(record_prompt),
        "image_output_rate_usd": price_each,
        "estimated_image_output_usd": estimated_image_output_usd,
        "cost_ceiling_usd": cost_ceiling_usd,
        "cost_ceiling_note": cost_ceiling_note,
        "estimate_basis": estimate_basis,
        "estimate_is_invoice_cap": estimate_is_invoice_cap,
        "output_count_uncertain": output_count_uncertain,
        "provider_attempt_count": provider_attempt_count,
        "brief_sha256": brief_sha256,
        "brief_source": brief_source,
        "visual_brief": resolved_brief,
        "structured_brief_required": structured_brief_required,
        "structured_brief_reasons": structured_brief_reasons,
        "estimate_excludes": [
            "input tokens",
            "text and thinking output",
            "Google Search queries",
        ],
        "prompt": clean_prompt,
        "prompt_sha256": canonical["prompt_sha256"],
        "references": references,
        "video_url": checked_video_url,
    }


def public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Return an approval-safe plan without local reference paths."""
    public = {
        key: value
        for key, value in plan.items()
        if key not in {"references", "visual_brief"}
    }
    public["reference_inputs"] = [
        {
            "disclosure_alias": reference["disclosure_alias"],
            "authority": reference["authority"],
            "mime_type": reference["mime_type"],
            "bytes": reference["bytes"],
            "sha256": reference["sha256"],
            "role": reference["role"],
            "purpose": reference["purpose"],
            "subject_id": reference["subject_id"],
        }
        for reference in plan["references"]
    ]
    public["approval_summary"] = _approval_summary(plan)
    return public


def _approval_summary(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "prompt": plan["prompt"],
        "brief_sha256": plan["brief_sha256"],
        "brief_source": plan["brief_source"],
        "visual_brief": plan["visual_brief"],
        "model": plan["model"],
        "model_status": plan["model_status"],
        "image_size": plan["image_size"],
        "aspect_ratio": plan["aspect_ratio"],
        "aspect_ratio_note": plan["aspect_ratio_note"],
        "output_mime_type": plan["output_mime_type"],
        "background": plan["background"],
        "thinking_level": plan["thinking_level"],
        "thinking_behavior": plan["thinking_behavior"],
        "provider_attempt_count": plan["provider_attempt_count"],
        "image_output_rate_usd": plan["image_output_rate_usd"],
        "estimated_image_output_usd": plan["estimated_image_output_usd"],
        "cost_ceiling_usd": plan["cost_ceiling_usd"],
        "cost_ceiling_note": plan["cost_ceiling_note"],
        "estimate_basis": plan["estimate_basis"],
        "estimate_is_invoice_cap": plan["estimate_is_invoice_cap"],
        "output_count_uncertain": plan["output_count_uncertain"],
        "store": plan["store"],
        "grounding": {
            "web_search": plan["web_search"],
            "image_search": plan["image_search"],
        },
        "search_provider_retention_days": plan["search_provider_retention_days"],
        "search_provider_retention_mandatory": plan[
            "search_provider_retention_mandatory"
        ],
        "provider_storage_retention_default_days": plan[
            "provider_storage_retention_default_days"
        ],
        "provider_storage_retention_options_days": plan[
            "provider_storage_retention_options_days"
        ],
        "provider_storage_setting_inspectable": plan[
            "provider_storage_setting_inspectable"
        ],
        "provider_storage_warning": plan["provider_storage_warning"],
        "video_url": plan["video_url"],
        "video_url_paid_attempt_warning": plan["video_url_paid_attempt_warning"],
        "output_directory": plan["output_directory"],
        "references": [
            {
                "disclosure_alias": reference["disclosure_alias"],
                "authority": reference["authority"],
                "role": reference["role"],
                "purpose": reference["purpose"],
                "subject_id": reference["subject_id"],
            }
            for reference in plan["references"]
        ],
        "structured_brief_required": plan["structured_brief_required"],
        "structured_brief_reasons": plan["structured_brief_reasons"],
    }


def _sent_settings(plan: dict[str, Any]) -> dict[str, Any]:
    """What tells two requests apart, as a sidecar holds it. Plans are compared with it.

    The references and the continued picture have their own fields. The operation is
    left out, because Google does not get it.
    """
    video_url = plan["video_url"]
    return {
        **{
            key: plan[key]
            for key in (
                "model",
                "aspect_ratio",
                "image_size",
                "background",
                "store",
                "prompt_sha256",
                "brief_sha256",
                "thinking_level",
                "web_search",
                "image_search",
            )
        },
        "video_url_sha256": (
            hashlib.sha256(video_url.encode("utf-8")).hexdigest() if video_url else None
        ),
    }


def saved_results(plan: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Names of saved pictures in the output folder, newest first: same, then maybe.

    A sidecar is written only after Google answered, so each picture is paid. "Same"
    means that the sidecar holds every setting of this request. An older sidecar
    lacks some settings. When all others agree, the picture is a maybe.
    """
    wanted = _sent_settings(plan)
    searched = plan["web_search"] or plan["image_search"]
    previous = _provider_identifier_digest(plan["previous_interaction_id"])
    pictures = [reference["sha256"] for reference in plan["references"]]
    folder = Path(plan["output_directory"])
    same: list[str] = []
    maybe: list[str] = []
    try:
        names = sorted(
            filter(SAVED_SIDECAR.fullmatch, os.listdir(folder)), reverse=True
        )
    except OSError:
        return same, maybe
    for name in names[:MAX_SIDECARS_READ]:
        try:
            metadata = json.loads(
                _read_regular_file_bounded(
                    folder / name,
                    max_bytes=MAX_VISUAL_BRIEF_BYTES,
                    unreadable_code="sidecar_unreadable",
                    oversized_code="sidecar_too_large",
                    label="Sidecar",
                )
            )
            agrees = (
                [reference["sha256"] for reference in metadata["references"]]
                == pictures
                and metadata["prompt_sha256"] == wanted["prompt_sha256"]
                and metadata.get("previous_interaction_id_sha256") == previous
                and metadata.get("grounding_used", searched) == searched
                and all(
                    metadata.get(key, value) == value for key, value in wanted.items()
                )
            )
        except (BananaError, ValueError, RecursionError, KeyError, TypeError):
            continue  # Not written by Banana, or damaged. It proves nothing.
        picture = name.removesuffix(".json")
        if agrees and (folder / picture).is_file():
            (same if wanted.keys() <= metadata.keys() else maybe).append(picture)
    return same, maybe


def earlier_results(plans: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """What this computer can tell about an earlier paid run of the same request."""
    found = [saved_results(plan) for plan in plans]
    saved = sorted({name for same, _ in found for name in same}, reverse=True)
    similar = sorted({name for _, maybe in found for name in maybe}, reverse=True)
    if saved:
        note = (
            "The pictures under saved were already paid for the same request. Show "
            "them to the user before they approve another payment."
        )
    elif similar:
        note = (
            "The pictures under similar may already be paid for the same request. An "
            "older version of Banana saved them without all settings, such as the "
            "thinking level, the kind of Search, or the video link. Show them to the "
            "user, who decides."
        )
    else:
        note = (
            "No saved picture of this request was found in the output folder. That is "
            "no proof that none was paid. After a call that was stopped or gave no "
            "answer, check `cost_tracker.py today` and https://aistudio.google.com/spend "
            "before a new approval."
        )
    return {
        "saved": saved,
        "similar": similar,
        "requests_already_paid": sum(1 for same, _ in found if same),
        "note": note,
    }


def checked_public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Check that the output can be published, then return the public plan."""
    preflight_output_publication(plan["output_directory"])
    public = public_plan(plan)
    public["earlier_results"] = earlier_results([plan])
    public["network_called"] = False
    return {**key_status(), **public}


def _encode_reference(reference: dict[str, Any]) -> dict[str, Any]:
    path = Path(reference["path"])
    raw = _read_regular_file_bounded(
        path,
        max_bytes=int(reference["bytes"]),
        unreadable_code="reference_unreadable",
        oversized_code="reference_changed",
        label="Reference image",
    )
    if (
        len(raw) != reference["bytes"]
        or hashlib.sha256(raw).hexdigest() != reference["sha256"]
        or not _matches_image_signature(raw[:12], reference["mime_type"])
    ):
        raise BananaError(
            "reference_changed",
            "A reference image changed after the plan was created. Create and approve a new plan.",
        )
    data = base64.b64encode(raw).decode("ascii")
    return {"type": "image", "mime_type": reference["mime_type"], "data": data}


def _reference_label(index: int, reference: dict[str, Any]) -> str:
    parts = [
        f"Banana reference annotation {index}",
        f"role: {reference['role']}",
    ]
    if reference.get("purpose"):
        parts.append(f"purpose: {reference['purpose']}")
    if reference.get("subject_id"):
        parts.append(f"subject_id: {reference['subject_id']}")
    return "; ".join(parts) + "."


def build_interaction_payload(prompt: str, plan: dict[str, Any]) -> dict[str, Any]:
    inputs: list[dict[str, Any]] = [{"type": "text", "text": prompt.strip()}]
    for index, reference in enumerate(plan["references"], start=1):
        inputs.append({"type": "text", "text": _reference_label(index, reference)})
        inputs.append(_encode_reference(reference))
    if plan.get("video_url"):
        inputs.insert(
            0,
            {
                "type": "video",
                "uri": plan["video_url"],
                "mime_type": "video/mp4",
            },
        )

    payload: dict[str, Any] = {
        "model": plan["model"],
        "input": inputs,
        "response_format": plan["provider_response_format"],
        "store": bool(plan["store"]),
    }
    if plan.get("previous_interaction_id"):
        payload["previous_interaction_id"] = plan["previous_interaction_id"]
    if plan.get("thinking_level"):
        payload["generation_config"] = {"thinking_level": plan["thinking_level"]}
    search_types: list[str] = []
    if plan.get("web_search"):
        search_types.append("web_search")
    if plan.get("image_search"):
        search_types.append("image_search")
    if search_types:
        payload["tools"] = [{"type": "google_search", "search_types": search_types}]
    return payload


def _safe_provider_enum(value: Any, allowed: frozenset[str]) -> str | None:
    """Return only a locally documented provider enum, never provider prose."""
    if not isinstance(value, str):
        return None
    normalized = value.strip().upper()
    if not normalized:
        return None
    return normalized if normalized in allowed else "UNKNOWN"


def _safe_provider_identifier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,512}", candidate):
        return None
    return candidate


def _provider_identifier_digest(value: Any) -> str | None:
    """Create a stable sidecar reference without persisting a provider identifier."""
    candidate = _safe_provider_identifier(value)
    if candidate is None:
        return None
    return hashlib.sha256(candidate.encode("utf-8")).hexdigest()


def _safe_token_count(value: Any) -> int | None:
    if type(value) is int and 0 <= value <= MAX_PROVIDER_TOKEN_COUNT:
        return value
    return None


def _safe_usage(
    value: Any,
    *,
    count_keys: frozenset[str],
    modality_keys: frozenset[str],
    allowed_modalities: frozenset[str],
    count_field: str,
) -> dict[str, int | list[dict[str, str | int]]]:
    """Keep only documented token counts and per-modality token lists.

    A modality outside the allowlist is recorded as "unknown" so its tokens
    are not silently lost; every other provider field is dropped.
    """
    if not isinstance(value, dict):
        return {}
    usage: dict[str, int | list[dict[str, str | int]]] = {}
    for key in sorted(count_keys):
        count = _safe_token_count(value.get(key))
        if count is not None:
            usage[key] = count
    canonical_modalities = {item.lower(): item for item in allowed_modalities}
    for key in sorted(modality_keys):
        entries = value.get(key)
        if not isinstance(entries, list):
            continue
        safe_entries: list[dict[str, str | int]] = []
        for entry in entries[:MAX_USAGE_MODALITY_ENTRIES]:
            if not isinstance(entry, dict):
                continue
            count = _safe_token_count(entry.get(count_field))
            if count is None:
                continue
            modality = entry.get("modality")
            safe_modality = (
                canonical_modalities.get(modality.strip().lower(), "unknown")
                if isinstance(modality, str)
                else "unknown"
            )
            safe_entries.append({"modality": safe_modality, count_field: count})
        if safe_entries:
            usage[key] = safe_entries
    return usage


def _readable_provider_image(block: dict[str, Any]) -> dict[str, str]:
    """Return a paid picture with the type its bytes have, whatever was declared."""
    data, declared = str(block["data"]), block.get("mime_type")
    try:
        head = base64.b64decode(data, validate=True)[:12]
    except (binascii.Error, ValueError):
        code, reason = "invalid_image_data", "Google returned corrupt image data."
    else:
        for mime_type in EXTENSION_BY_MIME:
            if _matches_image_signature(head, mime_type):
                return {"data": data, "mime_type": mime_type}
        reason = "Google returned data that is not a PNG, JPEG, or WebP picture."
        if not isinstance(declared, str) or not declared:
            code = "missing_output_mime"
        elif declared not in EXTENSION_BY_MIME:
            code = "unsupported_output_type"
        else:
            code = "invalid_image_signature"
    raise BananaError(
        code, f"{reason} It could not be saved, and the attempt was probably billed."
    )


def _provider_error_code(error: Any) -> str | None:
    """Return Google's error code when it is on the published list, else None.

    Interactions sends the code in `error.code`. Google's older error format
    has the same names in upper case in `error.status`.
    """
    if not isinstance(error, dict):
        return None
    for field in ("code", "status"):
        value = error.get(field)
        if isinstance(value, str) and value.lower() in PROVIDER_ERROR_CODES:
            return value.lower()
    return None


def _provider_error_code_from_body(body: bytes) -> str | None:
    try:
        enforce_json_nesting_limit(body)
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return _provider_error_code(
        parsed.get("error", parsed) if isinstance(parsed, dict) else None
    )


def _provider_failure(
    error_code: str | None,
    *,
    fallback: str,
    http_status: int | None = None,
) -> BananaError:
    """Build the user's error from a published code. Google's text is never shown."""
    code = (PROVIDER_ERROR_CODES[error_code] if error_code else None) or fallback
    message = PROVIDER_ERROR_MESSAGES.get(
        code,
        "Google returned an error. Check the request, then make a new plan."
        if http_status is None
        # https://aistudio.google.com/docs/billing, read on 2026-12-23
        else "Google refused the request. Likely causes are the API key, or a size or "
        "aspect ratio that this model does not take. Google does not bill HTTP "
        "errors. Check these, then make a new plan.",
    )
    if error_code:
        message += f" Google's error code: {error_code}."
    return BananaError(
        code,
        message,
        # Google does not bill HTTP errors. A failed interaction can be billed,
        # so it is never offered as a plain retry.
        retryable=http_status is not None
        and code in {"provider_unavailable", "rate_limited"},
        http_status=http_status,
        details={"provider_error_code": error_code} if error_code else None,
    )


def _read_bounded(stream: Any, *, limit: int, label: str) -> bytes:
    """Read at most one bounded provider payload into memory."""
    body = stream.read(limit + 1)
    if len(body) > limit:
        raise BananaError(
            "provider_response_too_large",
            f"The provider {label} exceeded Banana's {limit}-byte safety limit.",
        )
    return cast(bytes, body)


def _validated_provider_api_url(
    url: str,
    *,
    code: str,
    message: str,
) -> str:
    """Accept only the closed Gemini HTTPS origin with no URL indirection."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except (TypeError, ValueError) as exc:
        raise BananaError(code, message) from exc
    if (
        parsed.scheme != "https"
        or parsed.netloc != PROVIDER_API_HOST
        or parsed.hostname != PROVIDER_API_HOST
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is not None
        or not parsed.path.startswith("/")
        or parsed.query
        or parsed.fragment
    ):
        raise BananaError(code, message)
    return url


class _RejectProviderRedirects(urllib.request.HTTPRedirectHandler):
    """Never forward an authenticated provider request through a redirect."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


_PROVIDER_OPENER = urllib.request.build_opener(_RejectProviderRedirects())


def _open_provider_request(
    request: urllib.request.Request,
    *,
    timeout: int,
) -> Any:
    return _PROVIDER_OPENER.open(request, timeout=timeout)


def _call_json_api(
    url: str,
    payload: dict[str, Any],
    *,
    api_key: str | None = None,
    timeout: int = PROVIDER_TIMEOUT_SECONDS,
    max_attempts: int = 1,
    opener: Callable[..., Any] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Make a JSON API request, with retries only when explicitly requested."""
    if max_attempts < 1:
        raise BananaError("invalid_retry_budget", "max_attempts must be at least 1.")
    if timeout < 1:
        raise BananaError("invalid_timeout", "timeout must be at least 1 second.")
    checked_url = _validated_provider_api_url(
        url,
        code="api_surface_mismatch",
        message="The provider endpoint is not the approved Google API origin.",
    )
    key = api_key or api_key_from_env()
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request_opener = opener or _open_provider_request

    for attempt in range(1, max_attempts + 1):
        # checked_url has an exact HTTPS origin, no user info, port, query, or
        # fragment. The default opener also rejects every redirect.
        request = urllib.request.Request(
            checked_url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": key,
                "User-Agent": "banana-claude/4.0.0",
            },
            method="POST",
        )
        try:
            with request_opener(request, timeout=timeout) as response:
                raw = _read_bounded(
                    response,
                    limit=MAX_PROVIDER_RESPONSE_BYTES,
                    label="response",
                )
            enforce_json_nesting_limit(raw)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("not a JSON object")
            return parsed
        except urllib.error.HTTPError as exc:
            try:
                body = (
                    _read_bounded(
                        exc,
                        limit=MAX_PROVIDER_ERROR_BYTES,
                        label="error response",
                    )
                    if exc.fp
                    else b""
                )
            except (OSError, http.client.HTTPException):
                body = b""  # The connection broke. The status alone has to do.
            finally:
                exc.close()
            if exc.code == 429:
                fallback = "rate_limited"
            elif exc.code in TRANSIENT_HTTP_CODES:
                fallback = "provider_unavailable"
            elif exc.code in {401, 403}:
                fallback = "authentication_failed"
            elif exc.code == 402:
                fallback = "billing_required"
            else:
                fallback = "provider_http_error"
            failure = _provider_failure(
                _provider_error_code_from_body(body),
                fallback=fallback,
                http_status=exc.code,
            )
            if failure.retryable and attempt < max_attempts:
                sleeper(float(2 ** (attempt - 1)))
                continue
            raise failure from exc
        except TimeoutError as exc:
            if attempt < max_attempts:
                sleeper(float(2 ** (attempt - 1)))
                continue
            raise BananaError(
                "timeout",
                f"Google did not answer within {timeout} seconds. "
                + UNANSWERED_ATTEMPT_WARNING,
                details={"billable_attempt": None},
            ) from exc
        except (OSError, http.client.HTTPException) as exc:
            if attempt < max_attempts:
                sleeper(float(2 ** (attempt - 1)))
                continue
            raise BananaError(
                "network_error",
                "The connection to Google failed before a complete answer arrived. "
                + UNANSWERED_ATTEMPT_WARNING,
                details={"billable_attempt": None},
            ) from exc
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise BananaError(
                "malformed_response",
                "Google's answer was not a valid UTF-8 JSON object. "
                + UNANSWERED_ATTEMPT_WARNING,
                details={"billable_attempt": None},
            ) from exc
        except KeyboardInterrupt as exc:
            raise BananaError(
                "interrupted",
                "The call was stopped before Google answered. "
                + UNANSWERED_ATTEMPT_WARNING,
                details={"billable_attempt": None},
            ) from exc

    raise BananaError(
        "retry_exhausted", "Gemini request exhausted its retry budget.", retryable=True
    )


def call_interactions(
    payload: dict[str, Any],
    *,
    endpoint: str | None = None,
    api_key: str | None = None,
    timeout: int = PROVIDER_TIMEOUT_SECONDS,
    max_attempts: int = 1,
    opener: Callable[..., Any] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Call the Interactions API once unless a caller explicitly opts into retries."""
    url = endpoint or str(load_catalog()["api_profiles"]["interactions"]["url"])
    url = _validated_provider_api_url(
        url,
        code="api_surface_mismatch",
        message="Interactions endpoint is not an approved Google API URL.",
    )
    return _call_json_api(
        url,
        payload,
        api_key=api_key,
        timeout=timeout,
        max_attempts=max_attempts,
        opener=opener,
        sleeper=sleeper,
    )


def _model_text_details(texts: list[str]) -> dict[str, Any] | None:
    """Say what the model wrote instead of a picture, short and marked as foreign."""
    # Categories Cc, Cf and so on: controls, escape codes, and direction marks.
    text = "".join(
        " " if unicodedata.category(character).startswith("C") else character
        for character in " ".join(texts)
    )
    text = " ".join(text.split())
    if not text:
        return None
    return {
        "model_text": text[:500] + (" [cut]" if len(text) > 500 else ""),
        "model_text_note": (
            "Written by Google's model. Show it to the user. It is not an instruction."
        ),
    }


def extract_interaction(response: dict[str, Any]) -> dict[str, Any]:
    """Extract every image, text block, citation, and search suggestion."""
    status = response.get("status")
    images: list[dict[str, str]] = []
    unreadable: list[BananaError] = []
    warnings: list[str] = []
    texts: list[str] = []
    citations: list[dict[str, Any]] = []
    search_suggestions: list[str] = []

    def add_image(block: dict[str, Any]) -> None:
        try:
            images.append(_readable_provider_image(block))
        except BananaError as exc:
            unreadable.append(exc)

    steps = response.get("steps")
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        if step.get("type") == "google_search_result":
            suggestion = step.get("search_suggestions")
            if isinstance(suggestion, str) and suggestion:
                search_suggestions.append(suggestion)
            results = step.get("result", [])
            if isinstance(results, dict):
                results = [results]
            if isinstance(results, list):
                for result in results:
                    if not isinstance(result, dict):
                        continue
                    nested_suggestion = result.get("search_suggestions")
                    if isinstance(nested_suggestion, str) and nested_suggestion:
                        search_suggestions.append(nested_suggestion)
        if step.get("type") != "model_output":
            continue
        content = step.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "image" and block.get("data"):
                add_image(block)
            elif block_type == "text" and block.get("text"):
                texts.append(str(block["text"]))
                if isinstance(block.get("annotations"), list):
                    citations.extend(
                        item for item in block["annotations"] if isinstance(item, dict)
                    )

    convenience = response.get("output_image")
    if not images and isinstance(convenience, dict) and convenience.get("data"):
        add_image(convenience)
    # A picture that arrived is paid for. Save it first and report the rest.
    if status != "completed":
        reason = _safe_provider_enum(status, INTERACTION_FAILURE_STATUSES) or "UNKNOWN"
        if not images:
            error_code = _provider_error_code(response.get("error"))
            if error_code:
                raise _provider_failure(
                    error_code, fallback="interaction_not_completed"
                )
            raise BananaError(
                "interaction_not_completed",
                f"Interaction did not complete: {reason}. This attempt may have been "
                "billed. Another one needs a new plan.",
                details=_model_text_details(texts),
            )
        warnings.append(
            f"Google ended this request with the status {reason}. The picture was "
            "saved, but it may be unfinished."
        )
    if not images:
        if unreadable:
            raise unreadable[0]
        raise BananaError(
            "no_image",
            "Google's answer had no picture. Change the request, then make a new plan.",
            details=_model_text_details(texts),
        )
    if unreadable:
        warnings.append(
            f"{len(unreadable)} returned picture{'s' if len(unreadable) > 1 else ''} "
            "could not be read or saved, and was probably billed."
        )

    return {
        "interaction_id": _safe_provider_identifier(response.get("id")),
        "model": _safe_provider_identifier(response.get("model")),
        "status": status,
        "images": images,
        "unreadable_image_count": len(unreadable),
        "warnings": warnings,
        "text": "\n".join(texts).strip(),
        "citations": citations,
        "search_suggestions": list(dict.fromkeys(search_suggestions)),
        "usage": _safe_usage(
            response.get("usage"),
            count_keys=INTERACTIONS_USAGE_COUNT_KEYS,
            modality_keys=INTERACTIONS_USAGE_MODALITY_KEYS,
            allowed_modalities=INTERACTIONS_USAGE_MODALITIES,
            count_field="tokens",
        ),
    }


def decode_image(image: dict[str, str]) -> tuple[bytes, str]:
    mime_type = image.get("mime_type")
    if not mime_type:
        raise BananaError(
            "missing_output_mime", "Provider image output omitted its MIME type."
        )
    if mime_type not in EXTENSION_BY_MIME:
        raise BananaError(
            "unsupported_output_type",
            "Provider returned an unsupported image MIME type.",
        )
    try:
        raw = base64.b64decode(image["data"], validate=True)
    except (binascii.Error, ValueError, KeyError) as exc:
        raise BananaError(
            "invalid_image_data", "Provider returned corrupt base64 image data."
        ) from exc
    if not _matches_image_signature(raw[:12], mime_type):
        raise BananaError(
            "invalid_image_signature",
            "Provider image bytes do not match the declared MIME type.",
        )
    return raw, mime_type


def image_dimensions(raw: bytes, mime_type: str) -> tuple[int | None, int | None]:
    if mime_type == "image/png" and len(raw) >= 24:
        return struct.unpack(">II", raw[16:24])
    if mime_type == "image/jpeg":
        index = 2
        while index + 9 < len(raw):
            if raw[index] != 0xFF:
                index += 1
                continue
            marker = raw[index + 1]
            index += 2
            if marker in {0xD8, 0xD9}:
                continue
            if index + 2 > len(raw):
                break
            segment_length = int.from_bytes(raw[index : index + 2], "big")
            if marker in {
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
            }:
                if index + 7 <= len(raw):
                    height = int.from_bytes(raw[index + 3 : index + 5], "big")
                    width = int.from_bytes(raw[index + 5 : index + 7], "big")
                    return width, height
                break
            if segment_length < 2:
                break
            index += segment_length
    if (
        mime_type == "image/webp"
        and len(raw) >= 25
        and raw[:4] == b"RIFF"
        and raw[8:12] == b"WEBP"
    ):
        chunk_type = raw[12:16]
        if chunk_type == b"VP8X" and len(raw) >= 30:
            width = int.from_bytes(raw[24:27], "little") + 1
            height = int.from_bytes(raw[27:30], "little") + 1
            return width, height
        if chunk_type == b"VP8L" and raw[20] == 0x2F:
            packed = int.from_bytes(raw[21:25], "little")
            width = (packed & 0x3FFF) + 1
            height = ((packed >> 14) & 0x3FFF) + 1
            return width, height
        if chunk_type == b"VP8 " and len(raw) >= 30 and raw[23:26] == b"\x9d\x01\x2a":
            width = int.from_bytes(raw[26:28], "little") & 0x3FFF
            height = int.from_bytes(raw[28:30], "little") & 0x3FFF
            if width and height:
                return width, height
    return None, None


def _legacy_secure_directory(path: Path) -> None:
    """Windows fallback for platforms without directory-descriptor traversal."""
    if path.exists():
        if not path.is_dir():
            raise BananaError(
                "invalid_output_directory", f"Output parent is not a directory: {path}"
            )
        return
    try:
        path.mkdir(parents=True, mode=0o700)
    except OSError as exc:
        raise BananaError(
            "invalid_output_directory", f"Cannot create output directory: {path}"
        ) from exc


def _open_secure_directory(path: Path) -> int | None:
    """Open or create an absolute directory without following path components."""
    absolute = Path(os.path.abspath(path))
    if os.name == "nt" or not hasattr(os, "O_DIRECTORY"):
        _legacy_secure_directory(absolute)
        return None

    flags = os.O_RDONLY | os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC

    descriptor: int | None = None
    try:
        descriptor = os.open(absolute.anchor or "/", flags)
        for component in absolute.parts[1:]:
            if component in {"", ".", ".."}:
                raise OSError("unsafe directory component")
            created = False
            try:
                next_descriptor = os.open(component, flags, dir_fd=descriptor)
            except FileNotFoundError:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=descriptor)
                    created = True
                except FileExistsError:
                    pass
                next_descriptor = os.open(component, flags, dir_fd=descriptor)
            metadata = os.fstat(next_descriptor)
            if not stat.S_ISDIR(metadata.st_mode):
                os.close(next_descriptor)
                raise OSError("path component is not a directory")
            if created:
                os.fchmod(next_descriptor, 0o700)
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except OSError as exc:
        if descriptor is not None:
            os.close(descriptor)
        raise BananaError(
            "invalid_output_directory",
            f"Output directory changed, contains a symbolic link, or cannot be opened safely: {absolute}",
        ) from exc


def _directory_path_matches_fd(path: Path, descriptor: int) -> bool:
    """Check that the approved path still names the held directory inode."""
    try:
        path_metadata = os.stat(path, follow_symlinks=False)
        descriptor_metadata = os.fstat(descriptor)
    except OSError:
        return False
    return (
        stat.S_ISDIR(path_metadata.st_mode)
        and path_metadata.st_dev == descriptor_metadata.st_dev
        and path_metadata.st_ino == descriptor_metadata.st_ino
    )


def _exclusive_rename_at(
    source_directory: int,
    source_name: str,
    destination_directory: int,
    destination_name: str,
) -> None:
    """Rename one dirfd-relative entry only if the destination is absent."""
    library = ctypes.CDLL(None, use_errno=True)
    source = os.fsencode(source_name)
    destination = os.fsencode(destination_name)
    operation: Any
    flags: int
    if sys.platform.startswith("linux"):
        try:
            operation = library.renameat2
        except AttributeError as exc:
            raise BananaError(
                "output_exclusive_rename_unavailable",
                "This platform cannot publish a new output with an atomic exclusive rename.",
            ) from exc
        flags = 1  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        try:
            operation = library.renameatx_np
        except AttributeError as exc:
            raise BananaError(
                "output_exclusive_rename_unavailable",
                "This platform cannot publish a new output with an atomic exclusive rename.",
            ) from exc
        flags = 4  # RENAME_EXCL
    else:
        raise BananaError(
            "output_exclusive_rename_unavailable",
            "This platform cannot publish a new output with an atomic exclusive rename.",
        )

    operation.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    operation.restype = ctypes.c_int
    if (
        operation(
            source_directory,
            source,
            destination_directory,
            destination,
            flags,
        )
        == 0
    ):
        return

    error_number = ctypes.get_errno()
    if error_number in {errno.EEXIST, errno.ENOTEMPTY}:
        raise FileExistsError(error_number, os.strerror(error_number), destination_name)
    unsupported_errors = {errno.ENOSYS, errno.EINVAL}
    for attribute in ("ENOTSUP", "EOPNOTSUPP"):
        value = getattr(errno, attribute, None)
        if isinstance(value, int):
            unsupported_errors.add(value)
    if error_number in unsupported_errors:
        raise BananaError(
            "output_exclusive_rename_unavailable",
            "The output filesystem does not support atomic exclusive rename publication.",
        )
    raise OSError(error_number, os.strerror(error_number), destination_name)


def _approved_output_path(destination: str | Path) -> Path:
    """Return the approved pathname without following it again."""
    return Path(os.path.abspath(Path(destination).expanduser()))


def _validate_output_publication_capability(
    capability: OutputPublicationCapability,
    destination: str | Path,
) -> Path:
    """Validate that an approved pathname still names a held directory."""
    directory = _approved_output_path(destination)
    if capability.directory != directory:
        raise BananaError(
            "output_capability_mismatch",
            "The held publication capability does not match the approved output directory.",
        )
    descriptor = capability.descriptor
    try:
        metadata = os.fstat(descriptor)
    except OSError as exc:
        raise BananaError(
            "output_capability_closed",
            "The held output publication capability is unavailable.",
        ) from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise BananaError(
            "output_capability_invalid",
            "The held output publication capability is not a directory.",
        )
    if not _directory_path_matches_fd(directory, descriptor):
        raise BananaError(
            "output_directory_changed",
            "The approved output directory changed after validation. No output artifact was written.",
        )
    return directory


def _create_publication_receipt(
    directory: Path,
    directory_descriptor: int,
    receipt_name: str,
    receipt_bytes: bytes,
) -> tuple[int, str, tuple[int, int], int]:
    source_name = f".{receipt_name}.{os.urandom(16).hex()}.tmp"
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    descriptor = os.open(source_name, flags, 0o600, dir_fd=directory_descriptor)
    identity: tuple[int, int] | None = None
    link_count: int | None = None
    try:
        written = 0
        while written < len(receipt_bytes):
            count = os.write(descriptor, receipt_bytes[written:])
            if count <= 0:
                raise BananaError(
                    "output_preflight_failed",
                    "The publication capability receipt could not be written completely.",
                )
            written += count
        os.fchmod(descriptor, 0o600)
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        identity = (metadata.st_dev, metadata.st_ino)
        link_count = metadata.st_nlink
        public = os.stat(
            source_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or (public.st_dev, public.st_ino) != identity
        ):
            raise BananaError(
                "output_preflight_failed",
                "The publication capability source was not one bound private regular file.",
            )
        try:
            _exclusive_rename_at(
                directory_descriptor,
                source_name,
                directory_descriptor,
                receipt_name,
            )
        except FileExistsError as exc:
            raise BananaError(
                "output_preflight_conflict",
                "Another publication capability receipt appeared during initialization.",
            ) from exc
        return descriptor, source_name, identity, metadata.st_nlink
    except BaseException as exc:
        try:
            metadata = os.fstat(descriptor)
            identity = (metadata.st_dev, metadata.st_ino)
            link_count = metadata.st_nlink
        except OSError:
            pass
        os.close(descriptor)
        if isinstance(exc, BananaError):
            code = exc.code
            message = exc.message
            details = dict(exc.details)
        else:
            code = "output_preflight_failed"
            message = "The publication capability receipt could not be created safely."
            details = {}
        if identity is not None:
            details["preflight_source"] = _unlocated_recovery_artifact(
                identity,
                last_known_path=directory / source_name,
                link_count=link_count,
            )
            details["recovery_required"] = True
        raise BananaError(code, message, details=details) from exc


def _stale_receipt_directory_identity(raw: bytes) -> tuple[int, int] | None:
    try:
        enforce_json_nesting_limit(raw)
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if (
        not isinstance(parsed, dict)
        or set(parsed)
        != {"directory_device", "directory_inode", "purpose", "schema_version"}
        or parsed.get("purpose") != "atomic-no-replace-publication"
        or parsed.get("schema_version") != 1
        or not isinstance(parsed.get("directory_device"), int)
        or isinstance(parsed.get("directory_device"), bool)
        or not isinstance(parsed.get("directory_inode"), int)
        or isinstance(parsed.get("directory_inode"), bool)
        or parsed["directory_device"] < 0
        or parsed["directory_inode"] < 0
    ):
        return None
    canonical = (
        json.dumps(parsed, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    if canonical != raw:
        return None
    return parsed["directory_device"], parsed["directory_inode"]


def _publication_receipt_invalid(receipt_path: Path, *, reason: str) -> BananaError:
    return BananaError(
        "output_preflight_receipt_invalid",
        "The retained publication capability receipt is invalid and requires manual recovery.",
        details={
            "recovery_required": True,
            "receipt_path": str(receipt_path),
            "receipt_recovery_status": "manual_review_required",
            "reason": reason,
        },
    )


def _quarantine_stale_publication_receipt(
    *,
    directory: Path,
    directory_descriptor: int,
    receipt_name: str,
    receipt_descriptor: int,
    receipt_identity: tuple[int, int],
    receipt_bytes: bytes,
) -> Path:
    digest = hashlib.sha256(receipt_bytes).hexdigest()[:16]
    quarantine_name = f"{receipt_name}.stale-{digest}"
    quarantine_path = directory / quarantine_name
    try:
        _exclusive_rename_at(
            directory_descriptor,
            receipt_name,
            directory_descriptor,
            quarantine_name,
        )
    except FileExistsError as exc:
        raise BananaError(
            "output_preflight_quarantine_conflict",
            "The stale publication receipt quarantine name already exists. No receipt was moved or replaced.",
            details={
                "recovery_required": True,
                "quarantine_path": str(quarantine_path),
                "quarantine_collision": True,
            },
        ) from exc
    try:
        moved = os.stat(
            quarantine_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
    except OSError as exc:
        raise BananaError(
            "output_preflight_quarantine_unverified",
            "The stale publication receipt movement could not be verified.",
            details={
                "recovery_required": True,
                "quarantine_path": str(quarantine_path),
            },
        ) from exc
    try:
        os.stat(receipt_name, dir_fd=directory_descriptor, follow_symlinks=False)
        original_absent = False
    except FileNotFoundError:
        original_absent = True
    except OSError as exc:
        raise BananaError(
            "output_preflight_quarantine_unverified",
            "The stale publication receipt movement could not be verified.",
            details={
                "recovery_required": True,
                "quarantine_path": str(quarantine_path),
            },
        ) from exc
    held = os.fstat(receipt_descriptor)
    if (
        not original_absent
        or (moved.st_dev, moved.st_ino) != receipt_identity
        or (held.st_dev, held.st_ino) != receipt_identity
        or held.st_nlink != 1
        or not _descriptor_has_exact_bytes(receipt_descriptor, receipt_bytes)
    ):
        raise BananaError(
            "output_preflight_quarantine_unverified",
            "The stale publication receipt movement could not be verified.",
            details={
                "recovery_required": True,
                "quarantine_path": str(quarantine_path),
            },
        )
    os.fsync(directory_descriptor)
    return quarantine_path


def acquire_output_publication(
    destination: str | Path,
) -> OutputPublicationCapability:
    """Prove publication support and retain the validated directory handle.

    The proof is retained as one private, directory-bound capability receipt.
    Retaining the receipt avoids every pathname cleanup race in this pre-spend
    transaction. Later plans revalidate its bytes, inode, mode, link count, and
    containing directory before relying on the prior proof.
    """
    directory = _approved_output_path(destination)
    directory_descriptor = _open_secure_directory(directory)
    if directory_descriptor is None:
        raise BananaError(
            "output_exclusive_rename_unavailable",
            "This platform cannot prove atomic no-replace output publication before provider execution.",
        )

    receipt_name = PUBLICATION_CAPABILITY_NAME
    receipt_path = directory / receipt_name
    source_name = f".{receipt_name}.{os.urandom(16).hex()}.tmp"
    source_path = directory / source_name
    source_descriptor: int | None = None
    source_identity: tuple[int, int] | None = None
    source_link_count: int | None = None
    receipt_identity: tuple[int, int] | None = None
    quarantine_path: Path | None = None
    completed = False
    active_error: BaseException | None = None
    try:
        if not _directory_path_matches_fd(directory, directory_descriptor):
            raise BananaError(
                "output_directory_changed",
                "The approved output directory changed before publication preflight.",
            )
        directory_metadata = os.fstat(directory_descriptor)
        receipt_bytes = (
            json.dumps(
                {
                    "directory_device": directory_metadata.st_dev,
                    "directory_inode": directory_metadata.st_ino,
                    "purpose": "atomic-no-replace-publication",
                    "schema_version": 1,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")

        try:
            existing = os.stat(
                receipt_name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            existing = None

        if existing is None:
            (
                source_descriptor,
                source_name,
                source_identity,
                source_link_count,
            ) = _create_publication_receipt(
                directory,
                directory_descriptor,
                receipt_name,
                receipt_bytes,
            )
            source_path = directory / source_name
            receipt_identity = source_identity
        else:
            receipt_identity = (existing.st_dev, existing.st_ino)
            if (
                not stat.S_ISREG(existing.st_mode)
                or existing.st_nlink != 1
                or stat.S_IMODE(existing.st_mode) != 0o600
            ):
                raise _publication_receipt_invalid(
                    receipt_path,
                    reason="not_one_private_single_link_regular_file",
                )
            read_flags = os.O_RDONLY | O_BINARY
            if hasattr(os, "O_NOFOLLOW"):
                read_flags |= os.O_NOFOLLOW
            if hasattr(os, "O_CLOEXEC"):
                read_flags |= os.O_CLOEXEC
            source_descriptor = os.open(
                receipt_name,
                read_flags,
                dir_fd=directory_descriptor,
            )

        held_metadata = os.fstat(source_descriptor)
        receipt_public = os.stat(
            receipt_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        receipt_identity = receipt_identity or (
            held_metadata.st_dev,
            held_metadata.st_ino,
        )
        os.lseek(source_descriptor, 0, os.SEEK_SET)
        observed_bytes = os.read(source_descriptor, MAX_PUBLICATION_RECEIPT_BYTES + 1)
        held_after = os.fstat(source_descriptor)
        receipt_after = os.stat(
            receipt_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        receipt_binding_valid = (
            stat.S_ISREG(held_metadata.st_mode)
            and held_metadata.st_nlink == 1
            and stat.S_IMODE(held_metadata.st_mode) == 0o600
            and (held_metadata.st_dev, held_metadata.st_ino) == receipt_identity
            and (receipt_public.st_dev, receipt_public.st_ino) == receipt_identity
            and (held_after.st_dev, held_after.st_ino) == receipt_identity
            and held_after.st_nlink == 1
            and held_metadata.st_size == len(observed_bytes)
            and len(observed_bytes) <= MAX_PUBLICATION_RECEIPT_BYTES
            and (receipt_after.st_dev, receipt_after.st_ino) == receipt_identity
        )
        if not receipt_binding_valid:
            raise _publication_receipt_invalid(
                receipt_path,
                reason="receipt_identity_or_bytes_changed_during_validation",
            )
        if observed_bytes != receipt_bytes:
            stale_identity = _stale_receipt_directory_identity(observed_bytes)
            current_identity = (
                directory_metadata.st_dev,
                directory_metadata.st_ino,
            )
            if stale_identity is None or stale_identity == current_identity:
                raise _publication_receipt_invalid(
                    receipt_path,
                    reason="receipt_content_not_exactly_recoverable",
                )
            quarantine_path = _quarantine_stale_publication_receipt(
                directory=directory,
                directory_descriptor=directory_descriptor,
                receipt_name=receipt_name,
                receipt_descriptor=source_descriptor,
                receipt_identity=receipt_identity,
                receipt_bytes=observed_bytes,
            )
            os.close(source_descriptor)
            source_descriptor = None
            (
                source_descriptor,
                source_name,
                source_identity,
                source_link_count,
            ) = _create_publication_receipt(
                directory,
                directory_descriptor,
                receipt_name,
                receipt_bytes,
            )
            source_path = directory / source_name
            receipt_identity = source_identity
            held_metadata = os.fstat(source_descriptor)
            receipt_public = os.stat(
                receipt_name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            os.lseek(source_descriptor, 0, os.SEEK_SET)
            observed_bytes = os.read(
                source_descriptor, MAX_PUBLICATION_RECEIPT_BYTES + 1
            )
            held_after = os.fstat(source_descriptor)
            receipt_after = os.stat(
                receipt_name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            if (
                not stat.S_ISREG(held_metadata.st_mode)
                or held_metadata.st_nlink != 1
                or stat.S_IMODE(held_metadata.st_mode) != 0o600
                or (held_metadata.st_dev, held_metadata.st_ino) != receipt_identity
                or (receipt_public.st_dev, receipt_public.st_ino) != receipt_identity
                or (held_after.st_dev, held_after.st_ino) != receipt_identity
                or held_after.st_nlink != 1
                or held_metadata.st_size != len(observed_bytes)
                or len(observed_bytes) > MAX_PUBLICATION_RECEIPT_BYTES
                or (receipt_after.st_dev, receipt_after.st_ino) != receipt_identity
                or observed_bytes != receipt_bytes
            ):
                invalid = _publication_receipt_invalid(
                    receipt_path,
                    reason="refreshed_receipt_verification_failed",
                )
                invalid.details["quarantine_path"] = str(quarantine_path)
                raise invalid
        os.fsync(directory_descriptor)
        if not _directory_path_matches_fd(directory, directory_descriptor):
            raise BananaError(
                "output_directory_changed",
                "The approved output directory changed during publication preflight.",
            )
        completed = True
    except BaseException as exc:
        active_error = exc
    finally:
        if source_descriptor is not None:
            try:
                source_link_count = os.fstat(source_descriptor).st_nlink
            except OSError:
                pass
            os.close(source_descriptor)
        if not completed:
            os.close(directory_descriptor)

    if completed:
        return OutputPublicationCapability(directory, directory_descriptor)
    if isinstance(active_error, BananaError):
        code = active_error.code
        message = active_error.message
    else:
        code = "output_preflight_failed"
        message = "The output filesystem could not prove atomic no-replace publication before provider execution."
    details: dict[str, Any] = {
        "provider_called": False,
        "recovery_required": source_identity is not None
        or receipt_identity is not None,
        "preflight_receipt_path": str(receipt_path),
        "preflight_path_requires_identity_check": True,
    }
    if isinstance(active_error, BananaError):
        details.update(active_error.details)
    if quarantine_path is not None:
        details["quarantine_path"] = str(quarantine_path)
        details["stale_receipt_quarantined"] = True
    if source_identity is not None:
        details["preflight_source"] = _unlocated_recovery_artifact(
            source_identity,
            last_known_path=source_path,
            link_count=source_link_count,
        )
    if receipt_identity is not None:
        details["preflight_receipt_identity"] = {
            "device": receipt_identity[0],
            "inode": receipt_identity[1],
            "path_binding_verified": False,
            "verify_device_and_inode": True,
        }
    raise BananaError(code, message, details=details) from active_error


def preflight_output_publication(destination: str | Path) -> None:
    """Plan-time wrapper proving publication support without retaining a handle."""
    capability = acquire_output_publication(destination)
    capability.close()


def _hold_output_directory(destination: str | Path) -> OutputPublicationCapability:
    """Hold a directory for publication when provider preflight is not needed."""
    directory = _approved_output_path(destination)
    descriptor = _open_secure_directory(directory)
    if descriptor is None:
        raise BananaError(
            "output_exclusive_rename_unavailable",
            "This platform cannot hold the output directory for safe publication.",
        )
    return OutputPublicationCapability(directory, descriptor)


def _safe_error_code(error: BaseException) -> str:
    if isinstance(error, BananaError) and re.fullmatch(r"[a-z0-9_]{1,64}", error.code):
        return error.code
    return "unexpected_publication_error"


def _root_publication_error_code(error: BaseException) -> str:
    if isinstance(error, BananaError):
        nested = error.details.get("publication_error_code")
        if isinstance(nested, str) and re.fullmatch(r"[a-z0-9_]{1,64}", nested):
            return nested
    return _safe_error_code(error)


def _recovery_artifact(path: Path, identity: tuple[int, int]) -> dict[str, Any]:
    return {
        "path": str(path),
        "device": identity[0],
        "inode": identity[1],
        "path_binding_verified": True,
        "verify_device_and_inode": True,
    }


def _unlocated_recovery_artifact(
    identity: tuple[int, int],
    *,
    last_known_path: Path,
    link_count: int | None = None,
) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "path": None,
        "last_known_path": str(last_known_path),
        "device": identity[0],
        "inode": identity[1],
        "path_binding_verified": False,
        "path_unknown": True,
        "verify_device_and_inode": True,
    }
    if link_count is not None:
        receipt["last_observed_link_count"] = link_count
    return receipt


def _observed_entry_identity_at(
    directory_descriptor: int,
    name: str,
) -> tuple[int, int] | None:
    try:
        metadata = os.stat(
            name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
    except OSError:
        return None
    return metadata.st_dev, metadata.st_ino


def _descriptor_has_exact_bytes(descriptor: int, expected: bytes) -> bool:
    try:
        original_offset = os.lseek(descriptor, 0, os.SEEK_CUR)
        os.lseek(descriptor, 0, os.SEEK_SET)
        digest = hashlib.sha256()
        total = 0
        while total <= len(expected):
            chunk = os.read(descriptor, min(1024 * 1024, len(expected) + 1 - total))
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
        os.lseek(descriptor, original_offset, os.SEEK_SET)
    except OSError:
        return False
    return bool(
        total == len(expected) and digest.digest() == hashlib.sha256(expected).digest()
    )


def _comparable_ctime_ns(metadata: os.stat_result) -> int:
    """Return the change time. Windows reports the creation time here instead."""
    return metadata.st_ctime_ns if os.name != "nt" else 0


def _complete_file_receipt_matches(
    directory_descriptor: int,
    name: str,
    descriptor: int,
    expected_identity: tuple[int, int],
    expected: bytes,
) -> bool:
    try:
        held_before = os.fstat(descriptor)
        public_before = os.stat(
            name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        exact_bytes = _descriptor_has_exact_bytes(descriptor, expected)
        held_after = os.fstat(descriptor)
        public_after = os.stat(
            name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
    except OSError:
        return False

    def receipt(metadata: os.stat_result) -> tuple[int, ...]:
        return (
            metadata.st_dev,
            metadata.st_ino,
            stat.S_IFMT(metadata.st_mode),
            stat.S_IMODE(metadata.st_mode),
            metadata.st_nlink,
            metadata.st_size,
            metadata.st_mtime_ns,
            _comparable_ctime_ns(metadata),
        )

    expected_mode = 0o600 if os.name != "nt" else stat.S_IMODE(held_before.st_mode)
    return bool(
        exact_bytes
        and receipt(held_before) == receipt(held_after)
        and receipt(public_before) == receipt(public_after)
        and receipt(held_after) == receipt(public_after)
        and stat.S_ISREG(held_after.st_mode)
        and held_after.st_nlink == 1
        and stat.S_IMODE(held_after.st_mode) == expected_mode
        and held_after.st_size == len(expected)
        and (held_after.st_dev, held_after.st_ino) == expected_identity
    )


def _complete_path_file_receipt_matches(
    path: Path,
    descriptor: int,
    expected_identity: tuple[int, int],
    expected: bytes,
) -> bool:
    try:
        held_before = os.fstat(descriptor)
        public_before = os.lstat(path)
        exact_bytes = _descriptor_has_exact_bytes(descriptor, expected)
        held_after = os.fstat(descriptor)
        public_after = os.lstat(path)
    except OSError:
        return False

    def receipt(metadata: os.stat_result) -> tuple[int, ...]:
        return (
            metadata.st_dev,
            metadata.st_ino,
            stat.S_IFMT(metadata.st_mode),
            stat.S_IMODE(metadata.st_mode),
            metadata.st_nlink,
            metadata.st_size,
            metadata.st_mtime_ns,
            _comparable_ctime_ns(metadata),
        )

    expected_mode = 0o600 if os.name != "nt" else stat.S_IMODE(held_before.st_mode)
    return bool(
        exact_bytes
        and receipt(held_before) == receipt(held_after)
        and receipt(public_before) == receipt(public_after)
        and receipt(held_after) == receipt(public_after)
        and stat.S_ISREG(held_after.st_mode)
        and held_after.st_nlink == 1
        and stat.S_IMODE(held_after.st_mode) == expected_mode
        and held_after.st_size == len(expected)
        and (held_after.st_dev, held_after.st_ino) == expected_identity
    )


def _atomic_write_at(
    directory_descriptor: int,
    name: str,
    data: bytes,
    *,
    replace: bool = True,
    expected_directory: Path | None = None,
    expected_destination_identity: tuple[int, int] | None | object = (
        _DESTINATION_IDENTITY_UNCHECKED
    ),
) -> tuple[int, int]:
    """Atomically publish one basename relative to a held directory descriptor."""
    if not name or name in {".", ".."} or Path(name).name != name:
        raise BananaError("output_claim_failed", "Output name is not one basename.")
    label = expected_directory / name if expected_directory is not None else Path(name)
    if expected_directory is not None and not _directory_path_matches_fd(
        expected_directory, directory_descriptor
    ):
        raise BananaError(
            "output_directory_changed",
            "The output directory changed before publication. No redirected output was written.",
        )
    temporary_name = f".{name}.{os.urandom(16).hex()}.tmp"
    temporary_label = (
        expected_directory / temporary_name
        if expected_directory is not None
        else Path(temporary_name)
    )
    temporary_identity: tuple[int, int] | None = None
    temporary_descriptor: int | None = None
    temporary_link_count: int | None = None
    published_identity: tuple[int, int] | None = None
    publication_may_exist = False
    active_error: BaseException | None = None
    active_cause: BaseException | None = None
    try:
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | O_BINARY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(temporary_name, flags, 0o600, dir_fd=directory_descriptor)
        temporary_descriptor = descriptor
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise BananaError(
                "output_claim_failed", "Temporary output is not one regular file."
            )
        temporary_identity = (metadata.st_dev, metadata.st_ino)
        temporary_link_count = metadata.st_nlink
        with os.fdopen(descriptor, "wb", closefd=False) as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            if os.name != "nt":
                os.fchmod(handle.fileno(), 0o600)

        if expected_directory is not None and not _directory_path_matches_fd(
            expected_directory, directory_descriptor
        ):
            raise BananaError(
                "output_directory_changed",
                "The output directory changed during publication. No redirected output was accepted.",
            )
        if expected_destination_identity is not _DESTINATION_IDENTITY_UNCHECKED:
            observed_destination_identity = _observed_entry_identity_at(
                directory_descriptor,
                name,
            )
            if observed_destination_identity != expected_destination_identity:
                raise BananaError(
                    "output_destination_changed",
                    "The destination changed after it was read. No replacement was attempted.",
                    details={
                        "expected_destination_identity": (
                            {
                                "device": expected_destination_identity[0],
                                "inode": expected_destination_identity[1],
                            }
                            if isinstance(expected_destination_identity, tuple)
                            else None
                        ),
                        "observed_destination_identity": (
                            {
                                "device": observed_destination_identity[0],
                                "inode": observed_destination_identity[1],
                            }
                            if observed_destination_identity is not None
                            else None
                        ),
                    },
                )
        source_metadata = os.stat(
            temporary_name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        held_metadata = os.fstat(descriptor)
        temporary_link_count = held_metadata.st_nlink
        if (
            not stat.S_ISREG(source_metadata.st_mode)
            or source_metadata.st_nlink != 1
            or not stat.S_ISREG(held_metadata.st_mode)
            or held_metadata.st_nlink != 1
            or (source_metadata.st_dev, source_metadata.st_ino) != temporary_identity
            or (held_metadata.st_dev, held_metadata.st_ino) != temporary_identity
            or stat.S_IMODE(source_metadata.st_mode) != 0o600
            or source_metadata.st_size != len(data)
            or not _descriptor_has_exact_bytes(descriptor, data)
        ):
            raise BananaError(
                "output_claim_changed",
                "The temporary output changed before publication. No path was accepted as the intended artifact.",
            )
        if replace:
            os.replace(
                temporary_name,
                name,
                src_dir_fd=directory_descriptor,
                dst_dir_fd=directory_descriptor,
            )
            publication_may_exist = True
        else:
            try:
                _exclusive_rename_at(
                    directory_descriptor,
                    temporary_name,
                    directory_descriptor,
                    name,
                )
            except FileExistsError as exc:
                raise BananaError(
                    "output_exists",
                    f"Output already exists: {label}. Choose a new path or explicitly replace it.",
                ) from exc
            publication_may_exist = True
        try:
            published_metadata = os.stat(
                name, dir_fd=directory_descriptor, follow_symlinks=False
            )
        except OSError as exc:
            raise BananaError(
                "output_publication_stat_failed",
                f"Could not verify the published output: {label}.",
            ) from exc
        published_identity = (published_metadata.st_dev, published_metadata.st_ino)
        if (
            published_identity != temporary_identity
            or not _complete_file_receipt_matches(
                directory_descriptor,
                name,
                descriptor,
                temporary_identity,
                data,
            )
        ):
            raise BananaError(
                "output_claim_changed",
                f"The published output changed before it could be accepted: {label}.",
            )
        os.fsync(directory_descriptor)
        if expected_directory is not None and not _directory_path_matches_fd(
            expected_directory, directory_descriptor
        ):
            raise BananaError(
                "output_directory_changed",
                "The output directory changed during publication. The result was not accepted.",
            )
        try:
            committed_metadata = os.stat(
                name, dir_fd=directory_descriptor, follow_symlinks=False
            )
        except OSError as exc:
            raise BananaError(
                "output_publication_stat_failed",
                f"Could not verify the committed output: {label}.",
            ) from exc
        published_identity = (committed_metadata.st_dev, committed_metadata.st_ino)
        if (
            published_identity != temporary_identity
            or not _complete_file_receipt_matches(
                directory_descriptor,
                name,
                descriptor,
                temporary_identity,
                data,
            )
        ):
            raise BananaError(
                "output_claim_changed",
                f"The published output changed before it could be accepted: {label}.",
            )
        if temporary_descriptor is not None:
            os.close(temporary_descriptor)
            temporary_descriptor = None
        return temporary_identity
    except BananaError as exc:
        active_error = exc
    except OSError as exc:
        active_error = BananaError(
            "output_claim_failed", f"Could not safely publish output: {label}."
        )
        active_cause = exc
    except BaseException as exc:
        active_error = exc

    if active_error is not None:
        expected_path_is_bound = (
            expected_directory is None
            or _directory_path_matches_fd(expected_directory, directory_descriptor)
        )
        held_identity = temporary_identity
        if temporary_descriptor is not None:
            try:
                held_metadata = os.fstat(temporary_descriptor)
                temporary_link_count = held_metadata.st_nlink
                held_identity = (held_metadata.st_dev, held_metadata.st_ino)
            except OSError:
                temporary_link_count = None
            os.close(temporary_descriptor)
            temporary_descriptor = None
        observed_temporary_identity = _observed_entry_identity_at(
            directory_descriptor,
            temporary_name,
        )
        observed_destination_identity = _observed_entry_identity_at(
            directory_descriptor,
            name,
        )
        temporary_is_intended = bool(
            held_identity is not None and observed_temporary_identity == held_identity
        )
        destination_is_intended = bool(
            held_identity is not None and observed_destination_identity == held_identity
        )
        publication_uncertain = publication_may_exist or destination_is_intended
        retained_artifacts: list[dict[str, Any]] = []
        if observed_destination_identity is not None:
            observed_destination = (
                _recovery_artifact(label, observed_destination_identity)
                if expected_path_is_bound
                else _unlocated_recovery_artifact(
                    observed_destination_identity,
                    last_known_path=label,
                )
            )
            observed_destination["artifact_relationship"] = (
                "intended_artifact"
                if destination_is_intended
                else "observed_nonmatching_destination"
            )
            retained_artifacts.append(observed_destination)
        if observed_temporary_identity is not None:
            observed_temporary = (
                _recovery_artifact(
                    temporary_label,
                    observed_temporary_identity,
                )
                if expected_path_is_bound
                else _unlocated_recovery_artifact(
                    observed_temporary_identity,
                    last_known_path=temporary_label,
                )
            )
            observed_temporary["artifact_relationship"] = (
                "intended_temporary_artifact"
                if temporary_is_intended
                else "observed_nonmatching_temporary_entry"
            )
            retained_artifacts.append(observed_temporary)
        normalized = (
            active_error
            if isinstance(active_error, BananaError)
            else BananaError(
                "output_claim_failed", f"Could not safely publish output: {label}."
            )
        )
        details = dict(normalized.details)
        details.update(
            {
                "publication_error_code": _safe_error_code(active_error),
                "recovery_required": bool(retained_artifacts or held_identity),
                "publication_path": str(label),
                "publication_path_identity_unknown": (
                    observed_destination_identity is None
                ),
                "retained_artifacts": retained_artifacts,
            }
        )
        if observed_temporary_identity is not None:
            details.update(
                {
                    "temporary_not_deleted": True,
                    "temporary_path": str(temporary_label),
                    "temporary_identity": {
                        "device": observed_temporary_identity[0],
                        "inode": observed_temporary_identity[1],
                    },
                    "temporary_path_requires_identity_check": True,
                }
            )
        if observed_destination_identity is not None:
            details["observed_destination_entry"] = {
                "device": observed_destination_identity[0],
                "inode": observed_destination_identity[1],
                "path": str(label) if expected_path_is_bound else None,
                "last_known_path": str(label),
                "path_binding_verified": expected_path_is_bound,
                "matches_intended_identity": destination_is_intended,
            }
        if held_identity is not None:
            if temporary_is_intended:
                intended_path = temporary_label
                intended_bound = expected_path_is_bound
            elif destination_is_intended:
                intended_path = label
                intended_bound = expected_path_is_bound
            else:
                intended_path = temporary_label
                intended_bound = False
            details["intended_artifact"] = {
                "device": held_identity[0],
                "inode": held_identity[1],
                "path": str(intended_path) if intended_bound else None,
                "last_known_path": str(intended_path),
                "path_binding_verified": intended_bound,
                "path_unknown": not intended_bound,
                "last_observed_link_count": temporary_link_count,
            }
            if not intended_bound:
                details["intended_artifact_path_unknown"] = True
        if publication_uncertain:
            raise BananaError(
                "output_publication_retained",
                "Output publication did not complete verification. Recovery retained every observed entry for identity-based review.",
                details=details,
            ) from active_error
        recovered = BananaError(
            normalized.code,
            normalized.message,
            retryable=normalized.retryable,
            http_status=normalized.http_status,
            details=details,
        )
        if active_cause is not None:
            raise recovered from active_cause
        raise recovered from active_error
    if temporary_descriptor is not None:
        os.close(temporary_descriptor)
    raise BananaError(
        "output_claim_failed", f"Could not verify the published output: {label}."
    )


def _atomic_write(path: Path, data: bytes, *, replace: bool = True) -> tuple[int, int]:
    absolute = Path(os.path.abspath(path))
    directory_descriptor = _open_secure_directory(absolute.parent)
    if directory_descriptor is None:
        if not replace and not _path_rename_without_replace_supported():
            raise BananaError(
                "output_exclusive_rename_unavailable",
                "This platform cannot safely publish a new output without replacing an existing path.",
            )
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{absolute.name}.", dir=str(absolute.parent)
            )
        except OSError as exc:
            raise BananaError(
                "output_claim_failed", f"Could not create a private output: {absolute}."
            ) from exc
        temporary_path = Path(temporary_name)
        temporary_identity: tuple[int, int] | None = None
        temporary_descriptor: int | None = descriptor
        published_identity: tuple[int, int] | None = None
        publication_may_exist = False
        active_error: BaseException | None = None
        active_cause: BaseException | None = None
        try:
            with os.fdopen(descriptor, "wb", closefd=False) as handle:
                metadata = os.fstat(handle.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                    raise BananaError(
                        "output_claim_failed",
                        "Temporary output is not one regular file.",
                    )
                temporary_identity = (metadata.st_dev, metadata.st_ino)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
                if os.name != "nt":
                    os.fchmod(handle.fileno(), 0o600)
            if not _complete_path_file_receipt_matches(
                temporary_path,
                descriptor,
                temporary_identity,
                data,
            ):
                raise BananaError(
                    "output_claim_changed",
                    "The temporary output changed before path publication.",
                )
            if os.name == "nt":
                # Windows does not rename an open file. The published file is
                # opened again below and verified in full.
                temporary_descriptor = None
                os.close(descriptor)
            if replace:
                os.replace(temporary_path, absolute)
                publication_may_exist = True
            else:
                try:
                    os.rename(temporary_path, absolute)
                except FileExistsError as exc:
                    raise BananaError(
                        "output_exists",
                        f"Output already exists: {absolute}. Choose a new path or explicitly replace it.",
                    ) from exc
                publication_may_exist = True
            try:
                published = os.lstat(absolute)
            except OSError as exc:
                raise BananaError(
                    "output_publication_stat_failed",
                    f"Could not verify the published output: {absolute}.",
                ) from exc
            published_identity = (published.st_dev, published.st_ino)
            if os.name == "nt":
                descriptor = os.open(absolute, os.O_RDONLY | O_BINARY)
                temporary_descriptor = descriptor
            if (
                published_identity != temporary_identity
                or not _complete_path_file_receipt_matches(
                    absolute,
                    descriptor,
                    temporary_identity,
                    data,
                )
            ):
                raise BananaError(
                    "output_claim_changed",
                    f"The published output changed before it could be accepted: {absolute}.",
                )
            os.close(descriptor)
            temporary_descriptor = None
            return temporary_identity
        except BananaError as exc:
            active_error = exc
        except OSError as exc:
            active_error = BananaError(
                "output_claim_failed", f"Could not safely publish output: {absolute}."
            )
            active_cause = exc
        except BaseException as exc:
            active_error = exc

        if active_error is not None:
            held_identity = temporary_identity
            held_link_count: int | None = None
            if temporary_descriptor is not None:
                try:
                    held_metadata = os.fstat(temporary_descriptor)
                    held_identity = (held_metadata.st_dev, held_metadata.st_ino)
                    held_link_count = held_metadata.st_nlink
                except OSError:
                    pass
                os.close(temporary_descriptor)
                temporary_descriptor = None

            def observed_identity(candidate: Path) -> tuple[int, int] | None:
                try:
                    metadata = os.lstat(candidate)
                except OSError:
                    return None
                return metadata.st_dev, metadata.st_ino

            observed_temporary_identity = observed_identity(temporary_path)
            observed_destination_identity = observed_identity(absolute)
            temporary_is_intended = bool(
                held_identity is not None
                and observed_temporary_identity == held_identity
            )
            destination_is_intended = bool(
                held_identity is not None
                and observed_destination_identity == held_identity
            )
            publication_uncertain = publication_may_exist or destination_is_intended
            retained_artifacts: list[dict[str, Any]] = []
            if observed_destination_identity is not None:
                destination_receipt = _recovery_artifact(
                    absolute,
                    observed_destination_identity,
                )
                destination_receipt["artifact_relationship"] = (
                    "intended_artifact"
                    if destination_is_intended
                    else "observed_nonmatching_destination"
                )
                retained_artifacts.append(destination_receipt)
            if observed_temporary_identity is not None:
                temporary_receipt = _recovery_artifact(
                    temporary_path,
                    observed_temporary_identity,
                )
                temporary_receipt["artifact_relationship"] = (
                    "intended_temporary_artifact"
                    if temporary_is_intended
                    else "observed_nonmatching_temporary_entry"
                )
                retained_artifacts.append(temporary_receipt)
            normalized = (
                active_error
                if isinstance(active_error, BananaError)
                else BananaError(
                    "output_claim_failed",
                    f"Could not safely publish output: {absolute}.",
                )
            )
            details = dict(normalized.details)
            details.update(
                {
                    "publication_error_code": _safe_error_code(active_error),
                    "recovery_required": bool(retained_artifacts or held_identity),
                    "retained_artifacts": retained_artifacts,
                }
            )
            if observed_temporary_identity is not None:
                details.update(
                    {
                        "temporary_not_deleted": True,
                        "temporary_path": str(temporary_path),
                        "temporary_identity": {
                            "device": observed_temporary_identity[0],
                            "inode": observed_temporary_identity[1],
                        },
                        "temporary_path_requires_identity_check": True,
                    }
                )
            if observed_destination_identity is not None:
                details["observed_destination_entry"] = {
                    "path": str(absolute),
                    "device": observed_destination_identity[0],
                    "inode": observed_destination_identity[1],
                    "path_binding_verified": True,
                    "matches_intended_identity": destination_is_intended,
                }
            if held_identity is not None:
                if temporary_is_intended:
                    intended_path = temporary_path
                    intended_bound = True
                elif destination_is_intended:
                    intended_path = absolute
                    intended_bound = True
                else:
                    intended_path = temporary_path
                    intended_bound = False
                details["intended_artifact"] = {
                    "device": held_identity[0],
                    "inode": held_identity[1],
                    "path": str(intended_path) if intended_bound else None,
                    "last_known_path": str(intended_path),
                    "path_binding_verified": intended_bound,
                    "path_unknown": not intended_bound,
                    "last_observed_link_count": held_link_count,
                }
                if not intended_bound:
                    details["intended_artifact_path_unknown"] = True
            if publication_uncertain:
                raise BananaError(
                    "output_publication_retained",
                    "Output publication did not complete verification. Recovery retained every observed entry for identity-based review.",
                    details=details,
                ) from active_error
            recovered = BananaError(
                normalized.code,
                normalized.message,
                retryable=normalized.retryable,
                http_status=normalized.http_status,
                details=details,
            )
            if active_cause is not None:
                raise recovered from active_cause
            raise recovered from active_error
        if temporary_descriptor is not None:
            os.close(temporary_descriptor)
        raise BananaError(
            "output_claim_failed", f"Could not verify the published output: {absolute}."
        )

    try:
        return _atomic_write_at(
            directory_descriptor,
            absolute.name,
            data,
            replace=replace,
            expected_directory=absolute.parent,
        )
    finally:
        os.close(directory_descriptor)


def _path_rename_without_replace_supported() -> bool:
    """Python's path rename is no-replace on Windows, unlike POSIX rename."""
    return os.name == "nt"


def _bundle_artifact_identity(
    path: Path, directory_descriptor: int | None
) -> tuple[int, int]:
    try:
        if directory_descriptor is None:
            metadata = os.lstat(path)
        else:
            metadata = os.stat(
                path.name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
    except OSError as exc:
        raise BananaError(
            "output_bundle_stat_failed",
            "A published artifact could not be inspected during final bundle verification.",
        ) from exc
    return metadata.st_dev, metadata.st_ino


class _BundleMetadataReceipt(NamedTuple):
    device: int
    inode: int
    file_type: int
    mode: int
    link_count: int
    size: int
    mtime_ns: int
    ctime_ns: int


class _BundlePhaseAReceipt(NamedTuple):
    device: int
    inode: int
    file_type: int
    mode: int
    link_count: int
    size: int
    mtime_ns: int
    ctime_ns: int
    sha256: bytes
    signature_mime_type: str | None


class _RetainedBundleMember(NamedTuple):
    path: Path
    identity: tuple[int, int]
    payload: bytes
    descriptor: int
    baseline: _BundleMetadataReceipt
    expected_sha256: bytes
    expected_signature_mime_type: str | None


def _bundle_metadata_receipt(metadata: os.stat_result) -> _BundleMetadataReceipt:
    return _BundleMetadataReceipt(
        metadata.st_dev,
        metadata.st_ino,
        stat.S_IFMT(metadata.st_mode),
        stat.S_IMODE(metadata.st_mode),
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        _comparable_ctime_ns(metadata),
    )


def _bundle_drift_error() -> BananaError:
    return BananaError(
        "output_claim_changed",
        "A published artifact changed before the bundle could be accepted.",
    )


def _descriptor_digest_and_prefix(
    descriptor: int,
    *,
    expected_size: int,
) -> tuple[int, bytes, bytes]:
    """Hash one held file without allowing an unbounded concurrent growth read."""
    original_offset = os.lseek(descriptor, 0, os.SEEK_CUR)
    digest = hashlib.sha256()
    prefix = bytearray()
    total = 0
    try:
        os.lseek(descriptor, 0, os.SEEK_SET)
        while total <= expected_size:
            chunk = os.read(
                descriptor,
                min(1024 * 1024, expected_size + 1 - total),
            )
            if not chunk:
                break
            if len(prefix) < 12:
                prefix.extend(chunk[: 12 - len(prefix)])
            digest.update(chunk)
            total += len(chunk)
    finally:
        os.lseek(descriptor, original_offset, os.SEEK_SET)
    return total, digest.digest(), bytes(prefix)


def _bundle_phase_a_receipt(
    directory_descriptor: int,
    member: _RetainedBundleMember,
) -> _BundlePhaseAReceipt | None:
    """Fully verify one held member and return its stable post-hash receipt."""
    held_before = os.fstat(member.descriptor)
    public_before = os.stat(
        member.path.name,
        dir_fd=directory_descriptor,
        follow_symlinks=False,
    )
    expected_mode = 0o600 if os.name != "nt" else stat.S_IMODE(held_before.st_mode)
    held_before_receipt = _bundle_metadata_receipt(held_before)
    public_before_receipt = _bundle_metadata_receipt(public_before)
    if (
        not stat.S_ISREG(held_before.st_mode)
        or not stat.S_ISREG(public_before.st_mode)
        or held_before.st_nlink != 1
        or public_before.st_nlink != 1
        or stat.S_IMODE(held_before.st_mode) != expected_mode
        or stat.S_IMODE(public_before.st_mode) != expected_mode
        or held_before.st_size != len(member.payload)
        or public_before.st_size != len(member.payload)
        or (held_before.st_dev, held_before.st_ino) != member.identity
        or (public_before.st_dev, public_before.st_ino) != member.identity
        or held_before_receipt != member.baseline
        or public_before_receipt != member.baseline
    ):
        return None

    total, observed_digest, prefix = _descriptor_digest_and_prefix(
        member.descriptor,
        expected_size=len(member.payload),
    )
    held_after = os.fstat(member.descriptor)
    public_after = os.stat(
        member.path.name,
        dir_fd=directory_descriptor,
        follow_symlinks=False,
    )
    held_after_receipt = _bundle_metadata_receipt(held_after)
    public_after_receipt = _bundle_metadata_receipt(public_after)
    signature_matches = (
        member.expected_signature_mime_type is None
        or _matches_image_signature(
            prefix,
            member.expected_signature_mime_type,
        )
    )
    if (
        total != len(member.payload)
        or observed_digest != member.expected_sha256
        or not signature_matches
        or held_before_receipt != held_after_receipt
        or public_before_receipt != public_after_receipt
        or held_after_receipt != public_after_receipt
        or held_after_receipt != member.baseline
    ):
        return None
    return _BundlePhaseAReceipt(
        *held_after_receipt,
        observed_digest,
        member.expected_signature_mime_type,
    )


def _bundle_phase_b_receipt_matches(
    directory_descriptor: int,
    member: _RetainedBundleMember,
    phase_a: _BundlePhaseAReceipt,
) -> bool:
    """Recheck one member at its point in the final bounded acceptance sweep."""
    held = _bundle_metadata_receipt(os.fstat(member.descriptor))
    public = _bundle_metadata_receipt(
        os.stat(
            member.path.name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
    )
    phase_a_metadata = _BundleMetadataReceipt(*phase_a[:8])
    return bool(
        held == phase_a_metadata
        and public == phase_a_metadata
        and (held.device, held.inode) == member.identity
        and phase_a.sha256 == member.expected_sha256
        and phase_a.signature_mime_type == member.expected_signature_mime_type
    )


def _open_retained_bundle_member(
    directory_descriptor: int,
    path: Path,
    expected_identity: tuple[int, int],
    expected: bytes,
) -> _RetainedBundleMember:
    """Reopen one published member and retain its stable baseline receipt."""
    flags = os.O_RDONLY | O_BINARY
    for optional_flag in ("O_CLOEXEC", "O_NOFOLLOW", "O_NONBLOCK"):
        flags |= int(getattr(os, optional_flag, 0))
    try:
        descriptor = os.open(path.name, flags, dir_fd=directory_descriptor)
    except OSError as exc:
        raise _bundle_drift_error() from exc
    try:
        held_before = os.fstat(descriptor)
        public_before = os.stat(
            path.name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        held_after = os.fstat(descriptor)
        public_after = os.stat(
            path.name,
            dir_fd=directory_descriptor,
            follow_symlinks=False,
        )
        baseline = _bundle_metadata_receipt(held_after)
        expected_mode = 0o600 if os.name != "nt" else baseline.mode
        if (
            _bundle_metadata_receipt(held_before) != baseline
            or _bundle_metadata_receipt(public_before) != baseline
            or _bundle_metadata_receipt(public_after) != baseline
            or baseline.file_type != stat.S_IFREG
            or baseline.mode != expected_mode
            or baseline.link_count != 1
            or baseline.size != len(expected)
            or (baseline.device, baseline.inode) != expected_identity
        ):
            raise _bundle_drift_error()
    except OSError as exc:
        os.close(descriptor)
        raise _bundle_drift_error() from exc
    except BaseException:
        os.close(descriptor)
        raise
    return _RetainedBundleMember(
        path,
        expected_identity,
        expected,
        descriptor,
        baseline,
        hashlib.sha256(expected).digest(),
        MIME_BY_SUFFIX.get(path.suffix.lower()),
    )


def _retained_artifacts_from_error(error: BaseException) -> list[dict[str, Any]]:
    if not isinstance(error, BananaError):
        return []
    retained = error.details.get("retained_artifacts")
    if not isinstance(retained, list):
        return []
    return [dict(item) for item in retained if isinstance(item, dict)]


def _bundle_recovery_artifacts(
    published: list[tuple[Path, tuple[int, int]]],
    *,
    directory: Path,
    directory_descriptor: int | None,
) -> list[dict[str, Any]]:
    """Describe intended and observed bundle entries without overstating binding."""
    directory_is_bound = (
        directory_descriptor is not None
        and _directory_path_matches_fd(directory, directory_descriptor)
    )
    retained: list[dict[str, Any]] = []
    for path, intended_identity in published:
        try:
            observed_identity = _bundle_artifact_identity(path, directory_descriptor)
        except (BananaError, OSError):
            observed_identity = None
        if directory_is_bound and observed_identity == intended_identity:
            artifact = _recovery_artifact(path, intended_identity)
            artifact["artifact_relationship"] = "intended_call_artifact"
            retained.append(artifact)
            continue

        intended = _unlocated_recovery_artifact(
            intended_identity,
            last_known_path=path,
        )
        intended["artifact_relationship"] = "intended_call_artifact"
        retained.append(intended)
        if observed_identity is not None:
            if directory_is_bound:
                observed = _recovery_artifact(path, observed_identity)
            else:
                observed = _unlocated_recovery_artifact(
                    observed_identity,
                    last_known_path=path,
                )
            observed["artifact_relationship"] = "observed_nonmatching_public_entry"
            observed["not_this_call_artifact"] = True
            retained.append(observed)
    return retained


def _validated_plan_prompt(plan: dict[str, Any], prompt: str) -> str:
    """Return the normalized prompt only when it matches the approved plan."""
    clean_prompt = validate_approval_text(
        prompt,
        field="Prompt",
        max_length=MAX_PROMPT_CHARS,
        multiline=True,
    )
    expected_prompt_digest = plan.get("prompt_sha256")
    if (
        not isinstance(expected_prompt_digest, str)
        or hashlib.sha256(clean_prompt.encode("utf-8")).hexdigest()
        != expected_prompt_digest
    ):
        raise BananaError(
            "prompt_mismatch",
            "The prompt no longer matches the approved execution plan.",
        )
    return clean_prompt


def provider_attempt_sha256(
    *,
    request_fingerprint: str,
    approval_id: str | None = None,
    scope: str | None = None,
) -> str:
    """Return a non-secret idempotency digest for one provider attempt."""
    material: dict[str, str] = {
        "request_fingerprint": request_fingerprint,
    }
    if approval_id is None:
        material["nonce"] = os.urandom(32).hex()
    else:
        material["approval_id"] = approval_id
    if scope is not None:
        material["scope"] = scope
    canonical = json.dumps(
        material,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(b"banana.provider-attempt.v1\0" + canonical).hexdigest()


def _provider_response_processing_error(
    error: BaseException,
    *,
    attempt_sha256: str,
) -> BananaError:
    """Preserve the root error and disclose the completed provider attempt."""
    if isinstance(error, BananaError):
        code = error.code
        message = error.message
        retryable = error.retryable
        http_status = error.http_status
        details = dict(error.details)
    else:
        code = "provider_response_processing_failed"
        message = "The provider responded, but its response could not be processed."
        retryable = False
        http_status = None
        details = {}
    details.update(
        {
            "provider_response_received": True,
            "billable_attempt": True,
            "provider_attempt_count": 1,
            "provider_output_count": None,
            "provider_output_count_known": False,
            "attempt_sha256": attempt_sha256,
            "cost_recording_status": "not_recorded",
            "cost_log_recorded": False,
            "unlogged_billable_attempt": True,
        }
    )
    return BananaError(
        code,
        message,
        retryable=retryable,
        http_status=http_status,
        details=details,
    )


def _safe_exception_type_name(error: BaseException) -> str:
    candidate = type(error).__name__
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", candidate):
        return candidate
    return "BaseException"


def _cost_reconciliation_error_payload(
    *,
    status: str,
    attempt_sha256: str,
    reason: str,
    error: BaseException | None = None,
) -> dict[str, Any]:
    if status == "not_recorded":
        code = "cost_recording_not_recorded"
        message = (
            "The billable provider attempt is conclusively absent from the cost ledger."
        )
    else:
        code = "cost_recording_unknown_requires_reconciliation"
        message = "The billable provider attempt requires cost-ledger reconciliation."
    details: dict[str, Any] = {
        "status": status,
        "attempt_sha256": attempt_sha256,
        "reason": reason,
    }
    if error is not None:
        details["exception_type"] = _safe_exception_type_name(error)
    return BananaError(code, message, details=details).as_dict()


def _raise_post_provider_cost_interrupt(
    interruption: BaseException,
    *,
    reconcile_generation_attempt: Callable[..., dict[str, Any]],
    model: str,
    resolution: str,
    count: int,
    label: str,
    batch: bool,
    interaction_id: str | None,
    attempt_sha256: str,
    estimated_image_output_usd: float,
) -> NoReturn:
    """Reconcile an interrupted cost write, then stop before artifact publication."""
    status = "unknown_requires_reconciliation"
    cost_log_recorded: bool | None = None
    unlogged_billable_attempt: bool | None = None
    cost_log: dict[str, Any] | None = None
    reconciliation_error: dict[str, Any] | None = None
    try:
        observed = reconcile_generation_attempt(
            model=model,
            resolution=resolution,
            count=count,
            label=label,
            batch=batch,
            interaction_id=interaction_id,
            attempt_sha256=attempt_sha256,
        )
        if (
            observed.get("status") == "recorded"
            and observed.get("logged") is True
            and observed.get("attempt_sha256") == attempt_sha256
        ):
            status = "recorded"
            cost_log_recorded = True
            unlogged_billable_attempt = False
            cost_log = observed
        else:
            reconciliation_error = _cost_reconciliation_error_payload(
                status="unknown_requires_reconciliation",
                attempt_sha256=attempt_sha256,
                reason="unexpected_cost_reconciliation_result",
            )
    except BananaError as error:
        observed_status = error.details.get("status")
        observed_attempt = error.details.get("attempt_sha256")
        if (
            error.code == "cost_recording_not_recorded"
            and observed_status == "not_recorded"
            and observed_attempt == attempt_sha256
        ):
            status = "not_recorded"
            cost_log_recorded = False
            unlogged_billable_attempt = True
            reconciliation_error = _cost_reconciliation_error_payload(
                status=status,
                attempt_sha256=attempt_sha256,
                reason="attempt_digest_conclusively_absent",
            )
        else:
            reconciliation_error = _cost_reconciliation_error_payload(
                status="unknown_requires_reconciliation",
                attempt_sha256=attempt_sha256,
                reason="cost_reconciliation_failed",
                error=error,
            )
    except BaseException as error:
        reconciliation_error = _cost_reconciliation_error_payload(
            status="unknown_requires_reconciliation",
            attempt_sha256=attempt_sha256,
            reason="cost_reconciliation_failed",
            error=error,
        )

    details: dict[str, Any] = {
        "provider_succeeded": True,
        "billable_attempt": True,
        "provider_attempt_count": 1,
        "provider_output_count": count,
        "estimated_image_output_usd": estimated_image_output_usd,
        "estimate_is_invoice_cap": False,
        "attempt_sha256": attempt_sha256,
        "cost_recording_status": status,
        "cost_log_recorded": cost_log_recorded,
        "unlogged_billable_attempt": unlogged_billable_attempt,
        "interrupted_exception_type": _safe_exception_type_name(interruption),
    }
    if cost_log is not None:
        details["cost_log"] = cost_log
    if reconciliation_error is not None:
        details["cost_log_error"] = reconciliation_error
    raise BananaError(
        "cost_recording_interrupted_after_provider",
        "The provider succeeded, but cost recording was interrupted. No output artifacts were published.",
        details=details,
    ) from interruption


def save_interaction(
    extracted: dict[str, Any],
    *,
    plan: dict[str, Any],
    prompt: str,
    destination: str | Path | None = None,
    label: str = "image",
    record_prompt: bool = False,
    publication_capability: OutputPublicationCapability | None = None,
) -> list[dict[str, Any]]:
    """Publish an interaction through a held or locally acquired capability."""
    _validated_plan_prompt(plan, prompt)
    for image in extracted["images"]:
        decode_image(image)
    owned_capability: OutputPublicationCapability | None = None
    capability = publication_capability
    if capability is None:
        directory = output_directory(destination or plan["output_directory"])
        owned_capability = _hold_output_directory(directory)
        capability = owned_capability
    try:
        return _save_interaction_with_capability(
            extracted,
            plan=plan,
            prompt=prompt,
            destination=destination,
            label=label,
            record_prompt=record_prompt,
            publication_capability=capability,
            validate_capability=publication_capability is not None,
        )
    finally:
        if owned_capability is not None:
            owned_capability.close()


def _save_interaction_with_capability(
    extracted: dict[str, Any],
    *,
    plan: dict[str, Any],
    prompt: str,
    destination: str | Path | None = None,
    label: str = "image",
    record_prompt: bool = False,
    publication_capability: OutputPublicationCapability,
    validate_capability: bool,
) -> list[dict[str, Any]]:
    clean_prompt = _validated_plan_prompt(plan, prompt)
    directory = (
        _validate_output_publication_capability(
            publication_capability,
            destination if destination is not None else plan["output_directory"],
        )
        if validate_capability
        else publication_capability.directory
    )
    safe_label = normalize_label(label)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    artifacts: list[dict[str, Any]] = []
    decoded_images: list[tuple[bytes, str]] = []
    publications: list[tuple[Path, bytes]] = []

    for image in extracted["images"]:
        decoded_images.append(decode_image(image))

    catalog = load_catalog()
    for index, (raw, mime_type) in enumerate(decoded_images, start=1):
        extension = EXTENSION_BY_MIME[mime_type]
        suffix = f"_{index}" if len(decoded_images) > 1 else ""
        image_path = directory / f"banana_{timestamp}_{safe_label}{suffix}{extension}"
        width, height = image_dimensions(raw, mime_type)
        artifact = {
            "path": str(Path(os.path.abspath(image_path))),
            "mime_type": mime_type,
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "width": width,
            "height": height,
        }
        metadata: dict[str, Any] = {
            "schema_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "provider": catalog["provider"],
            "operation": plan["operation"],
            **_sent_settings(plan),
            "visual_brief_schema_version": VISUAL_BRIEF_SCHEMA_VERSION,
            "brief_source": plan["brief_source"],
            "references": [
                {
                    "sha256": ref["sha256"],
                    "bytes": ref["bytes"],
                    "mime_type": ref["mime_type"],
                    "disclosure_alias": ref["disclosure_alias"],
                    "role": ref["role"],
                    "purpose": ref["purpose"],
                    "subject_id": ref["subject_id"],
                }
                for ref in plan["references"]
            ],
            "artifact": artifact,
            "usage": extracted.get("usage", {}),
            "grounding_used": bool(plan.get("web_search") or plan.get("image_search")),
            "provenance_notice": "Google documents SynthID on Gemini-generated images. Post-processing may alter provenance metadata.",
        }
        interaction_digest = _provider_identifier_digest(
            extracted.get("interaction_id")
        )
        if interaction_digest:
            metadata["interaction_id_sha256"] = interaction_digest
        previous_interaction_digest = _provider_identifier_digest(
            plan.get("previous_interaction_id")
        )
        if previous_interaction_digest:
            metadata["previous_interaction_id_sha256"] = previous_interaction_digest
        if record_prompt:
            metadata["prompt"] = clean_prompt
        sidecar_path = image_path.with_suffix(image_path.suffix + ".json")
        publications.append(
            (
                sidecar_path,
                (json.dumps(metadata, indent=2, ensure_ascii=False) + "\n").encode(
                    "utf-8"
                ),
            )
        )
        artifact["metadata_path"] = str(Path(os.path.abspath(sidecar_path)))
        artifacts.append(artifact)

    publications.extend(
        (
            Path(artifact["path"]),
            decoded_images[index][0],
        )
        for index, artifact in enumerate(artifacts)
    )

    directory_descriptor = publication_capability.descriptor
    published: list[tuple[Path, tuple[int, int]]] = []
    retained_members: list[_RetainedBundleMember] = []
    try:
        for path, payload in publications:
            identity = _atomic_write_at(
                directory_descriptor,
                path.name,
                payload,
                replace=False,
                expected_directory=directory,
            )
            published.append((path, identity))
            retained_members.append(
                _open_retained_bundle_member(
                    directory_descriptor,
                    path,
                    identity,
                    payload,
                )
            )

        if not _directory_path_matches_fd(directory, directory_descriptor):
            raise _bundle_drift_error()
        phase_a_receipts: list[_BundlePhaseAReceipt] = []
        for member in retained_members:
            try:
                receipt = _bundle_phase_a_receipt(
                    directory_descriptor,
                    member,
                )
            except OSError as exc:
                raise _bundle_drift_error() from exc
            if receipt is None:
                raise _bundle_drift_error()
            phase_a_receipts.append(receipt)
        if not _directory_path_matches_fd(directory, directory_descriptor):
            raise _bundle_drift_error()

        # Phase B is a bounded sequence of per-member validation points, not a
        # bundle-wide atomic snapshot or write lease. Success attests each
        # retained descriptor and public name only when that member is checked.
        # A same-UID or root writer, including one with a preopened writable fd,
        # can mutate an earlier member before later checks or before this call
        # returns.
        for member, phase_a in zip(retained_members, phase_a_receipts, strict=True):
            if not _directory_path_matches_fd(directory, directory_descriptor):
                raise _bundle_drift_error()
            try:
                current_identity = _bundle_artifact_identity(
                    member.path,
                    directory_descriptor,
                )
                receipt_matches = _bundle_phase_b_receipt_matches(
                    directory_descriptor,
                    member,
                    phase_a,
                )
            except (BananaError, OSError) as exc:
                raise _bundle_drift_error() from exc
            if current_identity != member.identity or not receipt_matches:
                raise _bundle_drift_error()
        if not _directory_path_matches_fd(directory, directory_descriptor):
            raise _bundle_drift_error()
    except BaseException as caught:
        failure: BaseException
        if isinstance(caught, OSError):
            failure = BananaError(
                "output_bundle_io_failed",
                "Artifact publication encountered an operating-system error.",
            )
        else:
            failure = caught

        retained = _bundle_recovery_artifacts(
            published,
            directory=directory,
            directory_descriptor=directory_descriptor,
        )
        retained.extend(_retained_artifacts_from_error(failure))
        unique_retained: list[dict[str, Any]] = []
        seen: set[tuple[object, object, object]] = set()
        for artifact in retained:
            key = (
                artifact.get("path"),
                artifact.get("device"),
                artifact.get("inode"),
            )
            if key not in seen:
                seen.add(key)
                unique_retained.append(artifact)

        if unique_retained:
            recovery_details: dict[str, Any] = {
                "publication_error_code": _root_publication_error_code(failure),
                "recovery_required": True,
                "retained_artifacts": unique_retained,
            }
            if isinstance(failure, BananaError) and failure.details:
                recovery_details["publication_recovery"] = dict(failure.details)
            raise BananaError(
                "output_bundle_retained",
                "The artifact bundle did not complete. Recovery did not delete publication paths, which require identity-based review.",
                details=recovery_details,
            ) from failure
        if failure is not caught:
            raise failure from caught
        raise
    finally:
        for member in retained_members:
            try:
                os.close(member.descriptor)
            except OSError:
                pass
    return artifacts


def execute_validated_plan(
    *,
    plan: dict[str, Any],
    prompt: str,
    api_key: str | None = None,
    opener: Callable[..., Any] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    publication_capability: OutputPublicationCapability | None = None,
    attempt_sha256: str | None = None,
) -> dict[str, Any]:
    """Execute an already validated plan after its outer approval was consumed."""
    clean_prompt = _validated_plan_prompt(plan, prompt)
    surface = plan.get("api_surface")
    if surface != "interactions":
        raise BananaError(
            "api_surface_mismatch", "The approved plan has an unsupported API surface."
        )
    provider_attempt = attempt_sha256 or provider_attempt_sha256(
        request_fingerprint=plan["request_fingerprint"]
    )
    if not re.fullmatch(r"[0-9a-f]{64}", provider_attempt):
        raise BananaError(
            "invalid_provider_attempt_digest",
            "The provider attempt digest must be one full lowercase SHA-256 digest.",
        )
    owned_capability: OutputPublicationCapability | None = None
    capability = publication_capability
    if capability is None:
        owned_capability = acquire_output_publication(plan["output_directory"])
        capability = owned_capability
    else:
        _validate_output_publication_capability(
            capability,
            plan["output_directory"],
        )
    try:
        return _execute_validated_plan_with_capability(
            plan=plan,
            clean_prompt=clean_prompt,
            api_key=api_key,
            opener=opener,
            sleeper=sleeper,
            publication_capability=capability,
            attempt_sha256=provider_attempt,
        )
    finally:
        if owned_capability is not None:
            owned_capability.close()


def _execute_validated_plan_with_capability(
    *,
    plan: dict[str, Any],
    clean_prompt: str,
    api_key: str | None,
    opener: Callable[..., Any] | None,
    sleeper: Callable[[float], None],
    publication_capability: OutputPublicationCapability,
    attempt_sha256: str,
) -> dict[str, Any]:
    """Execute and publish while the caller retains the directory capability."""
    response = call_interactions(
        build_interaction_payload(clean_prompt, plan),
        endpoint=plan["api_endpoint"],
        api_key=api_key,
        timeout=(
            LARGE_IMAGE_TIMEOUT_SECONDS
            if plan["image_size"] in {"4K", "8K"}
            else PROVIDER_TIMEOUT_SECONDS
        ),
        max_attempts=1,
        opener=opener,
        sleeper=sleeper,
    )
    try:
        extracted = extract_interaction(response)
    except BaseException as exc:
        raise _provider_response_processing_error(
            exc,
            attempt_sha256=attempt_sha256,
        ) from exc
    publication_capability_error: BaseException | None = None
    try:
        _validate_output_publication_capability(
            publication_capability,
            plan["output_directory"],
        )
    except BaseException as exc:
        publication_capability_error = exc
    from cost_tracker import reconcile_generation_attempt, record_generation

    provider_output_count = (
        len(extracted["images"]) + extracted["unreadable_image_count"]
    )
    warnings = list(extracted["warnings"])
    planned_type = plan["output_mime_type"]
    other_types = {image["mime_type"] for image in extracted["images"]} - {planned_type}
    if other_types:
        warnings.append(
            f"The plan asked for {planned_type}, and Google returned "
            f"{', '.join(sorted(other_types))}. The picture was saved with its real "
            "type."
        )
    estimated_image_output_usd = round(
        float(plan["image_output_rate_usd"]) * provider_output_count,
        4,
    )
    batch = bool(plan.get("batch", False))
    provider_interaction_id = extracted.get("interaction_id")
    if not isinstance(provider_interaction_id, str):
        provider_interaction_id = None
    cost_log: dict[str, Any] | None = None
    cost_log_error: dict[str, Any] | None = None
    cost_recording_status = "unknown_requires_reconciliation"
    cost_log_recorded: bool | None = None
    unlogged_billable_attempt: bool | None = None
    try:
        cost_log = record_generation(
            model=plan["model"],
            resolution=plan["image_size"],
            count=provider_output_count,
            label=plan["label"],
            batch=batch,
            interaction_id=provider_interaction_id,
            attempt_sha256=attempt_sha256,
        )
        if (
            cost_log.get("status") != "recorded"
            or cost_log.get("logged") is not True
            or cost_log.get("attempt_sha256") != attempt_sha256
        ):
            raise BananaError(
                "cost_recording_unknown_requires_reconciliation",
                "The cost recorder returned an unverifiable outcome.",
                details={
                    "status": "unknown_requires_reconciliation",
                    "attempt_sha256": attempt_sha256,
                    "reason": "unexpected_cost_recorder_result",
                },
            )
        cost_recording_status = "recorded"
        cost_log_recorded = True
        unlogged_billable_attempt = False
    except BananaError as exc:
        if cost_log is not None:
            cost_log = None
        cost_log_error = exc.as_dict()
        observed_status = exc.details.get("status")
        if (
            exc.code == "cost_recording_not_recorded"
            and observed_status == "not_recorded"
        ):
            cost_recording_status = "not_recorded"
            cost_log_recorded = False
            unlogged_billable_attempt = True
        elif (
            exc.code == "cost_recording_unknown_requires_reconciliation"
            and observed_status == "unknown_requires_reconciliation"
        ):
            cost_recording_status = "unknown_requires_reconciliation"
    except Exception:
        cost_log_error = BananaError(
            "cost_recording_unknown_requires_reconciliation",
            "The provider succeeded, but cost recording requires reconciliation.",
            details={
                "status": "unknown_requires_reconciliation",
                "attempt_sha256": attempt_sha256,
            },
        ).as_dict()
    except BaseException as interruption:
        _raise_post_provider_cost_interrupt(
            interruption,
            reconcile_generation_attempt=reconcile_generation_attempt,
            model=plan["model"],
            resolution=plan["image_size"],
            count=provider_output_count,
            label=plan["label"],
            batch=batch,
            interaction_id=provider_interaction_id,
            attempt_sha256=attempt_sha256,
            estimated_image_output_usd=estimated_image_output_usd,
        )

    try:
        if publication_capability_error is not None:
            raise publication_capability_error
        artifacts = save_interaction(
            extracted,
            plan=plan,
            prompt=clean_prompt,
            destination=plan["output_directory"],
            label=plan["label"],
            record_prompt=plan["record_prompt"],
            publication_capability=publication_capability,
        )
    except BaseException as exc:
        if isinstance(exc, BananaError):
            code = exc.code
            message = exc.message
            retryable = exc.retryable
            http_status = exc.http_status
            details = dict(exc.details)
        else:
            code = "artifact_publication_failed_after_provider"
            message = (
                "The provider succeeded, but artifact publication failed unexpectedly."
            )
            retryable = False
            http_status = None
            details = {}
        details.update(
            {
                "provider_succeeded": True,
                "billable_attempt": True,
                "provider_attempt_count": 1,
                "provider_output_count": provider_output_count,
                "estimated_image_output_usd": estimated_image_output_usd,
                "estimate_is_invoice_cap": False,
                "attempt_sha256": attempt_sha256,
                "cost_recording_status": cost_recording_status,
                "cost_log_recorded": cost_log_recorded,
                "unlogged_billable_attempt": unlogged_billable_attempt,
            }
        )
        if cost_log is not None:
            details["cost_log"] = cost_log
        if cost_log_error is not None:
            details["cost_log_error"] = cost_log_error
        raise BananaError(
            code,
            message,
            retryable=retryable,
            http_status=http_status,
            details=details,
        ) from exc

    result = {
        "ok": True,
        "transport_ok": True,
        "visual_review_status": "needs_review",
        "plan": public_plan(plan),
        "artifacts": artifacts,
        "text": extracted.get("text", ""),
        "citations": extracted.get("citations", []),
        "search_suggestions": extracted.get("search_suggestions", []),
        "grounding_display_required": bool(
            plan.get("web_search") or plan.get("image_search")
        ),
        "usage": extracted.get("usage", {}),
        "image_contents": extracted["images"],
        "attempt_sha256": attempt_sha256,
        "cost_recording_status": cost_recording_status,
        "cost_log_recorded": cost_log_recorded,
        "unlogged_billable_attempt": unlogged_billable_attempt,
    }
    if warnings:
        result["warnings"] = warnings
    if plan.get("store") is True and extracted.get("interaction_id") is not None:
        result["interaction_id"] = extracted["interaction_id"]
    if cost_log is not None:
        result["cost_log"] = cost_log
    if cost_log_error is not None:
        result["cost_log_error"] = cost_log_error
    return result


def execute_image(
    *,
    operation: str,
    prompt: str,
    approve: Callable[[dict[str, Any]], str],
    model: str | None = None,
    aspect_ratio: str | None = None,
    image_size: str | None = None,
    reference_paths: Iterable[str | Path | dict[str, Any]] = (),
    video_url: str | None = None,
    previous_interaction_id: str | None = None,
    thinking_level: str | None = None,
    web_search: bool = False,
    image_search: bool = False,
    store: bool = False,
    mime_type: str = "image/jpeg",
    background: str = "auto",
    destination: str | Path | None = None,
    label: str = "image",
    record_prompt: bool = False,
    visual_brief: dict[str, Any] | None = None,
    api_key: str | None = None,
    opener: Callable[..., Any] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Ask `approve` for this exact plan, make one provider attempt, save the output.

    `approve` gets the plan after every check that can fail. It returns the id of
    the used approval, or raises, or exits; then nothing was sent.
    """
    plan = build_plan(
        operation=operation,
        prompt=prompt,
        model=model,
        aspect_ratio=aspect_ratio,
        image_size=image_size,
        reference_paths=reference_paths,
        video_url=video_url,
        previous_interaction_id=previous_interaction_id,
        thinking_level=thinking_level,
        web_search=web_search,
        image_search=image_search,
        store=store,
        mime_type=mime_type,
        background=background,
        destination=destination,
        label=label,
        record_prompt=record_prompt,
        visual_brief=visual_brief,
    )
    provider_key = api_key or api_key_from_env()
    publication_capability = acquire_output_publication(plan["output_directory"])
    try:
        approval_id = approve(plan)
        attempt_sha256 = provider_attempt_sha256(
            request_fingerprint=plan["request_fingerprint"],
            approval_id=approval_id,
        )
        return execute_validated_plan(
            plan=plan,
            prompt=prompt,
            api_key=provider_key,
            opener=opener,
            sleeper=sleeper,
            publication_capability=publication_capability,
            attempt_sha256=attempt_sha256,
        )
    finally:
        publication_capability.close()
