from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from datetime import datetime
from typing import NamedTuple

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database
from twscrape import API, AccountsPool, NoAccountError, Tweet
from twscrape.account import has_required_cookies
from twscrape.models import parse_tweets
from twscrape.utils import get_by_path, parse_cookies

from intel import store
from intel.config import IntelSettings
from intel.contracts import Item, ItemKind, RoundResult, Source, SourceKind, XAuthor, utcnow
from intel.fetch import fetch
from intel.ingest import x_query, x_reach
from intel.ingest._archive import archive
from intel.ingest._tally import SourceTally
from intel.originals import Original

log = logging.getLogger(__name__)

PAGE_LIMIT = 400
START_JITTER_S = (0.0, 20.0)
LIST_JITTER_S = (2.0, 6.0)
POOL_DB = '~/intel/x_accounts.db'
ERROR_CHARS = 300

_HANDLE = re.compile(r'[a-z0-9_]{1,15}')

ACCOUNTS_ENV = 'INTEL_X_ACCOUNTS'
POOL_DB_ENV = 'INTEL_X_POOL_DB'

Wait = Callable[[tuple[float, float]], Awaitable]

DISABLED = f'x: disabled (no accounts in {ACCOUNTS_ENV})'

LIST_FAILED_NOTE = 'x: a list failed (others work); see the log'
TWEET_SKIPPED_NOTE = 'x: tweets that could not be mapped were skipped; see the log'
ACCOUNT_ENTRY_NOTE = f'x: an {ACCOUNTS_ENV} entry is invalid (the valid ones run); see the log'

_LIST_ID = re.compile(r'[0-9]+')
_TWEET_ID_IN_ENTRY_ID = re.compile(r'(?:^|-)tweet-(\d+)(?:-|$)')


def _x_id(id_str: str | None) -> str | None:
    return f'x:{id_str}' if id_str else None


def _handle(tweet: Tweet) -> str:
    return (tweet.user.username or '').lower() if tweet.user else ''


def _written(tweet: Tweet) -> dict[str, str]:
    article = tweet.article
    if article is None:
        return {'text': tweet.rawContent or ''}
    blocks = article.contentState.blocks if article.contentState else []
    body = '\n'.join(b.text for b in blocks if b.text.strip()) or article.previewText
    return {'title': article.title, 'text': f'{tweet.rawContent}\n\n{body}'.strip()}


def _with_originals(tweet: Tweet) -> list[Tweet]:
    out: list[Tweet] = []
    seen: set[str] = set()
    stack = [tweet]
    while stack:
        t = stack.pop(0)
        if t.id_str in seen:
            continue
        seen.add(t.id_str)
        out.append(t)
        stack.extend(x for x in (t.retweetedTweet, t.quotedTweet) if x is not None)
    return out


def _item(tweet: Tweet, list_id: str, list_key: str, now: datetime) -> Item:
    author = _handle(tweet)
    return Item(
        item_id=f'x:{tweet.id_str}', kind=ItemKind.TWEET,
        source_key=f'x:{author}' if author else list_key, author=author,
        published_at=tweet.date, fetched_at=now, url=tweet.url or '', **_written(tweet),
        links=list(dict.fromkeys(link.url for link in tweet.links or [] if link.url)),
        media=list(dict.fromkeys(p.url for p in (tweet.media.photos if tweet.media else [])
                                 if p.url)),
        list_ids=[list_id], quoted_id=_x_id(tweet.quotedTweetIdStr),
        retweeted_id=_x_id(tweet.retweetedTweetIdStr),
        reply_to_id=_x_id(tweet.inReplyToTweetIdStr), lang=tweet.lang or '')


def tweet_to_items(tweet: Tweet, list_id: str, list_key: str, now: datetime) -> list[Item]:
    return [_item(t, list_id, list_key, now) for t in _with_originals(tweet)]


