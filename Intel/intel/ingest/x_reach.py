from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta

from pymongo.database import Database
from twscrape import Tweet

from intel.originals import Reach
from intel.store import count

BACK = timedelta(hours=2)
BEFORE_THE_HOUR = timedelta(minutes=10)
NOT_READ_NOTE = 'x: likes and reposts could not be read; see the log'
_FIRST_X_ID_AT = datetime(2010, 11, 4, 1, 42, 54, 657000)
_BITS_BELOW_THE_TIME = 22


def due(db: Database, now: datetime) -> bool:
    hour = (now + BEFORE_THE_HOUR).replace(minute=0, second=0, microsecond=0)
    return not count(db, Reach, {'read_at': {'$gte': hour - BEFORE_THE_HOUR}})


def id_at(when: datetime) -> str:
    return str((when - _FIRST_X_ID_AT) // timedelta(milliseconds=1) << _BITS_BELOW_THE_TIME)


def own_numbers(tweets: Iterable[Tweet], now: datetime) -> list[Reach]:
    return [Reach(item_id=f'x:{t.id_str}', read_at=now, likes=t.likeCount, reposts=t.retweetCount, replies=t.replyCount,
                  quotes=t.quoteCount, views=t.viewCount) for t in tweets if t.retweetedTweet is None]
