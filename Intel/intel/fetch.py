from __future__ import annotations

import time

import requests

TIMEOUT_S = 20.0
DEADLINE_S = 60.0
MAX_BODY_BYTES = 5_000_000
USER_AGENT = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/131.0 Safari/537.36')
_CHUNK_BYTES = 64 * 1024


def read_body(resp: requests.Response, deadline: float, max_bytes: int) -> bytes:
    """``iter_content`` would wait for a whole chunk without a look at the clock."""
    body = b''
    while chunk := resp.raw.read1(_CHUNK_BYTES, decode_content=True):
        body += chunk
        if len(body) > max_bytes:
            raise ValueError(f'response over {max_bytes} bytes')
        if time.monotonic() > deadline:
            raise TimeoutError('response not complete in time')
    return body


def fetch(url: str, max_bytes: int = MAX_BODY_BYTES) -> bytes:
    deadline = time.monotonic() + DEADLINE_S
    with requests.get(url, timeout=TIMEOUT_S, headers={'User-Agent': USER_AGENT}, stream=True) as resp:
        resp.raise_for_status()
        return read_body(resp, deadline, max_bytes)