def tweet_originals(tweet: Tweet, list_key: str, now: datetime) -> list[Original]:
    return [Original(item_id=f'x:{t.id_str}', source_key=f'x:{_handle(t)}' if _handle(t) else list_key, fetched_at=now,
                     published_at=t.date, author_id=t.user.id_str, author=_handle(t),
                     author_name=t.user.displayname or '', url=t.url or '', lang=t.lang or '', **_written(t),
                     raw={k: v for k, v in t.dict().items() if k not in ('retweetedTweet', 'quotedTweet')})
            for t in _with_originals(tweet)]


def tweet_authors(tweet: Tweet, now: datetime) -> list[XAuthor]:
    out: dict[str, XAuthor] = {}
    for t in _with_originals(tweet):
        handle = _handle(t)
        if handle in out or not _HANDLE.fullmatch(handle) or not t.user.profileImageUrl:
            continue
        out[handle] = XAuthor(username=handle, display_name=t.user.displayname or '',
                              followers=t.user.followersCount,
                              verified=bool(t.user.verified or t.user.blue), updated_at=now)
    return list(out.values())


def _bottom_entry_id(page) -> int | None:
    res = page if isinstance(page, dict) else page.json()
    for entry in reversed(get_by_path(res, 'entries') or []):
        if not isinstance(entry, dict):
            continue
        entry_id = str(entry.get('entryId', ''))
        if entry_id.startswith('cursor-') or 'promoted' in entry_id:
            continue
        items = (entry.get('content') or {}).get('items') or []
        names = [entry_id, *(str(i.get('entryId', '')) for i in items if isinstance(i, dict))]
        ids = [int(m.group(1)) for n in names if (m := _TWEET_ID_IN_ENTRY_ID.search(n))]
        if ids:
            return max(ids)
    return None


class Collected(NamedTuple):
    new: list[Tweet]
    seen: int
    newest: str | None
    overflow: bool


async def collect_list(api, list_id: str, cursor: str | None, page_limit: int,
                       query_id: str = x_query.PINNED) -> Collected:
    floor = int(cursor) if cursor is not None else None
    kept: dict[int, Tweet] = {}
    parsed: set[int] = set()
    overflow = False
    async with aclosing(x_query.list_pages(api, int(list_id), query_id)) as pages:
        async for page in pages:
            page_new = 0
            for tweet in parse_tweets(page):
                if tweet.id in parsed:
                    continue
                parsed.add(tweet.id)
                if floor is None or tweet.id > floor:
                    kept[tweet.id] = tweet
                    page_new += 1
            if floor is not None:
                bottom = _bottom_entry_id(page)
                if page_new == 0 or (bottom is not None and bottom <= floor):
                    break
            if len(kept) >= page_limit:
                overflow = floor is not None
                break
    new = [kept[i] for i in sorted(kept, reverse=True)]
    newest = max([*kept, *([floor] if floor is not None else [])], default=None)
    return Collected(new, len(parsed), None if newest is None else str(newest), overflow)


def _entry_cookies(entry: object) -> tuple[str, dict[str, str]]:
    """A cookie parser's message may contain the cookies, so it is never passed on."""
    if not isinstance(entry, dict):
        raise ValueError('not an object with username and cookies')
    username = entry.get('username')
    if not isinstance(username, str) or not username.strip():
        raise ValueError('missing username')
    raw = entry.get('cookies')
    if isinstance(raw, dict):
        raw = json.dumps(raw)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError('missing cookies')
    try:
        cookies = parse_cookies(raw)
    except Exception:  # pylint: disable=broad-exception-caught
        raise ValueError('cookies are not parseable') from None
    if not has_required_cookies(cookies):
        raise ValueError('cookies need both auth_token and ct0')
    return username.strip(), cookies


