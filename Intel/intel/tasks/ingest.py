from __future__ import annotations

from minerworkers import app
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult
from intel.tasks import media, process
from intel.tasks._stage import Round, outcome, run_stage, time_limits


def run_x_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.ingest import x  # pylint: disable=import-outside-toplevel
    return x.run_x_round(db, settings)


def run_news_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.ingest import news  # pylint: disable=import-outside-toplevel
    return news.run_news_round(db, settings)


def run_youtube_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.ingest import youtube  # pylint: disable=import-outside-toplevel
    return youtube.run_youtube_round(db, settings)


def run_gdelt_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.ingest.gdelt import GdeltClient
    from intel.scoring.gdelt_breadth import run_gdelt_breadth_round
    return run_gdelt_breadth_round(db, settings, GdeltClient(settings))


def _chain_enrich(db: Database, settings: IntelSettings, result: RoundResult) -> None:
    if result.saved > 0:
        process.enrich.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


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
    return outcome(run_stage('youtube', run_youtube_round, then=media.chain_new_videos))


@app.task(ignore_result=True, **time_limits('gdelt'))
def collect_gdelt() -> bool | None:
    return outcome(run_stage('gdelt', run_gdelt_round))
