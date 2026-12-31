from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, get_args

import requests
from pymongo.database import Database

from intel.contracts import Desk, Item, ItemKind, Source, SourceKind, XAuthor, utcnow
from intel.feeds import DEFAULT_FEEDS
from intel.fetch import fetch
from intel.store import connect_for_command, find, get, insert_new, set_fields

_PREFIX = {SourceKind.X_LIST: 'xlist', SourceKind.X_ACCOUNT: 'x', SourceKind.YOUTUBE: 'yt',
           SourceKind.RSS: 'rss'}
_IDENT = {
    SourceKind.X_LIST: (re.compile(r'\d{1,25}'), 'a numeric X list id'),
    SourceKind.X_ACCOUNT: (re.compile(r'[a-z0-9_]{1,15}'), 'an X handle (1-15 letters, digits, _)'),
    SourceKind.YOUTUBE: (re.compile(r'UC[A-Za-z0-9_-]{22}'), 'a YouTube channel id (UC + 22 chars)'),
    SourceKind.RSS: (re.compile(r'[a-z0-9_-]{1,64}'), 'a slug of [a-z0-9_-]'),
}
NAMELESS = 'X 用户'
_PUBLISHERS = {
    'bloomberg': ('bloomberg.com', 'business', 'markets', 'bloomberglive'),
    'reuters': ('reuters.com', 'reutersbiz'),
    'wsj': ('wsj.com', 'wsjmarkets', 'chinesewsj'),
    'cnbc': ('cnbc.com', 'cnbcnow'),
    'marketwatch': ('marketwatch.com',),
    'ft': ('ft.com', 'financialtimes', 'ftchina', 'ftchinese'),
    'nytimes': ('nytimes.com', 'nytchinese'),
    'federalreserve': ('federalreserve.gov',),
    'whitehouse': ('whitehouse.gov',),
    'secgov': ('sec.gov',),
    'us_fda': ('fda.gov',),
    'ustraderep': ('ustr.gov',),
    'bea_news': ('bea.gov',),
}
PUBLISHER_OF = {account: publisher for publisher, accounts in _PUBLISHERS.items() for account in accounts}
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
    value = _kind(kind)
    return f'{_PREFIX[value]}:{_normalize(value, ident)}'


def add_source(db: Database, kind: SourceKind | str, ident: str, *, name: str = '', url: str = '',
               languages: list[str] | None = None, podcast_url: str | None = None) -> Source:
    value = _kind(kind)
    key = source_key(value, ident)
    for address in filter(None, (url, podcast_url)):
        if not address.startswith(('http://', 'https://')):
            raise ValueError(f'an address must be http(s): {address!r}')
    if get(db, Source, key=key) is None:
        if value == SourceKind.RSS and not url:
            raise ValueError('an rss source needs a url')
        insert_new(db, [Source(key=key, kind=value, name=name or ident.strip(), url=url, languages=languages or [],
                               podcast_url=podcast_url or '', added_at=utcnow())])
    else:
        changes = {k: v for k, v in (('name', name), ('url', url), ('languages', languages)) if v}
        if podcast_url is not None:
            changes['podcast_url'] = podcast_url
        if changes:
            set_fields(db, Source, {'key': key}, **changes)
    return get(db, Source, key=key)


def author_names(db: Database, items: Iterable[Item]) -> dict[str, str]:
    items = list(items)
    handles = sorted({i.author.lower() for i in items if i.kind == ItemKind.TWEET})
    people = {a.username: a.display_name for a in find(db, XAuthor, {'username': {'$in': handles}})}
    outlets = {s.key: s.name for s in find(db, Source, {'kind': SourceKind.RSS.value})}
    return {i.item_id: people.get(i.author.lower()) or NAMELESS if i.kind == ItemKind.TWEET
            else outlets.get(i.source_key) or i.author or i.source_key.split(':', 1)[1] for i in items}


