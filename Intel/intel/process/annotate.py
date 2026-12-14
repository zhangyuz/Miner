"""LLM annotator (WP2.3): annotate new items through the LLM layer's two-phase Message Batches.

One round = collect, then submit.

Collect: every ``BatchCollect`` the client delivers is written item by item through the store — the
``Annotation`` with its LLM tickers validated against the universe (``Linker``) and merged into
``Item.tickers``, or the failure on ``ann_attempts``/``ann_error`` — and only then acked. Delivery is
at least once, so every write is a replay-safe overwrite or union, and a counted attempt carries the
batch id (``ann_error`` starts with ``[batch_id]``) so a replayed batch does not count it again.

Submit: the newest eligible items (un-annotated, non-blank, published within ``max_age_days``, fewer
than ``max_ann_attempts`` failures, not in flight), text cut to ``max_text_chars``. Quota, budget and
missing-key outcomes end the round quietly; the queue is simply the item collection, so it survives
and resumes next round. Decisions: ``docs/superpowers/plans/2026-12-13-intel-wp2.3.md``.
"""
from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import AnnotateCfg
from intel.contracts import Annotation, Item, MentionSource, RoundResult, TickerMention, utcnow
from intel.llm.base import BatchCollect, ItemAnnotation, LLMClient, Outcome
from intel.process import ticker_data
from intel.process.tickers import Linker
from intel.store import SPECS, add_to_set, find, set_fields

log = logging.getLogger(__name__)

# Submit outcomes that mean "not now": stop quietly, the backlog waits for the next round.
_NOT_NOW = (Outcome.OVER_BUDGET, Outcome.RATE_LIMITED, Outcome.UNAVAILABLE)
# Item results inside an ended batch that are not the item's fault (the batch hit its 24 h expiry
# or was canceled): ``ClaudeClient`` reports them as FAILED with exactly these errors.
_NOT_THE_ITEMS_FAULT = ('expired', 'canceled')


@dataclass
class AnnotateResult(RoundResult):
    """``saved`` = items annotated for the first time this round (a replayed batch adds none)."""
    submitted: int = 0                                   # items sent in new batches
    batches: list[str] = field(default_factory=list)     # ids of the new batches
    failed_items: int = 0                                # results that cost an attempt
    gave_up: int = 0                                     # items that reached max_ann_attempts


# ---------------------------------------------------------------- helpers

def annotation_input(item: Item, cfg: AnnotateCfg) -> Item:
    """The copy of ``item`` that is submitted: text cut to ``max_text_chars`` with a marker saying so.
    The stored item is never changed."""
    if len(item.text) <= cfg.max_text_chars:
        return item
    cut = (f'{item.text[:cfg.max_text_chars]}\n'
           f'[cut: first {cfg.max_text_chars} of {len(item.text)} characters]')
    return item.model_copy(update={'text': cut})


def validate_tickers(ann: Annotation, linker: Linker,
                     rule_tickers: Collection[str] = ()) -> list[TickerMention]:
    """The annotation's tickers that are in the universe, one per symbol, source ``llm``.

    Ticker hints: a listed symbol, else a name the model wrote as a symbol (``GOOGLE``), both with the
    stoplist respected (``SPX``, ``NASDAQ``, ``TRUMP``, ``POWELL`` would otherwise become SPXC, NDAQ,
    DJT, POWL). A symbol that is an English word or acronym (``SYMBOL_STOPLIST``) or a crypto token
    (``CRYPTO_COLLISIONS``: ``$SUI``) counts only if ``rule_tickers`` (the rule linker's result on the
    item) has it too. Entities (people, places, indexes and companies, Chinese names included): looked
    up with the stoplist respected, and only for market-relevant items.
    """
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


def _eligible(settings: IntelSettings, now: datetime) -> dict:
    """Items waiting for annotation (in flight included)."""
    return {'ann': None,
            'linked_at': {'$ne': None},     # the prompt lists the rule linker's tickers
            'ann_attempts': {'$lt': settings.llm_runtime.max_ann_attempts},
            'published_at': {'$gte': now - timedelta(days=settings.annotate.max_age_days)},
            '$or': [{'text': {'$regex': r'\S'}}, {'title': {'$regex': r'\S'}}]}


def annotation_backlog(db: Database, settings: IntelSettings, client: LLMClient | None = None) -> int:
    """Items waiting for annotation. Without ``client``: all of them, in flight included (health).
    With ``client``: only those not in one of its open batches (the enrich chain's trigger)."""
    query = _eligible(settings, utcnow())
    if client is not None:
        flying = client.in_flight()
        if flying:
            query['item_id'] = {'$nin': sorted(flying)}
    # A raw read: the store has no count helper, and find() would load every transcript.
    return db[SPECS[Item].name].count_documents(query)


# ---------------------------------------------------------------- collect

