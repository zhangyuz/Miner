"""X list collector on twscrape 0.21.1: burner cookie accounts, one int cursor per list.

Burner cookies come only from env ``INTEL_X_ACCOUNTS`` and go only into twscrape's SQLite
account pool; they are never logged, stored in Mongo or put into error texts.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
from collections.abc import Awaitable, Callable, Mapping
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
from intel.ingest._tally import SourceTally

log = logging.getLogger(__name__)

_HANDLE = re.compile(r'[a-z0-9_]{1,15}')

ACCOUNTS_ENV = 'INTEL_X_ACCOUNTS'      # JSON list of {"username": ..., "cookies": ...}
POOL_DB_ENV = 'INTEL_X_POOL_DB'        # overrides settings.x.pool_db

# The round's skipped note when no burner account is configured: ok stays True (the master
# plan's "X collector disabled, others run"), so health does not alert on a deliberate setup.
DISABLED = f'x: disabled (no burner accounts in {ACCOUNTS_ENV})'

LIST_FAILED_NOTE = 'x: a list failed (others work); see the log'
TWEET_SKIPPED_NOTE = 'x: tweets that could not be mapped were skipped; see the log'
ACCOUNT_ENTRY_NOTE = f'x: an {ACCOUNTS_ENV} entry is invalid (the valid ones run); see the log'

_LIST_ID = re.compile(r'[0-9]+')
_ENTRY_TWEET = re.compile(r'(?:^|-)tweet-(\d+)(?:-|$)')    # entry ids name their tweet


def _x_id(id_str: str | None) -> str | None:
    return f'x:{id_str}' if id_str else None


def _handle(tweet: Tweet) -> str:
    return (tweet.user.username or '').lower() if tweet.user else ''


def _with_originals(tweet: Tweet) -> list[Tweet]:
    """The tweet, then the retweeted and quoted tweets inside it (recursively), each once."""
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
        published_at=tweet.date, fetched_at=now, text=tweet.rawContent or '', url=tweet.url or '',
        links=list(dict.fromkeys(link.url for link in tweet.links or [] if link.url)),
        media=list(dict.fromkeys(p.url for p in (tweet.media.photos if tweet.media else [])
                                 if p.url)),
        list_ids=[list_id], quoted_id=_x_id(tweet.quotedTweetIdStr),
        retweeted_id=_x_id(tweet.retweetedTweetIdStr),
        reply_to_id=_x_id(tweet.inReplyToTweetIdStr), lang=tweet.lang or '')


def tweet_to_items(tweet: Tweet, list_id: str, list_key: str, now: datetime) -> list[Item]:
    """The tweet's item first, then items for the originals it retweets or quotes."""
    return [_item(t, list_id, list_key, now) for t in _with_originals(tweet)]


def tweet_authors(tweet: Tweet, now: datetime) -> list[XAuthor]:
    """Authors of the tweet and its originals that have a valid handle and a real profile,
    each once.

    twscrape stands in a placeholder user (counts 0, no avatar URL; X sends every real user
    with one) for an author X sent without a profile; upserting it would overwrite the
    stored reach with zeros, so it is skipped.
    """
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
    """Newest tweet id of the page's last timeline entry (a conversation module counts as its
    newest reply, as X orders it), or None when no entry names a tweet id."""
    res = page if isinstance(page, dict) else page.json()
    for entry in reversed(get_by_path(res, 'entries') or []):
        if not isinstance(entry, dict):
            continue
        entry_id = str(entry.get('entryId', ''))
        if entry_id.startswith('cursor-') or 'promoted' in entry_id:
            continue
        items = (entry.get('content') or {}).get('items') or []
        names = [entry_id, *(str(i.get('entryId', '')) for i in items if isinstance(i, dict))]
        ids = [int(m.group(1)) for n in names if (m := _ENTRY_TWEET.search(n))]
        if ids:
            return max(ids)
    return None


class Collected(NamedTuple):
    new: list[Tweet]          # tweets newer than the cursor, newest first
    seen: int                 # distinct tweets parsed, including old ones
    newest: str | None        # newest id seen as a string, or the old cursor
    overflow: bool            # page_limit reached before the cursor: older new tweets skipped