def set_enabled(db: Database, key: str, enabled: bool) -> bool:
    return set_fields(db, Source, {'key': key}, enabled=enabled)


def set_weight(db: Database, key: str, weight: float) -> bool:
    return set_fields(db, Source, {'key': key}, weight=weight)


def set_desk(db: Database, key: str, desk: Desk) -> bool:
    if not key.startswith(f'{_PREFIX[SourceKind.X_LIST]}:'):
        raise ValueError(f'{key} is not an X list')
    return set_fields(db, Source, {'key': key}, desk=desk)


def desks_of_lists(db: Database) -> dict[str, Desk]:
    """The posts of a list of views stay views after the list is turned off."""
    lists = find(db, Source, {'kind': SourceKind.X_LIST})
    return {s.key.split(':')[1]: s.desk for s in lists if s.enabled or s.desk != 'news'}


def desk_of(item: Item, desks: Mapping[str, Desk]) -> Desk:
    """A post that is in a list of news and in one of views is news."""
    found = {desks[ident] for ident in item.list_ids if ident in desks}
    return 'news' if not found or 'news' in found else min(found)


def news_only(db: Database) -> dict[str, Any]:
    desks = desks_of_lists(db)
    news = [ident for ident, desk in desks.items() if desk == 'news']
    return {'$or': [{'list_ids': {'$nin': [*desks]}}, {'list_ids': {'$in': news}}]}


def _require_feed(key: str) -> None:
    if not key.startswith(f'{_PREFIX[SourceKind.RSS]}:'):
        raise ValueError(f'{key} is not an RSS feed')


def set_fetch_minutes(db: Database, key: str, minutes: int | None) -> bool:
    _require_feed(key)
    return set_fields(db, Source, {'key': key}, fetch_minutes=minutes)


def set_stale_hours(db: Database, key: str, hours: int | None) -> bool:
    _require_feed(key)
    return set_fields(db, Source, {'key': key}, stale_hours=hours)


def list_sources(db: Database, kind: SourceKind | str | None = None) -> list[Source]:
    flt = {} if kind is None else {'kind': SourceKind(kind).value}
    return find(db, Source, flt, sort=[('key', 1)])


def channel_id_of(source: Source) -> str:
    return source.key.removeprefix('yt:')


def enabled_sources(db: Database, kind: SourceKind | str) -> list[Source]:
    return find(db, Source, {'kind': SourceKind(kind).value, 'enabled': True},
                sort=[('added_at', 1), ('key', 1)])


def seed_defaults(db: Database) -> list[str]:
    now = utcnow()
    missing = [Source(key=source_key(SourceKind.RSS, slug), kind=SourceKind.RSS, added_at=now, **feed)
               for slug, feed in DEFAULT_FEEDS.items()
               if get(db, Source, key=f'rss:{slug}') is None]
    insert_new(db, missing)
    return [s.key for s in missing]


def parse_channel_id(html: str) -> str | None:
    match = _CANONICAL.search(html)
    return match.group(1) if match else None


def resolve_youtube_channel(handle: str, fetch: Callable[[str], bytes] = fetch) -> str:
    page = fetch(f"https://www.youtube.com/@{handle.strip().lstrip('@')}")
    channel_id = parse_channel_id(page.decode(errors='replace'))
    if channel_id is None:
        raise ValueError(f'no channel id found for {handle!r}')
    return channel_id


