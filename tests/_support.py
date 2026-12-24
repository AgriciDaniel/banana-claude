from __future__ import annotations

import base64
import json
import os
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "banana" / "scripts"
GATE_RUNNER = ROOT / "tests" / "_gate_runner.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import approval_gate  # noqa: E402

# No test may reach the real ~/.banana, not even a thread that outlives its test.
_FALLBACK_HOME = tempfile.TemporaryDirectory()
os.environ["BANANA_HOME"] = _FALLBACK_HOME.name

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZrXcAAAAASUVORK5CYII="
)
PNG_1X1_B64 = base64.b64encode(PNG_1X1).decode("ascii")
JPEG_1X1 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=="
)
JPEG_1X1_B64 = base64.b64encode(JPEG_1X1).decode("ascii")


def png(width: int, height: int) -> bytes:
    """A real one-colour PNG of this size."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = zlib.compress(b"\0" * (height * (width + 1)))
    parts = chunk(b"IHDR", header), chunk(b"IDAT", pixels), chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + b"".join(parts)


def jpeg_header(
    width: int, height: int, orientation: int | None = None, *, order: str = "<"
) -> bytes:
    """The start of a JPEG, as a phone writes it: EXIF first, then the frame.

    `order` is "<" for EXIF with the byte order II and ">" for MM.
    """
    exif = b""
    if orientation:
        # Another field first, so that the reader has to look for the right one.
        entries = struct.pack(f"{order}HHIHH", 0x0100, 3, 1, 5, 0)
        entries += struct.pack(f"{order}HHIHH", 0x0112, 3, 1, orientation, 0)
        mark = b"II" if order == "<" else b"MM"
        tiff = mark + struct.pack(f"{order}HIH", 42, 8, 2) + entries + b"\0" * 4
        exif = b"\xff\xe1" + struct.pack(">H", len(tiff) + 8) + b"Exif\0\0" + tiff
    frame = struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\1\x11\0"
    return b"\xff\xd8" + exif + b"\xff\xc0" + frame + b"\xff\xd9"


class FakeResponse:
    def __init__(self, payload: dict[str, Any] | bytes) -> None:
        self.payload = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload).encode("utf-8")
        )

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        return self.payload if size < 0 else self.payload[:size]


def completed_response(
    *, count: int = 1, mime_type: str = "image/jpeg"
) -> dict[str, Any]:
    image_data = JPEG_1X1_B64 if mime_type == "image/jpeg" else PNG_1X1_B64
    return {
        "id": "interaction-test",
        "model": "gemini-3.1-flash-image",
        "status": "completed",
        "steps": [
            {
                "type": "google_search_result",
                "search_suggestions": "<div>Google Search suggestion</div>",
            },
            {
                "type": "model_output",
                "content": [
                    {
                        "type": "text",
                        "text": "Generated response text",
                        "annotations": [
                            {
                                "type": "url_citation",
                                "url": "https://example.test/source",
                            }
                        ],
                    },
                    *[
                        {"type": "image", "mime_type": mime_type, "data": image_data}
                        for _ in range(count)
                    ],
                ],
            },
        ],
        "usage": {"total_tokens": 42},
    }


def generate_content_response(
    *, count: int = 1, mime_type: str = "image/jpeg"
) -> dict[str, Any]:
    image_data = JPEG_1X1_B64 if mime_type == "image/jpeg" else PNG_1X1_B64
    return {
        "responseId": "response-test",
        "modelVersion": "gemini-3.1-flash-lite-image",
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "role": "model",
                    "parts": [
                        {"text": "Generated response text"},
                        *[
                            {"inlineData": {"mimeType": mime_type, "data": image_data}}
                            for _ in range(count)
                        ],
                    ],
                },
            }
        ],
        "usageMetadata": {"totalTokenCount": 42},
    }


@contextmanager
def temporary_banana_home() -> Iterator[Path]:
    previous_home = os.environ.get("BANANA_HOME")
    previous_output = os.environ.get("BANANA_OUTPUT_DIR")
    with tempfile.TemporaryDirectory() as directory:
        os.environ["BANANA_HOME"] = directory
        os.environ["BANANA_OUTPUT_DIR"] = str(Path(directory) / "output")
        try:
            yield Path(directory)
        finally:
            if previous_home is None:
                os.environ.pop("BANANA_HOME", None)
            else:
                os.environ["BANANA_HOME"] = previous_home
            if previous_output is None:
                os.environ.pop("BANANA_OUTPUT_DIR", None)
            else:
                os.environ["BANANA_OUTPUT_DIR"] = previous_output


@contextmanager
def private_gate(*, approved: bool = False) -> Iterator[Path]:
    """Keep gate plans in a temporary folder. `approved` stands for a person's yes."""
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        with mock.patch.object(approval_gate, "_home", lambda: home):
            if approved:
                with mock.patch.object(approval_gate, "has_ticket", lambda _id: True):
                    yield home
            else:
                yield home