async def collect_list(api, list_id: str, cursor: str | None, page_limit: int) -> Collected:
    """Read the list timeline page by page until the page that reaches ``cursor`` (ints).

    Within a page twscrape does not yield newest first (a quoted older list tweet or a
    conversation's old parent comes early), so every tweet with id > cursor on a page is
    kept, and paging stops after a page whose last entry is at or below the cursor, or that
    had nothing newer than it, or once ``page_limit`` new tweets are kept.

    A first run (no cursor) simply stops at ``page_limit``; with a cursor that is an overflow.
    """
    floor = int(cursor) if cursor is not None else None
    kept: dict[int, Tweet] = {}
    parsed: set[int] = set()
    overflow = False
    async with aclosing(api.list_timeline_raw(int(list_id))) as pages:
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


# ---------------------------------------------------------------- accounts

def _entry_cookies(entry: object) -> tuple[str, dict[str, str]]:
    """(username, cookies) of one env entry; ValueError texts never contain the values."""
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
    except Exception:  # pylint: disable=broad-exception-caught  # its message may echo the value
        raise ValueError('cookies are not parseable') from None
    if not has_required_cookies(cookies):
        raise ValueError('cookies need both auth_token and ct0')
    return username.strip(), cookies


def parse_accounts(raw: str | None) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Burner accounts from the ``INTEL_X_ACCOUNTS`` JSON: ({username: cookies}, errors).

    A bad entry is skipped and named by its index; valid entries are still returned.
    """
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
    """Make the pool hold exactly ``accounts``.

    New accounts and changed cookies are written (which marks them active); an unchanged
    account keeps twscrape's state, so one it marked inactive stays off until the user
    supplies fresh cookies. Pool accounts missing from ``accounts`` are deleted.
    """
    for username, cookies in accounts.items():
        stored = await pool.get_account(username)
        if stored is None or stored.cookies != cookies:
            await pool.add_account_cookies(username, json.dumps(cookies))
    gone = [a.username for a in await pool.get_all() if a.username not in accounts]
    if gone:
        await pool.delete_accounts(gone)


def pool_db_path(settings: IntelSettings, environ: Mapping[str, str] = os.environ) -> str:
    """twscrape's account pool file: env ``INTEL_X_POOL_DB`` if set, else the config value."""
    path = (environ.get(POOL_DB_ENV) or '').strip() or settings.x.pool_db
    return os.path.expanduser(path)


def make_api(pool_db: str) -> API:
    """twscrape API on ``pool_db`` that raises ``NoAccountError`` instead of waiting when
    every account is rate-limited or inactive (a blocked worker would stall the queue)."""
    os.makedirs(os.path.dirname(os.path.abspath(pool_db)), exist_ok=True)
    return API(pool_db, raise_when_no_account=True)


# ---------------------------------------------------------------- round

class _ListError(Exception):
    """A list-level failure whose message is complete as it is."""


async def _collect_and_save(db: Database, settings: IntelSettings, api,
                            source: Source) -> tuple[int, list[str], str]:
    """One list: read to the cursor, save items and authors, then advance the cursor.

    Returns (items inserted, one note per tweet that could not be mapped, overflow note or
    ''). An unmappable tweet is skipped rather than failing the list, or it would block the
    cursor on every round.
    """
    list_id = source.key.split(':', 1)[1]
    if not _LIST_ID.fullmatch(list_id):
        raise _ListError('list id is not numeric')
    tweets, seen, newest, overflow = await collect_list(api, list_id, source.cursor,
                                                        settings.x.page_limit)
    if seen == 0:
        raise _ListError('empty timeline (list private or deleted, or the burner session '
                         'is broken)')
    now = utcnow()
    items: dict[str, Item] = {}
    authors: dict[str, XAuthor] = {}
    skipped: list[str] = []
    for tweet in tweets:
        try:
            tweet_items = tweet_to_items(tweet, list_id, source.key, now)
            tweet_xauthors = tweet_authors(tweet, now)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught  # one tweet, not all
            first_line = str(exc).splitlines()[0] if str(exc) else ''
            skipped.append(f'tweet {tweet.id} skipped: {type(exc).__name__}: {first_line}')
            continue
        for item in tweet_items:
            items.setdefault(item.item_id, item)
        for author in tweet_xauthors:
            authors.setdefault(author.username, author)
    saved = store.save_items(db, list(items.values()))
    for author in authors.values():
        store.upsert(db, author)
    if newest != source.cursor:
        store.set_fields(db, Source, {'key': source.key}, cursor=newest)
    note = (f'page limit {settings.x.page_limit} reached before the cursor; older new tweets '
            'skipped') if overflow else ''
    return saved, skipped, note


