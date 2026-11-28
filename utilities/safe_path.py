# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Pure path validation helpers.

This module must stay free of GTK imports so the rules can be tested
without a display.
"""

from pathlib import Path
from urllib.parse import unquote

# A file name may not contain a path separator or a NUL byte
FORBIDDEN_NAME_CHARS = ("/", "\x00")

# Longest name most Linux filesystems accept, in bytes
MAX_NAME_BYTES = 255


def is_safe_file_name(name: object) -> bool:
    """
    True when `name` is a single, self-contained file name.

    It rejects empty names, the `.` and `..` entries, anything containing
    a separator or NUL byte, and names longer than the filesystem limit.
    """
    if not isinstance(name, str):
        return False

    stripped = name.strip()

    if not stripped or stripped in (".", ".."):
        return False

    if any(char in stripped for char in FORBIDDEN_NAME_CHARS):
        return False

    if len(stripped.encode("utf-8", errors="replace")) > MAX_NAME_BYTES:
        return False

    return Path(stripped).name == stripped


def safe_child(base: Path, name: object) -> Path | None:
    """
    Join `name` onto `base`, or return None when `name` is not a safe name.

    The result never escapes `base` because a safe name cannot contain a
    separator.
    """
    if not is_safe_file_name(name):
        return None

    return Path(base) / str(name).strip()


def sanitize_download_name(raw: object, fallback: str = "") -> str | None:
    """
    Reduce a server-provided name to a safe file name.

    Servers answer with things like `filename="../../.bashrc"` or
    `filename*=UTF-8''%2e%2e%2fx`. Only the last path component is kept,
    quotes are stripped, and an unusable answer falls back to `fallback`.
    """
    if not isinstance(raw, str):
        raw = ""

    candidate = raw.strip().strip("'\"")

    # Strip an RFC 5987 form such as UTF-8''name
    if "''" in candidate:
        candidate = candidate.split("''", 1)[1]

    # Percent-encoded separators must be decoded before they are judged
    candidate = unquote(candidate)

    candidate = candidate.replace("\\", "/").split("/")[-1].strip()

    if is_safe_file_name(candidate):
        return candidate

    if is_safe_file_name(fallback):
        return str(fallback).strip()

    return None