def run_python(
    script: str,
    *arguments: str,
    env: dict[str, str] | None = None,
    approved: bool = False,
    python_flags: Iterable[str] = (),
) -> subprocess.CompletedProcess[str]:
    """Run a script. Its gate state is private unless `env` names a folder to share
    between calls with BANANA_TEST_GATE_HOME; the real state folder is never used."""
    process_env = os.environ.copy()
    process_env.pop("GEMINI_API_KEY", None)
    process_env.pop("GOOGLE_API_KEY", None)
    process_env.pop("GOOGLE_AI_API_KEY", None)
    if env:
        process_env.update(env)
    with tempfile.TemporaryDirectory() as directory:
        process_env.setdefault("BANANA_HOME", directory)
        if not env or "BANANA_TEST_GATE_HOME" not in env:
            process_env["BANANA_TEST_GATE_HOME"] = directory
        process_env["BANANA_TEST_APPROVED"] = "1" if approved else "0"
        if not env or "BANANA_OUTPUT_DIR" not in env:
            process_env["BANANA_OUTPUT_DIR"] = str(Path(directory) / "output")
        return subprocess.run(
            [
                *(sys.executable, *python_flags, str(GATE_RUNNER)),
                *(str(SCRIPTS / script), *arguments),
            ],
            cwd=ROOT,
            env=process_env,
            text=True,
            capture_output=True,
            check=False,
            timeout=20,
        )


# Only Linux can give a file that is held open a new name (linkat with
# AT_EMPTY_PATH). Everywhere else the scripts keep a checked private copy.
HELD_LINK_AVAILABLE = sys.platform.startswith("linux")


def check_intended_recovery(
    case: unittest.TestCase,
    recovery: dict[str, Any],
    *,
    original: bytes,
    relocated: Path,
    linked: bool,
) -> None:
    """Check the kept preset: the same file on Linux, else an exact private copy."""
    case.assertTrue(recovery["retained"])
    case.assertTrue(recovery["exact_reviewed_bytes"])
    case.assertTrue(recovery["path_binding_verified"])
    kept = Path(recovery["path"])
    case.assertEqual(kept.read_bytes(), original)
    kept_metadata = kept.stat()
    kept_identity = (kept_metadata.st_dev, kept_metadata.st_ino)
    case.assertEqual((recovery["device"], recovery["inode"]), kept_identity)
    relocated_metadata = relocated.stat()
    relocated_identity = (relocated_metadata.st_dev, relocated_metadata.st_ino)
    methods = [entry["method"] for entry in recovery["recovery_entries"]]
    if linked:
        case.assertEqual(recovery["method"], "held_inode_link")
        case.assertEqual(methods, ["held_inode_link"])
        case.assertEqual(kept_identity, relocated_identity)
        return
    case.assertEqual(recovery["method"], "exact_reviewed_bytes_copy")
    case.assertEqual(methods, ["exact_reviewed_bytes_copy"])
    case.assertEqual(
        recovery["held_inode_link_error"]["code"],
        "preset_migration_recovery_unavailable",
    )
    case.assertNotEqual(kept_identity, relocated_identity)
    case.assertEqual(kept_metadata.st_nlink, 1)
    case.assertEqual(stat.S_IMODE(kept_metadata.st_mode), 0o600)