async def _no_account_message(pool: AccountsPool) -> str:
    """Why twscrape had no account, from the pool's per-account state (usernames, never
    cookies): all inactive -> the user must paste fresh cookies; else they are rate-limited."""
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


async def run_x_round_async(db: Database, settings: IntelSettings,
                            api_factory: Callable[[str], API] = make_api, *,
                            environ: Mapping[str, str] = os.environ,
                            sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
                            rng: random.Random | None = None) -> RoundResult:
    """Collect every enabled X list once. See ``run_x_round``."""
    cfg = settings.x
    rng = rng or random.Random()
    result = RoundResult()

    def fail(msg: str) -> None:
        msg = msg[:cfg.max_error_chars]
        log.warning('x round: %s', msg)
        result.fail(msg)

    sources = store.find(db, Source, {'kind': SourceKind.X_LIST.value, 'enabled': True},
                         sort=[('added_at', 1), ('key', 1)])
    if not sources:
        return result
    accounts, errors = parse_accounts(environ.get(ACCOUNTS_ENV))
    if not accounts:
        for msg in errors:
            fail(msg)
        if result.ok:
            result.skip(DISABLED)
        return result
    if errors:
        log.warning('x round: %s', '; '.join(errors))
        result.skip(ACCOUNT_ENTRY_NOTE)
    try:
        api = api_factory(pool_db_path(settings, environ))
        await sync_accounts(api.pool, accounts)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        fail(f'x account pool: {type(exc).__name__}: {exc}')
        return result

    tally = SourceTally(LIST_FAILED_NOTE, log)
    for n, source in enumerate(sources):
        await sleep(rng.uniform(*(cfg.start_jitter_s if n == 0 else cfg.list_jitter_s)))
        try:
            saved, skipped, note = await _collect_and_save(db, settings, api, source)
            result.saved += saved
            tally.success()
            if skipped:
                log.warning('x round: %s: %s', source.key, '; '.join(skipped))
                if TWEET_SKIPPED_NOTE not in result.skipped:
                    result.skip(TWEET_SKIPPED_NOTE)
            if note:        # not a failure: a skipped note, like DISABLED
                msg = f'{source.key}: {note}'[:cfg.max_error_chars]
                log.warning('x round: %s', msg)
                result.skip(msg)
        except NoAccountError:
            fail(f'{source.key}: {await _no_account_message(api.pool)}')
            break
        except _ListError as exc:
            tally.failure(f'{source.key}: {exc}'[:cfg.max_error_chars])
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught  # one list, not all
            tally.failure(f'{source.key}: {type(exc).__name__}: {exc}'[:cfg.max_error_chars])
    tally.settle(result)
    return result


def run_x_round(db: Database, settings: IntelSettings,
                api_factory: Callable[[str], API] = make_api, **kwargs) -> RoundResult:
    """One collection round over every enabled ``x_list`` source (sync entry for Celery).

    No enabled list -> ok, nothing done. No burner account in ``INTEL_X_ACCOUNTS`` -> ok with
    the ``DISABLED`` skipped note. A list that fails (empty timeline, X error, bad id) is logged and
    the next list still runs: ``LIST_FAILED_NOTE`` while any list works, a failed round when none
    does (``SourceTally``); no available account (all rate-limited or inactive) stops and fails the
    round. Keyword arguments go to ``run_x_round_async`` (``environ``, ``sleep``, ``rng``).
    """
    return asyncio.run(run_x_round_async(db, settings, api_factory, **kwargs))