def parse_accounts(raw: str | None) -> tuple[dict[str, dict[str, str]], list[str]]:
    if raw is None or not raw.strip():
        return {}, []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, [f'{ACCOUNTS_ENV} is not valid JSON (line {exc.lineno} column {exc.colno})']
    if not isinstance(entries, list):
        return {}, [f'{ACCOUNTS_ENV} must be a JSON list of {{"username", "cookies"}} objects']
    accounts: dict[str, dict[str, str]] = {}
    errors: list[str] = []
    for i, entry in enumerate(entries):
        try:
            username, cookies = _entry_cookies(entry)
            if username in accounts:
                raise ValueError('repeats an earlier username')
        except ValueError as exc:
            errors.append(f'{ACCOUNTS_ENV}[{i}]: {exc}')
            continue
        accounts[username] = cookies
    return accounts, errors


async def sync_accounts(pool: AccountsPool, accounts: Mapping[str, dict[str, str]]) -> None:
    for username, cookies in accounts.items():
        stored = await pool.get_account(username)
        if stored is None or stored.cookies != cookies:
            await pool.add_account_cookies(username, json.dumps(cookies))
    gone = [a.username for a in await pool.get_all() if a.username not in accounts]
    if gone:
        await pool.delete_accounts(gone)


def pool_db_path(environ: Mapping[str, str] = os.environ) -> str:
    return os.path.expanduser(environ.get(POOL_DB_ENV, '').strip() or POOL_DB)


def make_api(pool_db: str) -> API:
    os.makedirs(os.path.dirname(os.path.abspath(pool_db)), exist_ok=True)
    return API(pool_db, raise_when_no_account=True)


class _ListError(Exception):
    pass


def _fail(result: RoundResult, error: str) -> None:
    log.warning('x round: %s', error)
    result.fail(error[:ERROR_CHARS])


def _note(result: RoundResult, detail: str, note: str) -> None:
    log.warning('x round: %s', detail)
    result.skip(note[:ERROR_CHARS])


class _Lists:
    def __init__(self, db: Database, api: API, fetch: x_query.Fetch, result: RoundResult):
        self.db, self.api, self.fetch, self.result = db, api, fetch, result
        self.query_id = x_query.query_id_in_use(db)

    async def read_all(self, sources: Sequence[Source], wait: Wait) -> list[Source]:
        tally, read = SourceTally(LIST_FAILED_NOTE, log), []
        for source in sources:
            await wait(START_JITTER_S if source is sources[0] else LIST_JITTER_S)
            try:
                self._save(source, await self._read(source))
            except NoAccountError:
                _fail(self.result, f'{source.key}: {await _no_account_message(self.api.pool)}')
                break
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # pylint: disable=broad-exception-caught
                kind = '' if isinstance(exc, _ListError) else f'{type(exc).__name__}: '
                tally.failure(f'{source.key}: {kind}{exc}'[:ERROR_CHARS])
            else:
                tally.success()
                read.append(source)
        tally.settle(self.result)
        return read

    async def read_numbers(self, sources: Sequence[Source], wait: Wait) -> None:
        """A second, longer reading after the normal one, so that its failure costs nothing but the numbers."""
        now = utcnow()
        for source in sources:
            await wait(LIST_JITTER_S)
            try:
                got = await self._collect(source, self.query_id, x_reach.id_at(now - x_reach.BACK))
                store.insert_new(self.db, x_reach.own_numbers(got.new, now))
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # pylint: disable=broad-exception-caught
                _note(self.result, f'{source.key}: {exc!r}'[:ERROR_CHARS], x_reach.NOT_READ_NOTE)

    async def _read(self, source: Source) -> Collected:
        """X answers 'not found' when it has retired the query id; the current one is then looked up and remembered."""
        try:
            return await self._collect(source, self.query_id, source.cursor)
        except Exception as exc:
            if not x_query.is_refused(exc):
                raise
            old, current = self.query_id, x_query.published_query_id(self.fetch)
            if current == old:
                raise _ListError(f"X answered 'not found' to the list request although {old} is X's current query id; "
                                 'the request signing (x-client-transaction-id) may be broken') from exc
        got = await self._collect(source, current, source.cursor)
        self.query_id = current
        x_query.remember_query_id(self.db, current, utcnow())
        self.result.skip(f'x: X retired the list query id {old}; now {current} (twscrape pins {x_query.PINNED}; '
                         'a newer twscrape settles it)')
        return got

    async def _collect(self, source: Source, query_id: str, cursor: str | None) -> Collected:
        list_id = source.key.split(':', 1)[1]
        if not _LIST_ID.fullmatch(list_id):
            raise _ListError('list id is not numeric')
        got = await collect_list(self.api, list_id, cursor, PAGE_LIMIT, query_id)
        if got.seen == 0:
            raise _ListError('empty timeline (list private or deleted, or the session is broken)')
        return got

    def _save(self, source: Source, got: Collected) -> None:
        """A tweet that cannot be mapped is skipped: failing the list would block its cursor for good."""
        now, list_id = utcnow(), source.key.split(':', 1)[1]
        items: dict[str, Item] = {}
        authors: dict[str, XAuthor] = {}
        archive(self.db, got.new, lambda tweet: tweet_originals(tweet, source.key, now), self.result)
        for tweet in got.new:
            try:
                mapped, known = tweet_to_items(tweet, list_id, source.key, now), tweet_authors(tweet, now)
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # pylint: disable=broad-exception-caught
                _note(self.result, f'{source.key}: tweet {tweet.id} skipped: {exc!r}'[:ERROR_CHARS], TWEET_SKIPPED_NOTE)
                continue
            for item in mapped:
                items.setdefault(item.item_id, item)
            for author in known:
                authors.setdefault(author.username, author)
        self.result.saved += store.save_items(self.db, list(items.values()))
        for author in authors.values():
            store.upsert(self.db, author)
        store.record_reading(self.db, source, now, complete=not got.overflow)
        if got.newest != source.cursor:
            store.set_fields(self.db, Source, {'key': source.key}, cursor=got.newest)
        if got.overflow:
            note = f'{source.key}: page limit {PAGE_LIMIT} reached before the cursor; older new tweets skipped'
            _note(self.result, note, note)


