"""Collector tasks (queue ``intel_ingest``, concurrency 2). Thin: each runs one round and records health.

Each ``run_*_round`` calls its lane function (imported on first use, so beat and the process worker
never load collector libraries); each takes ``(db, settings)`` and returns a ``RoundResult``
(``saved`` = new items stored).
"""
from __future__ import annotations

from minerworkers import app
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult
from intel.tasks import media, process
from intel.tasks._stage import Round, outcome, run_stage, time_limits


def run_x_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP1.1: one pass over enabled X lists (burner accounts from env ``INTEL_X_ACCOUNTS``;
    none -> ok with a skipped note). twscrape is imported only here, in the ingest worker."""
    from intel.ingest import x  # pylint: disable=import-outside-toplevel
    return x.run_x_round(db, settings)


def run_news_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP1.2: one pass over enabled RSS feeds."""
    from intel.ingest import news  # pylint: disable=import-outside-toplevel
    return news.run_news_round(db, settings)


def run_youtube_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP1.3: new videos of enabled channels + pending transcripts."""
    from intel.ingest import youtube  # pylint: disable=import-outside-toplevel
    return youtube.run_youtube_round(db, settings)


def run_gdelt_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP5.1: daily D-1 GDELT breadth per active theme (``intel.scoring.gdelt_breadth``) through one
    ``intel.ingest.gdelt.GdeltClient`` built from the settings; ``GdeltBlocked``,
    ``GdeltRateLimited`` and ``GdeltDeadlineExceeded`` stop the run and a rerun continues with the themes not yet done."""
    from intel.ingest.gdelt import GdeltClient
    from intel.scoring.gdelt_breadth import run_gdelt_breadth_round
    return run_gdelt_breadth_round(db, settings, GdeltClient(settings))


def _chain_enrich(db: Database, settings: IntelSettings, result: RoundResult) -> None:
    """New items are enriched right away (spec §3.3: embed, tickers, stories, breaking)."""
    if result.saved > 0:
        process.enrich.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


def _chain_videos(db: Database, settings: IntelSettings, result: RoundResult) -> None:
    _chain_enrich(db, settings, result)
    if result.saved > 0:
        media.summarize_videos.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


def _collect(name: str, fn: Round) -> bool | None:
    return outcome(run_stage(name, fn, then=_chain_enrich))


@app.task(ignore_result=True, **time_limits('x'))
def collect_x() -> bool | None:
    return _collect('x', run_x_round)


@app.task(ignore_result=True, **time_limits('news'))
def collect_news() -> bool | None:
    return _collect('news', run_news_round)


@app.task(ignore_result=True, **time_limits('youtube'))
def collect_youtube() -> bool | None:
    return outcome(run_stage('youtube', run_youtube_round, then=_chain_videos))


@app.task(ignore_result=True, **time_limits('gdelt'))
def collect_gdelt() -> bool | None:
    return outcome(run_stage('gdelt', run_gdelt_round))
