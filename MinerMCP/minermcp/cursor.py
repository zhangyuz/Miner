"""Signed, expiring pagination cursors and query fingerprints."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

CURSOR_VERSION = 1


class CursorError(Exception):
    """Malformed, tampered, expired or mismatched cursor."""


def canonical_json(value: Any) -> bytes:
    """Deterministic JSON (sorted keys, no whitespace). Inputs hold only strings,
    ints, bools, None, lists and dicts, for which this matches RFC 8785."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def fingerprint(query: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(query)).hexdigest()


def encode_cursor(payload: dict[str, Any], secret: bytes) -> str:
    body = _b64(canonical_json({"v": CURSOR_VERSION, **payload}))
    return f"{body}.{_b64(_sign(body, secret))}"


def decode_cursor(token: str, secret: bytes, now: float) -> dict[str, Any]:
    if not isinstance(token, str) or token.count(".") != 1 or len(token) > 4096:
        raise CursorError("cursor is malformed")
    body, signature = token.split(".")
    try:
        given = _unb64(signature)
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError) as error:
        raise CursorError("cursor is malformed") from error
    if not hmac.compare_digest(given, _sign(body, secret)):
        raise CursorError("cursor signature is invalid")
    if not isinstance(payload, dict) or payload.get("v") != CURSOR_VERSION:
        raise CursorError("cursor version is unsupported")
    if not isinstance(payload.get("exp"), (int, float)) or payload["exp"] < now:
        raise CursorError("cursor has expired")
    return payload


def _sign(body: str, secret: bytes) -> bytes:
    return hmac.new(secret, body.encode(), hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
