"""Collector tasks (queue ``intel_ingest``, concurrency 2). Thin: each runs one round and records health.

The ``run_*_round`` placeholders are where the integrator connects the lane functions; each takes
``(db, settings)`` and returns a ``RoundResult`` (``saved`` = new items stored).
"""
from __future__ import annotations

from minerworkers import app
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult
from intel.tasks import process
from intel.tasks._stage import NotWired, Round, outcome, run_stage


def run_x_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP1.1 ``intel.ingest.x``: one pass over enabled X lists (twscrape is async: wrap it in
    ``asyncio.run`` with accounts from env ``INTEL_X_ACCOUNTS``)."""
    raise NotWired('WP1.1 X collector')


def run_news_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP1.2 ``intel.ingest.news``: one pass over enabled RSS feeds."""
    raise NotWired('WP1.2 RSS collector')


def run_youtube_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP1.3 ``intel.ingest.youtube``: new videos of enabled channels + pending transcripts."""
    raise NotWired('WP1.3 YouTube collector')


def run_gdelt_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP1.4 ``intel.ingest.gdelt``: hourly attention volume for active themes' queries."""
    raise NotWired('WP1.4 GDELT client')


def _chain_enrich(db: Database, settings: IntelSettings, result: RoundResult) -> None:
    """New items are enriched right away (spec §3.3: embed, tickers, stories, breaking)."""
    if result.saved > 0:
        process.enrich.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


def _collect(name: str, fn: Round) -> bool | None:
    return outcome(run_stage(name, fn, then=_chain_enrich))


@app.task(ignore_result=True)
def collect_x() -> bool | None:
    return _collect('x', run_x_round)


@app.task(ignore_result=True)
def collect_news() -> bool | None:
    return _collect('news', run_news_round)


@app.task(ignore_result=True)
def collect_youtube() -> bool | None:
    return _collect('youtube', run_youtube_round)


@app.task(ignore_result=True)
def collect_gdelt() -> bool | None:
    return outcome(run_stage('gdelt', run_gdelt_round))