async def _no_account_message(pool: AccountsPool) -> str:
    try:
        accounts = await pool.get_all()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return f'no X account available (pool unreadable: {type(exc).__name__}); round stopped'
    active = [a.username for a in accounts if a.active]
    inactive = sorted(a.username for a in accounts if not a.active)
    counts = f'{len(active)} of {len(accounts)} accounts active'
    if not active:
        return (f'no X account available: {counts} (inactive: {", ".join(inactive) or "none"}); '
                f'paste fresh cookies into {ACCOUNTS_ENV}; round stopped')
    return (f'no X account available: {counts}, all rate-limited or locked; round stopped, '
            'retried next round')


async def run_x_round_async(db: Database, api_factory: Callable[[str], API] = make_api, *,
                            environ: Mapping[str, str] = os.environ,
                            sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
                            rng: random.Random | None = None,
                            fetch: x_query.Fetch = fetch) -> RoundResult:
    rng, result = rng or random.Random(), RoundResult()
    sources = store.find(db, Source, {'kind': SourceKind.X_LIST.value, 'enabled': True},
                         sort=[('added_at', 1), ('key', 1)])
    if not sources:
        return result
    accounts, errors = parse_accounts(environ.get(ACCOUNTS_ENV))
    if not accounts:
        for error in errors:
            _fail(result, error)
        if not errors:
            result.skip(DISABLED)
        return result
    if errors:
        _note(result, '; '.join(errors), ACCOUNT_ENTRY_NOTE)
    try:
        api = api_factory(pool_db_path(environ))
        await sync_accounts(api.pool, accounts)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _fail(result, f'x account pool: {type(exc).__name__}: {exc}')
        return result
    lists, wait = _Lists(db, api, fetch, result), lambda span: sleep(rng.uniform(*span))
    read = await lists.read_all(sources, wait)
    if result.ok and x_reach.due(db, utcnow()):
        await lists.read_numbers(read, wait)
    return result


def run_x_round(db: Database, _settings: IntelSettings, api_factory: Callable[[str], API] = make_api,
                **kwargs) -> RoundResult:
    return asyncio.run(run_x_round_async(db, api_factory, **kwargs))
