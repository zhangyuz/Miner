"""A story and the stories merged into it are one event, and an event alerts once."""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Protocol

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import (Alert, AlertKind, AlertUpdate, Item, RoundResult, Source, SourceKind, Story, alert_id,
                             utcnow)
from intel.llm.base import LLMClient, Outcome
from intel.process.breaking_prompt import SYSTEM, BreakingVerdict, breaking_prompt, clip
from intel.process.stories import FAMILY, author_key, source_kind, story_items
from intel.store import add_to_set, find, get, insert_new, set_fields, survivor

log = logging.getLogger(__name__)

FLASH_MAX_AGE = timedelta(minutes=60)
BURST_LAG = timedelta(minutes=10)
JUDGED_AGAIN_AFTER = timedelta(minutes=120)
JUDGED_AGAIN_WITH_MORE_AUTHORS = 3
MAX_JUDGMENTS_PER_STORY = 3
MAX_JUDGMENTS_PER_ROUND = 5
UNCONFIRMED_MIN_FAMILIES = 2
UNCONFIRMED_MAX_PER_HOUR = 3
KNOWN_ALERTS_HOURS = 24
KNOWN_ALERTS_SHOWN = 20
AUTHOR_MILESTONES = (6, 12, 24)
MAX_UPDATES_PER_ALERT = 5
UPDATED_FOR = timedelta(hours=24)
SENT_WITHIN = timedelta(minutes=30)
PAYLOAD_ITEMS = 5
TITLE_CHARS = 60
REASON_CHARS = 200
ERROR_CHARS = 300

AUTHORS, FLASH = 'authors', 'flash'
GAVE_UP = 'retry window passed'
UNCONFIRMED_NOTE = 'breaking: LLM {}; multi-author bursts alert unconfirmed, flash-only candidates wait'
RETRY_NOTE = 'breaking: LLM confirm failed; candidates are tried again'
ROUND_CAP_NOTE = 'breaking: confirm cap reached; remaining candidates wait a round'
HOUR_CAP_NOTE = 'breaking: unconfirmed alert cap reached; further rule-only bursts wait for the LLM'
ABANDONED_NOTE = 'breaking: an alert could not be sent within its retry window and was abandoned'
PARTLY_SENT_NOTE = 'breaking: an alert did not reach every channel and receiver within its retry window'


@dataclass(frozen=True)
class BreakingPayload:
    alert_id: str
    story: Story
    items: tuple[Item, ...]
    source_names: dict[str, str]
    trigger: str
    at: datetime
    update_text: str = ''


class Sender(Protocol):
    channel: str

    def send(self, payload: BreakingPayload) -> bool: ...


@dataclass(frozen=True)
class _Candidate:
    story: Story
    items: list[Item]
    peak: int
    trigger: str
    since: datetime


def independent(items: Iterable[Item]) -> list[Item]:
    return [i for i in items if not i.retweeted_id]


def peak_authors(items: Iterable[Item], minutes: int) -> int:
    own, window = independent(items), timedelta(minutes=minutes)
    return max((len({author_key(i) for i in own if last.published_at - window < i.published_at <= last.published_at})
                for last in own), default=0)


def _burst_first(items: Sequence[Item], since: datetime) -> list[Item]:
    return sorted(items, key=lambda i: i.published_at < since)


def _title(story: Story, items: Sequence[Item]) -> str:
    summaries = (i.ann.summary_zh for i in items if i.ann)
    texts = (i.title or i.text for i in [*independent(items), *items])
    return clip(next((t for t in (story.title_zh, *summaries, *texts) if t.strip()), story.story_id), TITLE_CHARS)


