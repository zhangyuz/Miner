from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.contracts import Annotation, Item, MentionSource, RoundResult, TickerMention, utcnow
from intel.llm.base import BatchCollect, ItemAnnotation, LLMClient, Outcome
from intel.process import ticker_data
from intel.process.stories import refresh_story
from intel.process.tickers import MIN_UNIVERSE, Linker
from intel.store import add_to_set, count, find, set_fields

log = logging.getLogger(__name__)

BATCH_SIZE = 100
BATCHES_PER_ROUND = 1
MAX_ATTEMPTS = 3
MAX_TEXT_CHARS = 6000
MAX_AGE_DAYS = 14
ERROR_CHARS = 300
MAX_IN_FLIGHT_ITEMS = 300
SLOW_BATCH_HOURS = 6

_OUTCOMES_THAT_WAIT_FOR_NEXT_ROUND = (Outcome.OVER_BUDGET, Outcome.RATE_LIMITED, Outcome.UNAVAILABLE)
_BATCH_EXPIRED_OR_CANCELED_ERRORS = ('expired', 'canceled')


@dataclass
class AnnotateResult(RoundResult):
    submitted: int = 0
    batches: list[str] = field(default_factory=list)
    failed_items: int = 0
    gave_up: int = 0


def annotation_input(item: Item) -> Item:
    if len(item.text) <= MAX_TEXT_CHARS:
        return item
    cut = (f'{item.text[:MAX_TEXT_CHARS]}\n'
           f'[cut: first {MAX_TEXT_CHARS} of {len(item.text)} characters]')
    return item.model_copy(update={'text': cut})


def validate_tickers(ann: Annotation, linker: Linker,
                     rule_tickers: Collection[str] = ()) -> list[TickerMention]:
    """The stoplist comes first: ``SPX``, ``NASDAQ``, ``TRUMP`` and ``POWELL`` would become SPXC, NDAQ, DJT and POWL."""
    out: dict[str, TickerMention] = {}
    rule = set(rule_tickers)
    for hint in ann.tickers:
        symbol = linker.canonical(hint.symbol) or linker.lookup_name(hint.symbol)
        if not symbol or symbol in out:
            continue
        risky = {hint.symbol, symbol} & (ticker_data.SYMBOL_STOPLIST | ticker_data.CRYPTO_COLLISIONS)
        if risky and symbol not in rule:
            continue
        out[symbol] = TickerMention(symbol=symbol, source=MentionSource.LLM, stance=hint.stance)
    if ann.market_relevant:
        for name in ann.entities:
            symbol = linker.lookup_name(name)
            if symbol and symbol not in out:
                out[symbol] = TickerMention(symbol=symbol, source=MentionSource.LLM)
    return list(out.values())


def _eligible(now: datetime) -> dict:
    return {'ann': None,
            'linked_at': {'$ne': None},
            'ann_attempts': {'$lt': MAX_ATTEMPTS},
            'published_at': {'$gte': now - timedelta(days=MAX_AGE_DAYS)},
            '$or': [{'text': {'$regex': r'\S'}}, {'title': {'$regex': r'\S'}}]}


def annotation_backlog(db: Database, client: LLMClient) -> int:
    if not client.available:
        return 0
    return count(db, Item, {**_eligible(utcnow()), 'item_id': {'$nin': sorted(client.in_flight())}})


def _record_failure(db: Database, item: Item, error: str, *,
                    counts: bool, marker: str, result: AnnotateResult) -> None:
    if item.ann is not None:
        return
    replayed_batch_already_recorded = marker and item.ann_error.startswith(marker)
    if replayed_batch_already_recorded:
        return
    text = f'{marker} {error}'.strip()[:ERROR_CHARS]
    key = {'item_id': item.item_id}
    if not counts:
        set_fields(db, Item, key, ann_error=text)
        return
    attempts = item.ann_attempts + 1
    set_fields(db, Item, key, ann_attempts=attempts, ann_error=text)
    result.failed_items += 1
    if attempts >= MAX_ATTEMPTS:
        result.gave_up += 1
        log.warning('annotate: %s gave up after %d attempts: %s', item.item_id, attempts, text)


def _save_annotation(db: Database, linker: Linker, item: Item, ann: Annotation) -> None:
    mentions = validate_tickers(ann, linker, item.tickers)
    key = {'item_id': item.item_id}
    if mentions:
        add_to_set(db, Item, key, tickers=[m.symbol for m in mentions])
        if item.story_id:
            refresh_story(db, item.story_id)
    set_fields(db, Item, key, ann=ann.model_copy(update={'tickers': mentions}), ann_error='')


