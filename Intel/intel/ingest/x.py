"""X list collector on twscrape 0.21.1: burner cookie accounts, one int cursor per list.

Burner cookies come only from env ``INTEL_X_ACCOUNTS`` and go only into twscrape's SQLite
account pool; they are never logged, stored in Mongo or put into error texts.
"""
from __future__ import annotations

import logging
import re
from contextlib import aclosing
from datetime import datetime

from twscrape import Tweet

from intel.contracts import Item, ItemKind, XAuthor

log = logging.getLogger(__name__)

_HANDLE = re.compile(r'[a-z0-9_]{1,15}')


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
    """Authors of the tweet and its originals that have a valid handle, each once."""
    out: dict[str, XAuthor] = {}
    for t in _with_originals(tweet):
        handle = _handle(t)
        if handle in out or not _HANDLE.fullmatch(handle):
            continue
        out[handle] = XAuthor(username=handle, display_name=t.user.displayname or '',
                              followers=t.user.followersCount,
                              verified=bool(t.user.verified or t.user.blue), updated_at=now)
    return list(out.values())


async def collect_list(api, list_id: str, cursor: str | None,
                       page_limit: int) -> tuple[list[Tweet], int, str | None]:
    """Read the list timeline newest first until a tweet at or below ``cursor`` (ints).

    Returns (new tweets newest first, tweets seen including the stopping one, newest id seen
    as a string, or the old cursor when nothing newer was seen).
    """
    floor = int(cursor) if cursor is not None else None
    new: list[Tweet] = []
    seen = 0
    newest = floor
    async with aclosing(api.list_timeline(int(list_id), limit=page_limit)) as timeline:
        async for tweet in timeline:
            seen += 1
            if floor is not None and tweet.id <= floor:
                break
            new.append(tweet)
            newest = tweet.id if newest is None else max(newest, tweet.id)
        else:
            if floor is not None and seen >= page_limit:
                log.warning('xlist:%s: page limit %d reached before the cursor; older tweets '
                            'skipped', list_id, page_limit)
    return new, seen, None if newest is None else str(newest)