def _record_failure(db: Database, settings: IntelSettings, item: Item, error: str, *,
                    counts: bool, marker: str, result: AnnotateResult) -> None:
    """Note a failed try on an un-annotated item; ``counts`` adds an attempt unless ``marker`` (the
    batch) already did. One atomic write of both fields."""
    if item.ann is not None:
        return                                  # never let a failure touch a stored annotation
    if marker and item.ann_error.startswith(marker):
        return                                  # replayed batch: already recorded
    text = f'{marker} {error}'.strip()[:settings.annotate.error_chars]
    key = {'item_id': item.item_id}
    if not counts:
        set_fields(db, Item, key, ann_error=text)
        return
    attempts = item.ann_attempts + 1
    set_fields(db, Item, key, ann_attempts=attempts, ann_error=text)
    result.failed_items += 1
    if attempts >= settings.llm_runtime.max_ann_attempts:
        result.gave_up += 1
        log.warning('annotate: %s gave up after %d attempts: %s', item.item_id, attempts, text)


def _save_annotation(db: Database, linker: Linker, item: Item, ann: Annotation) -> None:
    """Tickers first, then the annotation: a stored ``ann`` implies its tickers are merged."""
    mentions = validate_tickers(ann, linker, item.tickers)
    key = {'item_id': item.item_id}
    if mentions:
        add_to_set(db, Item, key, tickers=[m.symbol for m in mentions])
        if item.story_id:                       # story tickers are the union of its items'
            from intel.process.stories import refresh_story
            refresh_story(db, item.story_id)
    set_fields(db, Item, key, ann=ann.model_copy(update={'tickers': mentions}), ann_error='')


def _save_batch(db: Database, settings: IntelSettings, linker: Linker, batch: BatchCollect,
                result: AnnotateResult) -> None:
    """Write every result of one batch. Raises on a store error (the batch is then not acked)."""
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
            if item.ann is None:
                result.saved += 1           # a replayed batch rewrites, it does not save anew
            continue
        # A failed batch (expired, lost), transient item errors and expired/canceled requests are
        # not the item's fault: they requeue it without an attempt.
        counts = (batch.status == 'ended' and res.outcome != Outcome.RATE_LIMITED
                  and not (res.outcome == Outcome.FAILED and res.error in _NOT_THE_ITEMS_FAULT))
        _record_failure(db, settings, item, _describe(res), counts=counts, marker=marker,
                        result=result)


def _describe(res: ItemAnnotation) -> str:
    return f'{res.outcome}: {res.error}' if res.error else str(res.outcome)


def _collect(db: Database, settings: IntelSettings, client: LLMClient, linker: Linker,
             result: AnnotateResult) -> None:
    chars = settings.annotate.error_chars
    for batch in client.collect_annotations():
        try:
            _save_batch(db, settings, linker, batch, result)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            # Not acked: the batch is delivered again next round and the writes are replayed.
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


# ---------------------------------------------------------------- submit

def _submit(db: Database, settings: IntelSettings, client: LLMClient, result: AnnotateResult,
            now: datetime) -> None:
    cfg = settings.annotate
    tried: set[str] = set()
    for _ in range(cfg.batches_per_round):
        flying = client.in_flight()
        if len(flying) >= cfg.max_in_flight_items:
            # Stable note text: health mails each distinct skip note once.
            log.info('annotate submit: %d items in flight (max_in_flight_items %d); waiting',
                     len(flying), cfg.max_in_flight_items)
            result.skip('annotate submit: max_in_flight_items in flight; waiting for collection')
            return
        query = _eligible(settings, now)
        query['item_id'] = {'$nin': sorted(flying | tried)}
        items = find(db, Item, query, sort=[('published_at', -1)], limit=settings.llm.batch_size)
        if not items:
            return
        tried.update(it.item_id for it in items)
        sub = client.submit_annotations([annotation_input(it, cfg) for it in items])
        by_id = {it.item_id: it for it in items}
        for failed in sub.failed:           # cannot be submitted at all: a real attempt each round
            if failed.item_id in by_id:
                _record_failure(db, settings, by_id[failed.item_id], f'submit: {_describe(failed)}',
                                counts=True, marker='', result=result)
        if sub.outcome in _NOT_NOW:
            # Stable note (health mails each distinct one once); the details go to the log.
            log.warning('annotate submit: %s (%s); backlog kept', sub.outcome, sub.error)
            result.skip(f'annotate submit: {sub.outcome}; backlog kept')
            return
        if sub.outcome != Outcome.OK:
            result.fail(f'annotate submit: {sub.outcome}: {sub.error}'[:cfg.error_chars])
            return
        if sub.batch_id:
            result.batches.append(sub.batch_id)
            result.submitted += len(sub.item_ids)
            log.info('annotate: batch %s submitted with %d items', sub.batch_id, len(sub.item_ids))


# ---------------------------------------------------------------- the stage

def run_annotate_round(db: Database, settings: IntelSettings, client: LLMClient,
                       linker: Linker) -> AnnotateResult:
    """Collect finished batches (save, then ack), then submit the next batch(es) of the queue."""
    result = AnnotateResult()
    if len(linker.symbols) < settings.tickers.min_universe:
        # Collecting now would ack batches whose tickers all fail validation.
        result.fail(f'ticker universe has {len(linker.symbols)} symbols '
                    f'(< {settings.tickers.min_universe}); nothing collected or submitted')
        return result
    if not client.available:
        # A skip (health mails each distinct note once); the log says it every round.
        note = 'annotate: LLM unavailable (no credentials); backlog kept'
        log.warning(note)
        result.skip(note)
        return result
    now = utcnow()
    _collect(db, settings, client, linker, result)
    _submit(db, settings, client, result, now)
    return result