def _save_batch(db: Database, linker: Linker, batch: BatchCollect,
                result: AnnotateResult) -> None:
    ids = sorted({r.item_id for r in batch.results})
    items = {it.item_id: it for it in find(db, Item, {'item_id': {'$in': ids}})}
    marker = f'[{batch.batch_id}]'
    for res in batch.results:
        item = items.get(res.item_id)
        if item is None:
            log.warning('annotate: batch %s returned unknown item %s', batch.batch_id, res.item_id)
            continue
        if batch.status == 'ended' and res.outcome == Outcome.OK and res.annotation is not None:
            _save_annotation(db, linker, item, res.annotation)
            first_annotation = item.ann is None
            if first_annotation:
                result.saved += 1
            continue
        counts = (batch.status == 'ended' and res.outcome != Outcome.RATE_LIMITED
                  and not (res.outcome == Outcome.FAILED and res.error in _BATCH_EXPIRED_OR_CANCELED_ERRORS))
        _record_failure(db, item, _describe(res), counts=counts, marker=marker,
                        result=result)


def _describe(res: ItemAnnotation) -> str:
    return f'{res.outcome}: {res.error}' if res.error else str(res.outcome)


def _collect(db: Database, client: LLMClient, linker: Linker,
             result: AnnotateResult) -> None:
    chars = ERROR_CHARS
    for batch in client.collect_annotations():
        if batch.status == 'unsettled':
            result.fail(f'batch {batch.batch_id}: unsettled: {batch.error}'[:chars])
            continue
        try:
            _save_batch(db, linker, batch, result)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('annotate: saving batch %s failed', batch.batch_id)
            result.fail(f'batch {batch.batch_id}: save: {type(exc).__name__}: {exc}'[:chars])
            continue
        if batch.status != 'ended':
            log.warning('annotate: batch %s failed (%s); its items return to the queue',
                        batch.batch_id, batch.error)
            continue
        try:
            if not client.ack(batch.batch_id):
                result.fail(f'batch {batch.batch_id}: ack refused')
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.exception('annotate: ack of batch %s failed', batch.batch_id)
            result.fail(f'batch {batch.batch_id}: ack: {type(exc).__name__}: {exc}'[:chars])


def _submit(db: Database, client: LLMClient, result: AnnotateResult, now: datetime) -> None:
    tried: set[str] = set()
    for _ in range(BATCHES_PER_ROUND):
        flying = client.in_flight()
        if len(flying) >= MAX_IN_FLIGHT_ITEMS:
            log.info('annotate submit: %d items in flight (max_in_flight_items %d); waiting',
                     len(flying), MAX_IN_FLIGHT_ITEMS)
            since = client.in_flight_since()
            if since is not None and now - since > timedelta(hours=SLOW_BATCH_HOURS):
                result.skip(f'annotate submit: new items wait for a batch that Claude has been working on for more '
                            f'than {SLOW_BATCH_HOURS} hours')
            return
        query = _eligible(now)
        query['item_id'] = {'$nin': sorted(flying | tried)}
        items = find(db, Item, query, sort=[('published_at', -1)], limit=BATCH_SIZE)
        if not items:
            return
        tried.update(it.item_id for it in items)
        sub = client.submit_annotations([annotation_input(it) for it in items])
        by_id = {it.item_id: it for it in items}
        for unsubmittable in sub.failed:
            if unsubmittable.item_id in by_id:
                _record_failure(db, by_id[unsubmittable.item_id],
                                f'submit: {_describe(unsubmittable)}', counts=True, marker='', result=result)
        if sub.outcome in _OUTCOMES_THAT_WAIT_FOR_NEXT_ROUND:
            log.warning('annotate submit: %s (%s); backlog kept', sub.outcome, sub.error)
            result.skip(f'annotate submit: {sub.outcome}; backlog kept')
            return
        if sub.outcome != Outcome.OK:
            result.fail(f'annotate submit: {sub.outcome}: {sub.error}'[:ERROR_CHARS])
            return
        if sub.batch_id:
            result.batches.append(sub.batch_id)
            result.submitted += len(sub.item_ids)
            log.info('annotate: batch %s submitted with %d items', sub.batch_id, len(sub.item_ids))


def run_annotate_round(db: Database, client: LLMClient,
                       linker: Linker) -> AnnotateResult:
    result = AnnotateResult()
    if len(linker.symbols) < MIN_UNIVERSE:
        result.fail(f'ticker universe has {len(linker.symbols)} symbols '
                    f'(< {MIN_UNIVERSE}); nothing collected or submitted')
        return result
    if not client.available:
        note = 'annotate: LLM unavailable (no credentials); backlog kept'
        log.warning(note)
        result.skip(note)
        return result
    now = utcnow()
    _collect(db, client, linker, result)
    _submit(db, client, result, now)
    return result