def _number_or_default(text: str) -> int | None:
    return None if text == 'default' else int(text)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='python -m intel.sources', description='Manage the sources of the market intel.')
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('list', help='list sources').add_argument('--kind', choices=[k.value for k in _PREFIX])
    sub.add_parser('seed', help='add the default RSS feeds that are missing')
    a = sub.add_parser('add-rss', help='add an RSS feed')
    a.add_argument('slug')
    a.add_argument('url')
    a.add_argument('--name', default='')
    a = sub.add_parser('add-xlist', help='add an X list by numeric id')
    a.add_argument('ident')
    a.add_argument('--name', default='')
    a = sub.add_parser('add-x', help='add an X account')
    a.add_argument('ident')
    a.add_argument('--name', default='')
    a = sub.add_parser('add-youtube', help='add a YouTube channel (UC... id or @handle)')
    a.add_argument('ident')
    a.add_argument('--name', default='')
    a.add_argument('--lang', default='', help='comma-separated transcript languages, preferred first')
    a.add_argument('--podcast', help='the feed of its podcast, heard where a video has no subtitles; "" removes it')
    for cmd in ('enable', 'disable'):
        sub.add_parser(cmd).add_argument('key')
    for cmd, what in (('fetch-every', 'ask a feed at most every so many minutes'),
                      ('stale-after', 'count a feed as failed after so many hours without a newer entry')):
        a = sub.add_parser(cmd, help=f'{what}, or "default"')
        a.add_argument('key')
        a.add_argument('number', type=_number_or_default)
    a = sub.add_parser('desk', help='say how the posts of an X list are treated')
    a.add_argument('key')
    a.add_argument('desk', choices=get_args(Desk))
    a = sub.add_parser('weight', help='set a source weight (0-5)')
    a.add_argument('key')
    a.add_argument('weight', type=float)
    return p


def _print_sources(rows: Sequence[Source]) -> None:
    for s in rows:
        own = ''.join((f' desk={s.desk}' if s.desk != 'news' else '',
                       f' every {s.fetch_minutes} min' if s.fetch_minutes else '',
                       f' stale after {s.stale_hours} h' if s.stale_hours else ''))
        address = s.url or s.podcast_url
        print(f'{s.key:<40} {s.kind:<9} {"on " if s.enabled else "off"} w={s.weight:<4g}{own} {s.name}  {address}')
    print(f'{len(rows)} source(s)')


def _add_youtube(db: Database, args: argparse.Namespace) -> Source:
    ident, name = args.ident, args.name
    if ident.startswith('@'):
        handle = ident
        ident = resolve_youtube_channel(handle)
        if not name and get(db, Source, key=source_key(SourceKind.YOUTUBE, ident)) is None:
            name = handle
    langs = [x.strip() for x in args.lang.split(',') if x.strip()]
    return add_source(db, SourceKind.YOUTUBE, ident, name=name, languages=langs, podcast_url=args.podcast)


def _change(db: Database, args: argparse.Namespace) -> int:
    setter = {'enable': lambda k: set_enabled(db, k, True),
              'disable': lambda k: set_enabled(db, k, False),
              'fetch-every': lambda k: set_fetch_minutes(db, k, args.number),
              'stale-after': lambda k: set_stale_hours(db, k, args.number),
              'desk': lambda k: set_desk(db, k, args.desk),
              'weight': lambda k: set_weight(db, k, args.weight)}[args.cmd]
    if not setter(args.key):
        print(f'no source {args.key!r}', file=sys.stderr)
        return 1
    print(f'{args.cmd} {args.key}: ok')
    return 0


def _run(args: argparse.Namespace, db: Database) -> int:
    added = None
    match args.cmd:
        case 'list':
            _print_sources(list_sources(db, args.kind))
        case 'seed':
            keys = seed_defaults(db)
            print(f'seeded {len(keys)} feed(s): {", ".join(keys) or "-"}')
        case 'add-rss':
            added = add_source(db, SourceKind.RSS, args.slug, name=args.name, url=args.url)
        case 'add-xlist':
            added = add_source(db, SourceKind.X_LIST, args.ident, name=args.name)
        case 'add-x':
            added = add_source(db, SourceKind.X_ACCOUNT, args.ident, name=args.name)
        case 'add-youtube':
            added = _add_youtube(db, args)
        case _:
            return _change(db, args)
    if added is not None:
        _print_sources([added])
    return 0


def main(argv: Sequence[str] | None = None, db: Database | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args, connect_for_command(indexes=args.cmd != 'list') if db is None else db)
    except (ValueError, requests.RequestException) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
