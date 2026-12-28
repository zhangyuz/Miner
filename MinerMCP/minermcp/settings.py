"""Runtime settings from environment variables (validated at startup)."""

from __future__ import annotations

import base64
import binascii
import os
from dataclasses import dataclass, field
from typing import Mapping

INTEL_TOOLS = ("intel_search", "intel_themes", "intel_theme", "intel_ticker", "intel_calls")
DEFAULT_ALLOWED_HOSTS = ("miner-mcp:8000", "localhost:*", "127.0.0.1:*")


@dataclass(frozen=True)
class RateLimit:
    per_minute: float
    burst: int


@dataclass(frozen=True)
class Settings:
    cursor_secret: bytes = field(repr=False)
    auth_token: str = field(repr=False)
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    allowed_origins: tuple[str, ...] = ()
    request_timeout_s: float = 120.0
    max_result_bytes: int = 4 * 1024 * 1024 - 64 * 1024  # leave room for the envelope
    cursor_ttl_s: int = 3600
    concurrency: int = 2
    client_limits: Mapping[str, RateLimit] = field(default_factory=lambda: {
        "get_index_constituents": RateLimit(120, 20),
        "get_market_data": RateLimit(60, 10),
        "get_capabilities": RateLimit(120, 20),
        **{tool: RateLimit(60, 10) for tool in INTEL_TOOLS},
    })
    global_limits: Mapping[str, RateLimit] = field(default_factory=lambda: {
        "get_index_constituents": RateLimit(600, 100),
        "get_market_data": RateLimit(240, 40),
        "get_capabilities": RateLimit(600, 100),
        **{tool: RateLimit(240, 40) for tool in INTEL_TOOLS},
    })

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        token = env.get("MCP_AUTH_TOKEN", "")
        if len(token) < 32:
            raise ValueError("MCP_AUTH_TOKEN must be set (at least 32 characters)")
        return cls(
            cursor_secret=decode_secret(env.get("MCP_CURSOR_HMAC_SECRET", "")),
            auth_token=token,
            allowed_hosts=_split(env.get("MCP_ALLOWED_HOSTS")) or DEFAULT_ALLOWED_HOSTS,
            allowed_origins=_split(env.get("MCP_ALLOWED_ORIGINS")),
        )


def decode_secret(value: str) -> bytes:
    """MCP_CURSOR_HMAC_SECRET: unpadded base64url of exactly 32 random bytes."""
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError) as error:
        raise ValueError("MCP_CURSOR_HMAC_SECRET is not base64url") from error
    if len(raw) != 32:
        raise ValueError("MCP_CURSOR_HMAC_SECRET must decode to 32 bytes")
    return raw


def _split(value: str | None) -> tuple[str, ...]:
    return tuple(part.strip() for part in (value or "").split(",") if part.strip())