@dataclass
class _Round:
    db: Database
    settings: IntelSettings
    client: LLMClient
    senders: Sequence[Sender]
    now: datetime
    result: RoundResult = field(default_factory=RoundResult)
    judged: int = 0

    def __post_init__(self):
        self.cfg = self.settings.breaking
        self.burst = timedelta(minutes=self.cfg.window_minutes) + BURST_LAG
        self.sources = {s.key: s for s in find(self.db, Source, {})}
        known_for = timedelta(hours=max(self.settings.story.window_hours, KNOWN_ALERTS_HOURS)) + FLASH_MAX_AGE
        self.alerts: dict[str, Alert] = {}
        for alert in find(self.db, Alert,
                          {'kind': AlertKind.BREAKING.value, 'created_at': {'$gte': self.now - known_for}},
                          sort=[('created_at', 1), ('alert_id', 1)]):
            story = survivor(self.db, Story, story_id=alert.ref_id)
            if story:
                self.alerts.setdefault(story.story_id, alert)

    def each(self, step: Callable[[Any], None], values: Iterable[Any]) -> None:
        for value in values:
            try:
                step(value)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                log.exception('breaking: %s failed', step.__name__)
                self.result.fail(f'{step.__name__}: {type(exc).__name__}: {exc}')

    def payload(self, alert: Alert, update_text: str = '') -> BreakingPayload:
        alerted = get(self.db, Story, story_id=alert.ref_id)
        story = survivor(self.db, Story, story_id=alert.ref_id)
        items = story_items(self.db, story.story_id)
        shown = _burst_first(independent(items) or items, alert.created_at - self.burst)[:PAYLOAD_ITEMS]
        by_authors = peak_authors(items, self.cfg.window_minutes) >= self.cfg.min_authors
        return BreakingPayload(
            alert.alert_id,
            story.model_copy(update={'title_zh': _title(story, items), 'first_seen': alerted.first_seen}), tuple(shown),
            {i.source_key: self.sources[i.source_key].name for i in shown if i.source_key in self.sources},
            AUTHORS if by_authors else FLASH, self.now, update_text)

    def unsent(self) -> list[Alert]:
        return find(self.db, Alert, {'kind': AlertKind.BREAKING.value, 'status': {'$in': ['pending', 'failed']},
                                     'last_error': {'$ne': GAVE_UP}}, sort=[('created_at', 1)])

    def deliver(self, alert: Alert) -> None:
        key = {'alert_id': alert.alert_id}
        if self.now - alert.created_at > SENT_WITHIN:
            set_fields(self.db, Alert, key, status='failed', last_error=GAVE_UP)
            note = PARTLY_SENT_NOTE if alert.reached() else ABANDONED_NOTE
            self.result.fail(note)
            self.result.skip(note)
            return
        payload = self.payload(alert)
        errors = [error for sender in self.senders if sender.channel not in alert.channels
                  and (error := self._send_first(sender, payload))]
        if errors:
            set_fields(self.db, Alert, key, status='failed', last_error='; '.join(errors)[:ERROR_CHARS])
            self.result.fail(f'deliver {alert.alert_id}: {"; ".join(errors)}')
        else:
            set_fields(self.db, Alert, key, status='sent', sent_at=self.now, last_error='')

    def _send_first(self, sender: Sender, payload: BreakingPayload) -> str:
        try:
            if not sender.send(payload):
                return f'{sender.channel}: not sent'
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('breaking alert %s via %s failed', payload.alert_id, sender.channel)
            return f'{sender.channel}: {type(exc).__name__}'
        add_to_set(self.db, Alert, {'alert_id': payload.alert_id}, channels=[sender.channel])
        return ''

    def update(self, alert: Alert, tag: str, text: str) -> None:
        alert = get(self.db, Alert, alert_id=alert.alert_id)
        if len(alert.updates) >= MAX_UPDATES_PER_ALERT or any(u.text.startswith(tag) for u in alert.updates):
            return
        text = f'{tag} {text}'
        add_to_set(self.db, Alert, {'alert_id': alert.alert_id}, updates=[AlertUpdate(at=self.now, text=text)])
        payload = self.payload(alert, text)
        for sender in self.senders:
            if sender.channel in alert.reached():
                self.each(sender.send, [payload])

    def follow(self, story_id: str) -> None:
        alert = self.alerts[story_id]
        if not alert.reached() or self.now - alert.created_at > UPDATED_FOR:
            return
        items = story_items(self.db, story_id)
        event = [i for i in independent(items) if i.published_at >= alert.created_at - self.burst]
        authors = len({author_key(i) for i in event})
        known_then = len({author_key(i) for i in event if i.fetched_at <= alert.created_at})
        passed = [m for m in AUTHOR_MILESTONES if known_then < m <= authors]
        if passed:
            kinds = ', '.join(sorted({source_kind(i) for i in items}))
            self.update(alert, f'[authors>={passed[-1]}]',
                        f'已有 {authors} 位独立作者报道（共 {len(items)} 条，{kinds}）')

    def _flash_stories(self, story_ids: Sequence[str]) -> set[str]:
        flash = [s for s in self.sources.values() if s.flash and s.enabled]
        lists = [s.key.split(':', 1)[1] for s in flash if s.kind == SourceKind.X_LIST]
        found = find(self.db, Item, {
            'story_id': {'$in': list(story_ids)}, 'published_at': {'$gte': self.now - FLASH_MAX_AGE, '$lte': self.now},
            'retweeted_id': None,
            '$or': [{'source_key': {'$in': [s.key for s in flash]}}, {'list_ids': {'$in': lists}}]})
        return {i.story_id for i in found}

    def _to_be_judged(self, story: Story, authors: int) -> bool:
        checked = story.breaking_checked_authors
        if story.breaking_checked_at is None or self.now - story.breaking_checked_at >= JUDGED_AGAIN_AFTER:
            return True
        return story.breaking_check_requests < MAX_JUDGMENTS_PER_STORY and (
            checked < self.cfg.min_authors <= authors or authors >= checked + JUDGED_AGAIN_WITH_MORE_AUTHORS)

    def candidates(self) -> list[_Candidate]:
        stories = [s for s in find(self.db, Story, {
            'last_seen': {'$gte': self.now - max(self.burst, FLASH_MAX_AGE)}, 'merged_into': None, 'breaking': False})
            if s.story_id not in self.alerts]
        flash, out = self._flash_stories([s.story_id for s in stories]), []
        for story in stories:
            if not (story.author_count >= self.cfg.min_authors or story.story_id in flash) or \
                    not self._to_be_judged(story, story.author_count):
                continue
            items = story_items(self.db, story.story_id)
            peak = peak_authors([i for i in items if self.now - self.burst <= i.published_at <= self.now],
                                self.cfg.window_minutes)
            many = peak >= self.cfg.min_authors
            if (many or story.story_id in flash) and self._to_be_judged(story, peak):
                since = self.now - (self.burst if many else FLASH_MAX_AGE)
                out.append(_Candidate(story, _burst_first(items, since), peak, AUTHORS if many else FLASH, since))
        return sorted(out, key=lambda c: (c.trigger != AUTHORS, -c.peak, -c.story.last_seen.timestamp()))

    def _known_events(self) -> list[tuple[datetime, Story]]:
        recent = [(a.created_at, get(self.db, Story, story_id=story_id)) for story_id, a in self.alerts.items()
                  if self.now - a.created_at <= timedelta(hours=KNOWN_ALERTS_HOURS)]
        return sorted(recent, key=lambda pair: pair[0], reverse=True)[:KNOWN_ALERTS_SHOWN]

    def _forget_the_last_episode(self, cand: _Candidate) -> _Candidate:
        checked_at = cand.story.breaking_checked_at
        if checked_at is None or self.now - checked_at < JUDGED_AGAIN_AFTER:
            return cand
        fresh = {'breaking_checked_at': None, 'breaking_checked_authors': 0, 'breaking_check_requests': 0}
        set_fields(self.db, Story, {'story_id': cand.story.story_id}, **fresh)
        return replace(cand, story=cand.story.model_copy(update=fresh))

    def judge(self, cand: _Candidate) -> None:
        cand = self._forget_the_last_episode(cand)
        anns = [i.ann for i in cand.items]
        if all(anns) and not any(a.breaking_candidate for a in anns):
            self._reject(cand)
            return
        if self.judged >= MAX_JUDGMENTS_PER_ROUND:
            self.result.skip(ROUND_CAP_NOTE)
            return
        answer = self.client.generate('breaking_confirm', BreakingVerdict, breaking_prompt(
            cand.story, cand.items, trigger=cand.trigger, since=cand.since, peak=cand.peak,
            window_minutes=self.cfg.window_minutes, recent=self._known_events()), system=SYSTEM)
        if answer.outcome in (Outcome.UNAVAILABLE, Outcome.OVER_BUDGET):
            self.result.skip(UNCONFIRMED_NOTE.format(answer.outcome))
            self._alert_unconfirmed(cand)
            return
        self.judged += 1
        requests = self._count_request(cand.story)
        if answer.ok:
            self._decide(cand, answer.value)
            return
        self.result.skip(RETRY_NOTE)
        log.warning('breaking confirm of %s: %s %s', cand.story.story_id, answer.outcome, answer.error)
        if requests >= MAX_JUDGMENTS_PER_STORY and not self._alert_unconfirmed(cand):
            self._reject(cand)

    def _count_request(self, story: Story) -> int:
        requests = story.breaking_check_requests + 1
        set_fields(self.db, Story, {'story_id': story.story_id}, breaking_check_requests=requests)
        return requests

    def _decide(self, cand: _Candidate, verdict: BreakingVerdict) -> None:
        told = verdict.duplicate_of and survivor(self.db, Story, story_id=verdict.duplicate_of)
        known = self.alerts.get(told.story_id) if told else None
        if verdict.new_event and verdict.market_relevant and not known:
            self._alert(cand, clip(verdict.title_zh, TITLE_CHARS), confirmed_at=self.now,
                        reason=clip(verdict.reason, REASON_CHARS))
            return
        self._reject(cand)
        if known and (verdict.market_relevant or verdict.new_event):
            self.update(known, f'[related {cand.story.story_id}]', f'相关报道：{_title(cand.story, cand.items)}')

    def _reject(self, cand: _Candidate) -> None:
        log.info('breaking candidate %s rejected', cand.story.story_id)
        set_fields(self.db, Story, {'story_id': cand.story.story_id}, breaking_checked_at=self.now,
                   breaking_checked_authors=cand.peak)

    def _alert_unconfirmed(self, cand: _Candidate) -> bool:
        anns = [i.ann for i in cand.items if i.ann]
        families = {FAMILY[source_kind(i)] for i in independent(cand.items) if cand.since <= i.published_at <= self.now}
        strong = cand.peak >= self.cfg.unconfirmed_min_authors or len(families) >= UNCONFIRMED_MIN_FAMILIES
        if cand.trigger != AUTHORS or not strong or (anns and not any(a.market_relevant for a in anns)):
            return False
        last_hour = [get(self.db, Story, story_id=story_id) for story_id, a in self.alerts.items()
                     if self.now - a.created_at <= timedelta(hours=1)]
        if sum(s.breaking_confirmed_at is None for s in last_hour) >= UNCONFIRMED_MAX_PER_HOUR:
            self.result.skip(HOUR_CAP_NOTE)
            return False
        self._alert(cand, title='')
        return True

    def _alert(self, cand: _Candidate, title: str, confirmed_at: datetime | None = None, reason: str = '') -> None:
        story_id = cand.story.story_id
        alert = Alert(alert_id=alert_id(AlertKind.BREAKING, story_id), kind=AlertKind.BREAKING, ref_id=story_id,
                      created_at=self.now)
        self.result.saved += insert_new(self.db, [alert])
        set_fields(self.db, Story, {'story_id': story_id}, breaking=True, breaking_confirmed_at=confirmed_at,
                   breaking_reason=reason, title_zh=cand.story.title_zh or title or _title(cand.story, cand.items))
        self.alerts[story_id] = alert
        self.each(self.deliver, [alert])


def run_breaking_round(db: Database, settings: IntelSettings, client: LLMClient, senders: Sequence[Sender],
                       now: datetime | None = None) -> RoundResult:
    rnd = _Round(db, settings, client, senders, now or utcnow())
    rnd.each(rnd.deliver, rnd.unsent())
    rnd.each(rnd.follow, list(rnd.alerts))
    rnd.each(rnd.judge, rnd.candidates())
    return rnd.result
