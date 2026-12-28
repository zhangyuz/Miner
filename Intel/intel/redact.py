from __future__ import annotations

import re

_URL_CHAR = r'''[^\s'"<>()]'''
_USERINFO = re.compile(r'''(https?://)[^\s/'"<>()@]+@''', re.IGNORECASE)
_QUERY = re.compile(rf'''(https?://[^\s'"<>()?#]+)[?#]{_URL_CHAR}*''', re.IGNORECASE)
REDACTED = '<redacted>'


def redact_urls(text: str) -> str:
    text = _QUERY.sub(rf'\1?{REDACTED}', text)
    return _USERINFO.sub(rf'\1{REDACTED}@', text)
