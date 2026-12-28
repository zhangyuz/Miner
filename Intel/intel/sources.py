"""Intel sources: X lists and accounts, YouTube channels, RSS feeds (``intel_source``).

Functions take ``db`` explicitly and write only through ``intel.store``. The CLI
(``python -m intel.sources --help``) connects through Detonator's connection helper; the
environment (``RUNTIME_ENV``, ``MONGO_*``) decides the database, printed to stderr first.

Production use: ``docker exec miner-intel python -m intel.sources <command>``. Outside PROD the
CLI refuses port 27017 (on the host that is the production server) unless ``MONGO_HOST`` or
``MONGO_PORT`` is set explicitly, e.g. ``MONGO_PORT=27028 MONGO_DB=scratch`` for a test server.

Adding a source that exists updates its name/url/languages only; seeding never touches a stored
source. The user's ``enabled``/``flash``/``weight``/``fetch_minutes``/``stale_hours`` choices change only through the
setters.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Callable, Sequence

import requests
from pymongo.database import Database

from intel.config import DEFAULTS, IntelSettings, load_settings
from intel.config.defaults import NewsCfg
from intel.contracts import Source, SourceKind, utcnow
from intel.store import ensure_indexes, find, get, insert_new, intel_db, set_fields

_PREFIX = {SourceKind.X_LIST: 'xlist', SourceKind.X_ACCOUNT: 'x', SourceKind.YOUTUBE: 'yt',
           SourceKind.RSS: 'rss'}
_IDENT = {
    SourceKind.X_LIST: (re.compile(r'\d{1,25}'), 'a numeric X list id'),
    SourceKind.X_ACCOUNT: (re.compile(r'[a-z0-9_]{1,15}'), 'an X handle (1-15 letters, digits, _)'),
    SourceKind.YOUTUBE: (re.compile(r'UC[A-Za-z0-9_-]{22}'), 'a YouTube channel id (UC + 22 chars)'),
    SourceKind.RSS: (re.compile(r'[a-z0-9_-]{1,64}'), 'a slug of [a-z0-9_-]'),
}
_CANONICAL = re.compile(
    r'<link[^>]*rel="canonical"[^>]*href="[^"]*/channel/(UC[A-Za-z0-9_-]{22})"')


def _kind(kind: SourceKind | str) -> SourceKind:
    try:
        value = SourceKind(kind)
    except ValueError as exc:
        raise ValueError(f'unknown source kind {kind!r}') from exc
    if value not in _PREFIX:
        raise ValueError(f'{value} sources are not managed here')
    return value


def _normalize(kind: SourceKind, ident: str) -> str:
    ident = ident.strip()
    if kind == SourceKind.X_ACCOUNT:
        ident = ident.lstrip('@').lower()
    pattern, what = _IDENT[kind]
    if not pattern.fullmatch(ident):
        raise ValueError(f'{ident!r} is not {what}')
    return ident


def source_key(kind: SourceKind | str, ident: str) -> str:
    """The contract key for a source (``xlist:``, ``x:``, ``yt:``, ``rss:``), validated."""
    value = _kind(kind)
    return f'{_PREFIX[value]}:{_normalize(value, ident)}'


def add_source(db: Database, kind: SourceKind | str, ident: str, *, name: str = '', url: str = '',
               flash: bool | None = None, languages: list[str] | None = None,
               settings: IntelSettings = DEFAULTS) -> Source:
    """Create the source, or update name/url/languages of a stored one (never its flags)."""
    value = _kind(kind)
    key = source_key(value, ident)
    if value == SourceKind.RSS and url and not url.startswith(('http://', 'https://')):
        raise ValueError(f'rss url must be http(s): {url!r}')
    if get(db, Source, key=key) is None:
        if value == SourceKind.RSS and not url:
            raise ValueError('an rss source needs a url')
        if flash is None:
            flash = settings.news.rss_flash_default if value == SourceKind.RSS else False
        insert_new(db, [Source(key=key, kind=value, name=name or ident.strip(), url=url,
                               flash=flash, languages=languages or [], added_at=utcnow())])
    else:
        changes = {k: v for k, v in (('name', name), ('url', url), ('languages', languages)) if v}
        if changes:
            set_fields(db, Source, {'key': key}, **changes)
    return get(db, Source, key=key)


def set_enabled(db: Database, key: str, enabled: bool) -> bool:
    return set_fields(db, Source, {'key': key}, enabled=enabled)


def set_flash(db: Database, key: str, flash: bool) -> bool:
    return set_fields(db, Source, {'key': key}, flash=flash)


def set_weight(db: Database, key: str, weight: float) -> bool:
    """Source weight in [0, 5]; ValueError outside it."""
    return set_fields(db, Source, {'key': key}, weight=weight)


def _require_feed(key: str) -> None:
    if not key.startswith(f'{_PREFIX[SourceKind.RSS]}:'):
        raise ValueError(f'{key} is not an RSS feed')


def set_fetch_minutes(db: Database, key: str, minutes: int | None) -> bool:
    """How often a feed is asked, at most (1 to 1440 minutes); None: in every news round."""
    _require_feed(key)
    return set_fields(db, Source, {'key': key}, fetch_minutes=minutes)


def set_stale_hours(db: Database, key: str, hours: int | None) -> bool:
    """How long a feed may go without a newer entry; None: ``news.stale_feed_hours``."""
    _require_feed(key)
    return set_fields(db, Source, {'key': key}, stale_hours=hours)


def list_sources(db: Database, kind: SourceKind | str | None = None) -> list[Source]:
    flt = {} if kind is None else {'kind': SourceKind(kind).value}
    return find(db, Source, flt, sort=[('key', 1)])


def channel_id_of(source: Source) -> str:
    """The channel of a YouTube source."""
    return source.key.removeprefix('yt:')


def enabled_sources(db: Database, kind: SourceKind | str) -> list[Source]:
    """Enabled sources of one kind, oldest first (what each collector iterates)."""
    return find(db, Source, {'kind': SourceKind(kind).value, 'enabled': True},
                sort=[('added_at', 1), ('key', 1)])


def seed_defaults(db: Database, settings: IntelSettings) -> list[str]:
    """Insert the default RSS feeds that are not stored yet. Returns the keys inserted."""
    now = utcnow()
    missing = [Source(key=source_key(SourceKind.RSS, slug), kind=SourceKind.RSS, added_at=now, **feed.model_dump())
               for slug, feed in settings.news.default_feeds.items()
               if get(db, Source, key=f'rss:{slug}') is None]
    insert_new(db, missing)
    return [s.key for s in missing]


def parse_channel_id(html: str) -> str | None:
    match = _CANONICAL.search(html)
    return match.group(1) if match else None


def resolve_youtube_channel(handle: str, cfg: NewsCfg, get: Callable = requests.get) -> str:
    """Channel id of ``@handle`` from the channel page's canonical link (one HTTP request)."""
    resp = get(cfg.youtube_handle_url.format(handle.strip().lstrip('@')), timeout=cfg.timeout_s,
               headers={'User-Agent': cfg.user_agent})
    resp.raise_for_status()
    channel_id = parse_channel_id(resp.text)
    if channel_id is None:
        raise ValueError(f'no channel id found for {handle!r}')
    return channel_id


