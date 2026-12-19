"""Canonical JSON, hashing and fixed-width UTC timestamps."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any


def canonical_json(obj: Any) -> bytes:
    """UTF-8 JSON with sorted keys and no whitespace. NaN and Infinity are refused."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest(obj: Any) -> str:
    return "sha256:" + sha256_hex(canonical_json(obj))


def utc_iso(ts: float, millis: bool = False) -> str:
    """Fixed-width UTC: 2026-12-17T10:04:00Z, or with milliseconds 2026-12-17T10:04:00.123Z."""
    dt = datetime.fromtimestamp(ts, tz=UTC)
    if millis:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: str) -> float:
    if not isinstance(text, str) or not text.endswith("Z"):
        raise ValueError("timestamp must be UTC with a Z suffix")
    fmt = "%Y-%m-%dT%H:%M:%S.%fZ" if "." in text else "%Y-%m-%dT%H:%M:%SZ"
    return datetime.strptime(text, fmt).replace(tzinfo=UTC).timestamp()


def slot_for(ts: float, period_s: int) -> int:
    """Start of the scheduled slot (epoch seconds) that contains ``ts``."""
    return int(ts // period_s) * period_s
