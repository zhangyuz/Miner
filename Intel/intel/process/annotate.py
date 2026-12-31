from __future__ import annotations

import logging
import time
from collections.abc import Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import partial
from itertools import batched

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.contracts import Annotation, Desk, Item, MentionSource, RoundResult, TickerMention, utcnow
from intel.llm.base import MUST_WAIT, LLMClient, LlmResult, Outcome
from intel.process import ticker_data
from intel.process.annotation import (ANNOTATE_SYSTEM, CHART_RULES, AnnotationOut, ChartAnnotationOut, annotate_user,
                                      chart_text, to_annotation)
from intel.process.charts import pictures_of
from intel.process.linked_pages import with_linked_pages
from intel.process.stories import refresh_story
from intel.process.tickers import MIN_UNIVERSE, Linker, words_of
from intel.sources import desk_of, desks_of_lists
from intel.store import find, set_fields

log = logging.getLogger(__name__)

ITEMS_PER_ROUND = 100
AT_ONCE = 8
MAX_ATTEMPTS = 3
MAX_TEXT_CHARS = 6000
MAX_AGE_DAYS = 14
ERROR_CHARS = 300
LONGEST_S = 120
SLOW_NOTE = 'slow answers; the rest waits for the next round'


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
        risky = {hint.symbol, symbol} & (ticker_data.SYMBOL_STOPLIST | ticker_data.CRYPTO_COLLISIONS
                                         | ticker_data.FUTURES | linker.funds)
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


def _ask(client: LLMClient, company_of: Mapping[str, str], desks: Mapping[str, Desk],
         item: Item) -> LlmResult[AnnotationOut]:
    prompt = annotate_user(annotation_input(item), company_of)
    pictures = () if item.ann_attempts or desk_of(item, desks) == 'news' else pictures_of(item)
    if pictures:
        answer = client.generate('annotate', ChartAnnotationOut, prompt, system=ANNOTATE_SYSTEM + CHART_RULES,
                                 pictures=pictures)
        if answer.outcome is not Outcome.FAILED:
            return answer
    return client.generate('annotate', AnnotationOut, prompt, system=ANNOTATE_SYSTEM)


def _record_failure(db: Database, item: Item, error: str) -> None:
    attempts = item.ann_attempts + 1
    set_fields(db, Item, {'item_id': item.item_id}, ann_attempts=attempts, ann_error=error[:ERROR_CHARS])
    if attempts >= MAX_ATTEMPTS:
        log.warning('annotate: %s gave up after %d attempts: %s', item.item_id, attempts, error)


def _not_meant(linker: Linker, item: Item, wrong_tickers: Collection[str]) -> set[str]:
    wrong = {linker.canonical(symbol) for symbol in wrong_tickers} & set(item.tickers)
    return wrong & linker.guessed(words_of(item)) if wrong else wrong


def _save_annotation(db: Database, linker: Linker, item: Item, ann: Annotation, wrong: Collection[str],
                     chart: str) -> None:
    mentions = [m for m in validate_tickers(ann, linker, item.tickers) if m.symbol not in wrong]
    tickers = list(dict.fromkeys([*(t for t in item.tickers if t not in wrong), *(m.symbol for m in mentions)]))
    key = {'item_id': item.item_id}
    if tickers != item.tickers:
        set_fields(db, Item, key, tickers=tickers)
    if item.story_id:
        refresh_story(db, item.story_id)
    set_fields(db, Item, key, ann=ann.model_copy(update={'tickers': mentions}), chart_zh=chart, ann_error='')


def _save(db: Database, linker: Linker, item: Item, answer: LlmResult[AnnotationOut]) -> bool:
    if not answer.ok:
        _record_failure(db, item, f'{answer.outcome}: {answer.error}')
        return False
    try:
        ann = to_annotation(answer.value, model=answer.model, now=utcnow())
        wrong = _not_meant(linker, item, answer.value.wrong_tickers)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _record_failure(db, item, f'unusable output: {exc}')
        return False
    _save_annotation(db, linker, item, ann, wrong, chart_text(answer.value))
    return True


def _stopped(answers: Sequence[LlmResult], result: RoundResult) -> bool:
    limits = {a.outcome for a in answers if a.outcome in MUST_WAIT}
    for outcome in limits:
        result.skip(f'{outcome}; the rest waits for the next round')
    return bool(limits) or not any(a.answered for a in answers)


def run_annotate_round(db: Database, client: LLMClient, linker: Linker) -> RoundResult:
    result = RoundResult()
    if len(linker.symbols) < MIN_UNIVERSE:
        result.fail(f'ticker universe has {len(linker.symbols)} symbols (< {MIN_UNIVERSE}); nothing annotated')
        return result
    now = utcnow()
    waiting = with_linked_pages(
        db, find(db, Item, _eligible(now), sort=[('published_at', -1)], limit=ITEMS_PER_ROUND), now)
    end, answered = time.monotonic() + LONGEST_S, False
    ask = partial(_ask, client, linker.company_of, desks_of_lists(db))
    with ThreadPoolExecutor(AT_ONCE) as pool:
        for items in batched(waiting, AT_ONCE):
            if time.monotonic() >= end:
                result.skip(SLOW_NOTE)
                break
            answers = list(pool.map(ask, items))
            answered = answered or any(a.answered for a in answers)
            for item, answer in zip(items, answers, strict=True):
                if answer.answered or (answer.outcome is Outcome.FAILED and answered):
                    result.saved += _save(db, linker, item, answer)
            if _stopped(answers, result):
                break
    if waiting and not answered and not result.skipped:
        result.fail(answers[0].error)
    return result