def _number_or_default(text: str) -> int | None:
    return None if text == 'default' else int(text)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='python -m intel.sources', description=__doc__.split('\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list', help='list sources').add_argument('--kind', choices=[k.value for k in _PREFIX])
    sub.add_parser('seed', help='add the default RSS feeds that are missing')
    a = sub.add_parser('add-rss', help='add an RSS feed')
    a.add_argument('slug')
    a.add_argument('url')
    a.add_argument('--name', default='')
    a.add_argument('--flash', action='store_true', help='a 快讯源')
    a = sub.add_parser('add-xlist', help='add an X list by numeric id')
    a.add_argument('ident')
    a.add_argument('--name', default='')
    a = sub.add_parser('add-x', help='add an X account')
    a.add_argument('ident')
    a.add_argument('--name', default='')
    a.add_argument('--flash', action='store_true', help='a 快讯源')
    a = sub.add_parser('add-youtube', help='add a YouTube channel (UC... id or @handle)')
    a.add_argument('ident')
    a.add_argument('--name', default='')
    a.add_argument('--lang', default='', help='comma-separated transcript languages, preferred first')
    for cmd in ('enable', 'disable', 'flash', 'unflash'):
        sub.add_parser(cmd).add_argument('key')
    for cmd, what in (('fetch-every', 'ask a feed at most every so many minutes'),
                      ('stale-after', 'count a feed as failed after so many hours without a newer entry')):
        a = sub.add_parser(cmd, help=f'{what}, or "default"')
        a.add_argument('key')
        a.add_argument('number', type=_number_or_default)
    a = sub.add_parser('weight', help='set a source weight (0-5)')
    a.add_argument('key')
    a.add_argument('weight', type=float)
    return p


