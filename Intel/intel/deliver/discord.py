"""Discord posts (WP7.2): breaking alerts, briefs, video summaries, theme changes and calls, each to its own
channel of the owner's private server.

Configuration is the environment only: ``INTEL_DISCORD_BOT_TOKEN`` (none: everything here is off),
``INTEL_DISCORD_GUILD_ID`` and ``INTEL_DISCORD_CHANNELS`` (``breaking=<id>,brief=<id>,youtube=<id>,themes=<id>,
calls=<id>``; a channel left out gets no posts). The Discord application is intel's own, never the Kell bot.

Breaking alerts go out at once through ``DiscordSender`` (the ``Sender`` protocol of ``intel.process.breaking``,
which owns the claim and the retries). The rest is a round over what appeared in the last
``discord.lookback_hours``: each thing is claimed as ``Alert('discord:…')`` before it is posted, so it is posted
once; an unsent claim is tried again by the next rounds (the stage lease keeps two rounds apart, so a pending
claim is one a crash lost). A long post that was cut off goes on after the parts that arrived, with the text it
had. A post whose answer was lost is sent again under the same nonce, which Discord recognises for a few minutes;
only when no answer came for longer, or after a crash, can a post show twice.

Posts use the REST API. Text from the web or a model is escaped (``plain``): it cannot format, disguise a link or
mention anyone.
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Protocol

from detonator import DiscordSendResult, send_discord_bot_messages
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import (Alert, AlertKind, Brief, Call, Period, RoundResult, Theme, ThemeMetric, ThemeStatus,
                             utcnow)
from intel.deliver.email import DIRECTION_ZH, BreakingPayloadLike, recent_videos, render_breaking, video_text
from intel.scoring.calls import STAGE_ZH
from intel.store import find, get, insert_new, set_fields

log = logging.getLogger(__name__)

TOKEN_ENV = 'INTEL_DISCORD_BOT_TOKEN'
GUILD_ENV = 'INTEL_DISCORD_GUILD_ID'
CHANNELS_ENV = 'INTEL_DISCORD_CHANNELS'
CHANNELS = ('breaking', 'brief', 'youtube', 'themes', 'calls')
CHANNEL = 'discord'
SUPPRESS_EMBEDS = 1 << 2
POST_FAILED = 'discord_posts: a channel refused a post; see the log'

_CJK_AND_TYPOGRAPHIC_MARKS = r'\u2018-\u201f\u2026\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef'
_CHINESE_HOST = r'(?:[A-Za-z0-9-]+\.)*[\u4e00-\u9fff][\w-]*(?:\.[\w-]+)+'
_URL_TEXT = rf'[^\s<>{_CJK_AND_TYPOGRAPHIC_MARKS}]'
_URL = re.compile(rf'https?://(?:{_CHINESE_HOST}{_URL_TEXT}*|{_URL_TEXT}+)')
MAX_LINK_CHARS = 1500
_MARKDOWN = re.compile(r'([\\*_~`|<>\[\]#])')


class Post(Protocol):
    """Posts ``text`` to a named channel. ``once``: the message's identity; ``parts_done``: how many of its parts
    arrived before."""
    def __call__(self, channel: str, text: str, once: str, parts_done: int = 0) -> DiscordSendResult: ...


@dataclass(frozen=True)
class DiscordConfig:
    token: str = field(repr=False)
    guild_id: int
    channels: Mapping[str, str]

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> DiscordConfig | None:
        """None without a token; ValueError naming the variable when another one is wrong."""
        environ = os.environ if environ is None else environ
        token = environ.get(TOKEN_ENV, '').strip()
        if not token:
            return None
        guild = environ.get(GUILD_ENV, '').strip()
        if not guild.isdecimal():
            raise ValueError(f'{GUILD_ENV} must be the numeric id of the server')
        return cls(token=token, guild_id=int(guild), channels=_parse_channels(environ.get(CHANNELS_ENV, '')))


def _parse_channels(raw: str) -> dict[str, str]:
    out = {}
    for part in filter(None, (p.strip() for p in raw.split(','))):
        name, _, channel_id = (x.strip() for x in part.partition('='))
        if name not in CHANNELS or not channel_id.isdecimal():
            raise ValueError(f'{CHANNELS_ENV} must be name=<channel id> pairs, names: {", ".join(CHANNELS)}')
        out[name] = channel_id
    return out


def plain(text: str) -> str:
    """``text`` shown literally by Discord: markdown escaped, URLs kept and without a preview. A URL ends where
    Chinese text begins; one longer than ``MAX_LINK_CHARS`` could be cut in two by a message's limit, so it is
    escaped like any text."""
    out, end = [], 0
    for url in _URL.finditer(text):
        if len(url.group()) > MAX_LINK_CHARS:
            continue
        out += [_MARKDOWN.sub(r'\\\1', text[end:url.start()]), f'<{url.group()}>']
        end = url.end()
    return ''.join([*out, _MARKDOWN.sub(r'\\\1', text[end:])])


def poster(config: DiscordConfig) -> Post:
    """Posts to a named channel; a channel that is not configured counts as settled."""
    def post(channel: str, text: str, once: str, parts_done: int = 0) -> DiscordSendResult:
        if channel not in config.channels:
            return DiscordSendResult(ok=True)
        return send_discord_bot_messages(
            text, bot_token=config.token, channel_ids=[config.channels[channel]],
            message_fields={'allowed_mentions': {'parse': []}, 'flags': SUPPRESS_EMBEDS},
            once=once, parts_done=parts_done)
    return post


class DiscordSender:
    channel = CHANNEL

    def __init__(self, settings: IntelSettings, config: DiscordConfig, post: Post | None = None):
        self._settings = settings
        self._post = post or poster(config)

    def send(self, payload: BreakingPayloadLike) -> bool:
        rendered = render_breaking(payload, self._settings)
        return self._post('breaking', plain(rendered.text),
                          f'{payload.alert_id}:{payload.kind}:{payload.update_text}').ok


@dataclass(frozen=True)
class Message:
    """One thing to post; ``ref``: its identity, so it is posted once; ``parts_done``: how many of its parts an
    earlier round posted."""
    channel: str
    kind: AlertKind
    ref: str
    text: str
    parts_done: int = 0

    @property
    def alert_id(self) -> str:
        return f'{CHANNEL}:{self.kind.value}:{self.ref}'


def _tickers(basket) -> str:
    return ' '.join(f'${m.symbol}' for m in basket) or '—'


def _briefs(db: Database, since: datetime) -> Iterator[Message]:
    for brief in find(db, Brief, {'created_at': {'$gte': since}}, sort=[('created_at', 1)]):
        yield Message('brief', AlertKind.BRIEF, f'{brief.kind}:{brief.day}', brief.text)


def _videos(db: Database, settings: IntelSettings, since: datetime, now: datetime) -> Iterator[Message]:
    for video in recent_videos(db, settings, since, now, settings.discord.videos_scan):
        ref = f'{video.video_id}:full' if video.is_full else video.video_id
        yield Message('youtube', AlertKind.VIDEO, ref, '\n'.join([*video_text(video, settings), video.url]))


def _theme_changes(db: Database, since: datetime) -> Iterator[Message]:
    for theme in find(db, Theme, {'status': ThemeStatus.ACTIVE.value}, sort=[('created_at', 1)]):
        if theme.created_at and theme.created_at >= since:
            yield Message('themes', AlertKind.NEW_THEME, theme.theme_id,
                          f'新主题：{theme.name_zh}（{theme.name_en}）\n{theme.description}\n篮子 {_tickers(theme.basket)}')
        days = find(db, ThemeMetric, {'theme_id': theme.theme_id, 'period': Period.DAY.value},
                    sort=[('ts', -1)], limit=2)
        if len(days) == 2 and days[0].stage != days[1].stage and days[0].ts >= since - timedelta(days=1):
            before, after = (STAGE_ZH.get(d.stage, d.stage) for d in reversed(days))
            yield Message('themes', AlertKind.STAGE_CHANGE, f'{theme.theme_id}:{days[0].ts:%Y%m%d}',
                          f'{theme.name_zh}：{before} → {after}（{days[0].ts:%m-%d} 收盘）')


def _calls(db: Database, since: datetime) -> Iterator[Message]:
    for call in find(db, Call, {'created_at': {'$gte': since}}, sort=[('created_at', 1), ('theme_id', 1)]):
        theme = get(db, Theme, theme_id=call.theme_id)
        lines = [f'{DIRECTION_ZH[call.direction]}：{theme.name_zh if theme else call.theme_id}',
                 f'分数 {call.score:.2f} · {call.trade_date} 收盘 · 篮子 {_tickers(call.basket)}',
                 *(f'- {reason}' for reason in call.reasons)]
        yield Message('calls', AlertKind(call.direction), f'{call.theme_id}:{call.trade_date}', '\n'.join(lines))


def _due(db: Database, settings: IntelSettings, now: datetime) -> Iterator[Message]:
    since = now - timedelta(hours=settings.discord.lookback_hours)
    for messages in (_briefs(db, since), _calls(db, since), _theme_changes(db, since),
                     _videos(db, settings, since, now)):
        for message in messages:
            claim = get(db, Alert, alert_id=message.alert_id)
            if claim is None:
                yield message
            elif claim.status != 'sent':
                cut_off = claim.parts_sent > 0
                yield replace(message, text=claim.body, parts_done=claim.parts_sent) if cut_off else message


def _post_once(db: Database, message: Message, post: Post, now: datetime) -> bool:
    insert_new(db, [Alert(alert_id=message.alert_id, kind=message.kind, ref_id=message.ref, created_at=now)])
    posted = post(message.channel, plain(message.text), message.alert_id, message.parts_done)
    key = {'alert_id': message.alert_id}
    if posted.ok:
        set_fields(db, Alert, key, status='sent', sent_at=now, channels=[CHANNEL], last_error='')
    else:
        set_fields(db, Alert, key, status='failed', last_error='post failed', parts_sent=posted.parts_sent,
                   body=message.text)
    return posted.ok


def run_discord_round(db: Database, settings: IntelSettings, *, config: DiscordConfig | None = None,
                      post: Post | None = None, now: datetime | None = None) -> RoundResult:
    """Post what is new (module docstring). ``saved`` = posts made. A channel that refuses a post is left alone
    for the rest of the round."""
    result, now = RoundResult(), now or utcnow()
    try:
        config = config or DiscordConfig.from_env()
    except ValueError as exc:
        result.fail(f'discord_posts: {exc}')
        return result
    if config is None:
        return result
    post = post or poster(config)
    refused: set[str] = set()
    for message in _due(db, settings, now):
        if result.saved >= settings.discord.max_posts_per_round:
            break
        if message.channel in refused or message.channel not in config.channels:
            continue
        if _post_once(db, message, post, now):
            result.saved += 1
        else:
            refused.add(message.channel)
            log.warning('discord channel %s refused %s', message.channel, message.alert_id)
    if refused:
        result.fail(POST_FAILED)
    return result
