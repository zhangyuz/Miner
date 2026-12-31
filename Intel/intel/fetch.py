from __future__ import annotations

import time
from collections.abc import Iterator

import requests

TIMEOUT_S = 20.0
DEADLINE_S = 60.0
MAX_BODY_BYTES = 5_000_000
USER_AGENT = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/131.0 Safari/537.36')
_CHUNK_BYTES = 64 * 1024


def body_chunks(resp: requests.Response, deadline: float, max_bytes: int) -> Iterator[bytes]:
    """``iter_content`` would wait for a whole chunk without a look at the clock."""
    size = 0
    while chunk := resp.raw.read1(_CHUNK_BYTES, decode_content=True):
        size += len(chunk)
        if size > max_bytes:
            raise ValueError(f'response over {max_bytes} bytes')
        if time.monotonic() > deadline:
            raise TimeoutError('response not complete in time')
        yield chunk


def read_body(resp: requests.Response, deadline: float, max_bytes: int) -> bytes:
    return b''.join(body_chunks(resp, deadline, max_bytes))


def picture_type(body: bytes) -> str | None:
    if body.startswith(b'\xff\xd8\xff'):
        return 'jpeg'
    if body.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if body[:4] == b'RIFF' and body[8:12] == b'WEBP':
        return 'webp'
    return None


def fetch(url: str, max_bytes: int = MAX_BODY_BYTES) -> bytes:
    deadline = time.monotonic() + DEADLINE_S
    with requests.get(url, timeout=TIMEOUT_S, headers={'User-Agent': USER_AGENT}, stream=True) as resp:
        resp.raise_for_status()
        return read_body(resp, deadline, max_bytes)
