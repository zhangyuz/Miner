from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import urlsplit

import requests
from requests.utils import requote_uri

from intel.ingest._downloads import ASK_AGAIN, Refused

ROBOT = 'NewsArchiveBot'


def _comparable(path: str) -> str:
    return re.sub('%..', lambda octet: octet[0].upper(), requote_uri(path))


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith('$')
    start, *parts = pattern.removesuffix('$').split('*')
    if not path.startswith(start):
        return False
    at = len(start)
    if not parts:
        return at == len(path) or not anchored
    *parts, last = parts
    for part in parts:
        found = path.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    return path.endswith(last, at) if anchored else path.find(last, at) >= 0


class Rules:
    """RFC 9309 for this robot. The parser of Python 3.12 knows no ``*`` and takes the first rule, not the longest."""

    def __init__(self, text: str):
        groups: dict[str, list[tuple[str, bool]]] = {}
        names: set[str] = set()
        naming = False
        for line in text.removeprefix('\ufeff').splitlines():
            field, value = (*re.split(r'\s*:\s*|\s+', line.partition('#')[0].strip(), maxsplit=1), '')[:2]
            field = field.lower()
            if field == 'user-agent':
                names = names if naming else set()
                naming = True
                name = value.partition('/')[0].lower()
                if name in (ROBOT.lower(), '*'):
                    names.add(name)
                    groups.setdefault(name, [])
            elif field not in ('', 'sitemap'):
                naming = False
                if value and field in ('allow', 'disallow'):
                    for name in names:
                        groups[name].append((_comparable(value), field == 'allow'))
        self._rules = groups.get(ROBOT.lower(), groups.get('*', []))

    def allow(self, url: str) -> bool:
        parts = urlsplit(url)
        path = _comparable((parts.path or '/') + (f'?{parts.query}' if parts.query else ''))
        return max(((len(pattern), allow) for pattern, allow in self._rules if _matches(pattern, path)),
                   default=(0, True))[1]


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
