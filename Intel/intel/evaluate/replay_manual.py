"""Replay themes whose GDELT answer the owner saves by hand from a browser (GDELT refuses our requests).

``manual_urls`` gives the one URL to open for each theme that the disk cache lacks; the answer is saved as
``<theme key>.json``. ``import_manual`` checks each saved file and passes it through ``GdeltClient``, so it lands in
the same cache, under the same key, as a downloaded one. Nothing here sends a request.
"""
from __future__ import annotations

import json
import urllib.parse
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from intel.config.defaults import IntelSettings
from intel.evaluate.replay_data import Fetched, ReplayPlan, ReplayTheme, fetch_points, settings_with_cache
from intel.evaluate.replay_nodes import Reply
from intel.ingest.gdelt import (GdeltClient, GdeltError, RateLimiter, Resolution, VolumePoint, gdelt_time,
                                is_rate_limited, parse_timeline)

MAX_EDGE_GAP = timedelta(days=14)


class FileRefused(ValueError):
    """The saved file is not GDELT's answer to this theme's URL."""


class NotSaved(Exception):
    """The cache lacks this answer and no file was saved for it; ``url`` gives it."""

    def __init__(self, url: str):
        super().__init__(url)
        self.url = url


def _checked(text: str, params: dict) -> str:
    """``text`` when it answers the request ``params``: its query, daily rows, and its whole window up to
    ``MAX_EDGE_GAP`` at either end (GDELT has gaps of its own)."""
    if is_rate_limited(200, text):
        raise FileRefused("GDELT's rate limit notice, not data; open the URL again later")
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise FileRefused('not the JSON GDELT sends; save the page again')
    if (body.get('query_details') or {}).get('title') != params['query']:
        raise FileRefused('the answer to another query')
    days = [day for day, _, _ in parse_timeline(body, Resolution.DAY)]
    if not days:
        raise FileRefused('GDELT gave no days')
    first, last = gdelt_time(params['startdatetime']), gdelt_time(params['enddatetime'])
    if min(days) < first or max(days) > last or \
            min(days) > first + MAX_EDGE_GAP or max(days) + MAX_EDGE_GAP + timedelta(days=1) <= last:
        raise FileRefused(f'covers {min(days):%Y-%m-%d} to {max(days):%Y-%m-%d}, not {first:%Y-%m-%d} to '
                          f'{last:%Y-%m-%d}')
    return text


class _SavedAnswer:
    """The ``GdeltClient`` session that answers from one file."""

    def __init__(self, path: Path | None):
        self._path = path

    def get(self, url: str, *, params: dict, **_) -> Reply:
        if self._path is None or not self._path.exists():
            raise NotSaved(f'{url}?{urllib.parse.urlencode(params)}')
        return Reply(200, _checked(self._path.read_text(encoding='utf-8-sig', errors='replace'), params))


def manual_settings(plan: ReplayPlan, cache: Path | str) -> IntelSettings:
    """One request spans the whole plan, so each theme is one URL and one file."""
    return settings_with_cache(str(cache), window_days=(plan.end - plan.fetch_start).days)


def _points(theme: ReplayTheme, plan: ReplayPlan, settings: IntelSettings, path: Path | None) -> list[VolumePoint]:
    client = GdeltClient(settings, session=_SavedAnswer(path), limiter=RateLimiter())
    return fetch_points(client, theme, plan, settings)


def manual_urls(plan: ReplayPlan, cache: Path | str) -> dict[str, str]:
    """Theme key → the URL to open, for every theme that is not in the cache."""
    settings, urls = manual_settings(plan, cache), {}
    for theme in plan.themes:
        try:
            _points(theme, plan, settings, None)
        except NotSaved as exc:
            urls[theme.key] = exc.url
    return urls


@dataclass
class Imported:
    """``fetched``: the points of every cached theme, those from before included; ``refused``: file name without
    ``.json`` → why it was not used."""
    fetched: Fetched = field(default_factory=Fetched)
    refused: dict[str, str] = field(default_factory=dict)


def import_manual(plan: ReplayPlan, saved: Path | str, cache: Path | str) -> Imported:
    """Put every good ``<saved>/<theme key>.json`` into the cache. A cached theme does not read its file again."""
    settings, out = manual_settings(plan, cache), Imported()
    for theme in plan.themes:
        try:
            out.fetched.points[theme.key] = _points(theme, plan, settings, Path(saved) / f'{theme.key}.json')
            continue
        except NotSaved:
            pass
        except (FileRefused, GdeltError) as exc:
            out.refused[theme.key] = str(exc)
        out.fetched.missing.append(theme.key)
    known = {theme.key for theme in plan.themes}
    for path in sorted(Path(saved).glob('*.json')):
        if path.stem not in known:
            out.refused[path.stem] = 'no such theme in the plan'
    return out