def _print_sources(rows: Sequence[Source]) -> None:
    for s in rows:
        flags = ('on ' if s.enabled else 'off') + (' flash' if s.flash else '      ')
        own = ''.join((f' every {s.fetch_minutes} min' if s.fetch_minutes else '',
                       f' stale after {s.stale_hours} h' if s.stale_hours else ''))
        print(f'{s.key:<40} {s.kind:<9} {flags} w={s.weight:<4g}{own} {s.name}  {s.url}')
    print(f'{len(rows)} source(s)')


def _run(args: argparse.Namespace, db: Database, settings: IntelSettings) -> int:
    added = None
    match args.cmd:
        case 'list':
            _print_sources(list_sources(db, args.kind))
        case 'seed':
            keys = seed_defaults(db, settings)
            print(f'seeded {len(keys)} feed(s): {", ".join(keys) or "-"}')
        case 'add-rss':
            added = add_source(db, SourceKind.RSS, args.slug, name=args.name, url=args.url,
                               flash=True if args.flash else None, settings=settings)
        case 'add-xlist':
            added = add_source(db, SourceKind.X_LIST, args.ident, name=args.name)
        case 'add-x':
            added = add_source(db, SourceKind.X_ACCOUNT, args.ident, name=args.name,
                               flash=args.flash)
        case 'add-youtube':
            ident, name = args.ident, args.name
            if ident.startswith('@'):
                handle = ident
                ident = resolve_youtube_channel(handle, settings.news)
                if not name and get(db, Source, key=source_key(SourceKind.YOUTUBE, ident)) is None:
                    name = handle
            langs = [x.strip() for x in args.lang.split(',') if x.strip()]
            added = add_source(db, SourceKind.YOUTUBE, ident, name=name, languages=langs)
        case 'enable' | 'disable' | 'flash' | 'unflash' | 'weight' | 'fetch-every' | 'stale-after':
            setter = {'enable': lambda k: set_enabled(db, k, True),
                      'disable': lambda k: set_enabled(db, k, False),
                      'flash': lambda k: set_flash(db, k, True),
                      'unflash': lambda k: set_flash(db, k, False),
                      'fetch-every': lambda k: set_fetch_minutes(db, k, args.number),
                      'stale-after': lambda k: set_stale_hours(db, k, args.number),
                      'weight': lambda k: set_weight(db, k, args.weight)}[args.cmd]
            if not setter(args.key):
                print(f'no source {args.key!r}', file=sys.stderr)
                return 1
            print(f'{args.cmd} {args.key}: ok')
    if added is not None:
        _print_sources([added])
    return 0


def _connect(write: bool) -> tuple[Database, IntelSettings]:
    """Connect where the environment says, after naming the target and refusing a DEV/TEST run
    that would land on port 27017 by default. Indexes are created only for writing commands.
    ``detonator`` is imported here: it is heavy and only the CLI needs it."""
    import detonator
    name, host, port = detonator.resolve_mongo_connection()
    print(f'intel sources: database {name}@{host}:{port}', file=sys.stderr)
    explicit = 'MONGO_HOST' in os.environ or 'MONGO_PORT' in os.environ
    if os.environ.get('RUNTIME_ENV', 'DEV') != 'PROD' and port == 27017 and not explicit:
        raise ValueError('refusing port 27017 outside RUNTIME_ENV=PROD (production server); '
                         'use docker exec miner-intel ..., or set MONGO_HOST/MONGO_PORT')
    detonator.make_db_connection()
    db = intel_db()
    if write:
        ensure_indexes(db)
    return db, load_settings(db)


def main(argv: Sequence[str] | None = None, db: Database | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if db is None:
            db, settings = _connect(write=args.cmd != 'list')
        else:
            settings = load_settings(db)
        return _run(args, db, settings)
    except (ValueError, requests.RequestException) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
