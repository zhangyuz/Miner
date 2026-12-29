from __future__ import annotations

import re
from collections.abc import Callable
from typing import NamedTuple
from urllib.parse import unquote_to_bytes, urlsplit

import requests

from intel.ingest._downloads import ASK_AGAIN, Refused

ROBOT = 'NewsArchiveBot'


class _Rule(NamedTuple):
    octets: int
    allows: bool
    start: bytes
    parts: list[bytes]
    anchored: bool

    @classmethod
    def read(cls, pattern: str, allows: bool) -> _Rule:
        """Cut at the wildcards before it is decoded: ``%2A`` is a star in the address."""
        anchored = pattern.endswith('$')
        start, *parts = map(unquote_to_bytes, pattern.removesuffix('$').split('*'))
        return cls(len(b'*'.join([start, *parts])) + anchored, allows, start, parts, anchored)

    def matches(self, path: bytes) -> bool:
        if not path.startswith(self.start):
            return False
        at = len(self.start)
        if not self.parts:
            return at == len(path) or not self.anchored
        *parts, last = self.parts
        for part in parts:
            found = path.find(part, at)
            if found < 0:
                return False
            at = found + len(part)
        return path.endswith(last, at) if self.anchored else path.find(last, at) >= 0


class Rules:
    """RFC 9309 for this robot. The parser of Python 3.12 knows no ``*`` and takes the first rule, not the longest."""

    def __init__(self, text: str):
        groups: dict[str, list[_Rule]] = {}
        names: set[str] = set()
        naming = False
        for line in text.removeprefix('\ufeff').splitlines():
            field, value = (*re.split(r'\s*:\s*|\s+', line.partition('#')[0].strip(), maxsplit=1), '')[:2]
            field = field.lower()
            if field == 'user-agent':
                names = names if naming else set()
                naming = True
                name = re.split(r'[\s/]', value, maxsplit=1)[0].lower()
                if name in (ROBOT.lower(), '*'):
                    names.add(name)
                    groups.setdefault(name, [])
            elif field in ('allow', 'disallow'):
                naming = False
                for name in names if value else ():
                    groups[name].append(_Rule.read(value, field == 'allow'))
        self._rules = groups.get(ROBOT.lower(), groups.get('*', []))

    def allow(self, url: str) -> bool:
        parts = urlsplit(url)
        path = unquote_to_bytes((parts.path or '/') + (f'?{parts.query}' if parts.query else ''))
        return max((rule[:2] for rule in self._rules if rule.matches(path)), default=(0, True))[1]


class Robots:
    def __init__(self, read: Callable[[str], bytes]):
        self._read = read
        self._rules: dict[str, Rules] = {}

    def check(self, url: str) -> None:
        parts = urlsplit(url)
        site = f'{parts.scheme}://{parts.netloc}'
        if site not in self._rules:
            self._rules[site] = Rules(self._text(f'{site}/robots.txt'))
        if not self._rules[site].allow(url):
            raise Refused('robots.txt')

    def _text(self, url: str) -> str:
        try:
            return self._read(url).decode('utf-8', 'replace')
        except requests.HTTPError as exc:
            if exc.response.status_code >= 500 or exc.response.status_code in ASK_AGAIN:
                raise
            return ''
