"""Processing tasks (queue ``intel_process``, concurrency 1). Thin: each runs one round and records health.

The ``run_*`` placeholders are where the integrator connects the lane functions; each takes
``(db, settings)`` and returns a ``RoundResult``.
"""
from __future__ import annotations

from minerworkers import app
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult, utcnow
from intel.health import check_stale, mail_receivers
from intel.tasks._stage import NotWired, outcome, run_stage


def run_enrich_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP2.1 embed → WP2.2 link tickers → WP3.1 cluster stories → WP3.2 breaking rule/confirm,
    each over its backlog marker (``embedded_at``, ``linked_at``, ``story_id``)."""
    raise NotWired('WP2.1/2.2/3.1/3.2 enrichment')


def count_annotation_backlog(db: Database, settings: IntelSettings) -> int:
    """WP2.3: items waiting for annotation and not in an in-flight batch (else every enrich
    round would enqueue another annotate while a batch runs)."""
    raise NotWired('WP2.3 annotation backlog')


def run_annotate_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP2.3 ``intel.process.annotate``: submit/collect Message Batches of un-annotated items."""
    raise NotWired('WP2.3 annotator')


def run_assign_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP4.1 ``intel.themes.assign``: stories → themes by centroid similarity."""
    raise NotWired('WP4.1 theme assignment')


def run_discover_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP4.2 ``intel.themes.discover`` (+ WP4.3 maintenance): cluster unassigned stories, name themes."""
    raise NotWired('WP4.2 theme discovery')


def run_theme_metrics_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP5.1 ``intel.scoring.attention``: hourly theme metrics."""
    raise NotWired('WP5.1 attention metrics')


def run_after_close_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP5.2–5.4: basket/price confirmation, lifecycle stage, rise/fade scores, calls."""
    raise NotWired('WP5.2-5.4 after-close scoring')


def run_grade_calls_round(db: Database, settings: IntelSettings) -> RoundResult:
    """WP6.1 ``intel.evaluate.forward``: 5/20-day excess returns of past calls."""
    raise NotWired('WP6.1 forward grading')


def run_premarket_brief(db: Database, settings: IntelSettings) -> RoundResult:
    """WP7.1 ``intel.deliver.email``: pre-market brief."""
    raise NotWired('WP7.1 pre-market brief')


def run_close_report(db: Database, settings: IntelSettings) -> RoundResult:
    """WP7.1 ``intel.deliver.email``: close report."""
    raise NotWired('WP7.1 close report')


def run_health_round(db: Database, settings: IntelSettings) -> RoundResult:
    alerts = check_stale(db, settings, utcnow(), receivers=mail_receivers())
    return RoundResult(saved=len(alerts))


def _chain_annotate(db: Database, settings: IntelSettings, result: RoundResult) -> None:
    """Spec §3.3: annotate every 15 minutes, or at once when the backlog reaches the batch size."""
    if count_annotation_backlog(db, settings) >= settings.cadence.annotate_backlog:
        annotate.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


@app.task(ignore_result=True)
def enrich() -> bool | None:
    return outcome(run_stage('enrich', run_enrich_round, then=_chain_annotate))


@app.task(ignore_result=True)
def annotate() -> bool | None:
    return outcome(run_stage('annotate', run_annotate_round))


@app.task(ignore_result=True)
def assign_themes() -> bool | None:
    return outcome(run_stage('assign_themes', run_assign_round))


@app.task(ignore_result=True)
def discover_themes() -> bool | None:
    return outcome(run_stage('discover_themes', run_discover_round))


@app.task(ignore_result=True)
def theme_metrics() -> bool | None:
    return outcome(run_stage('theme_metrics', run_theme_metrics_round))


@app.task(ignore_result=True)
def after_close() -> bool | None:
    return outcome(run_stage('after_close', run_after_close_round))


@app.task(ignore_result=True)
def grade_calls() -> bool | None:
    return outcome(run_stage('grade_calls', run_grade_calls_round))


@app.task(ignore_result=True)
def premarket_brief() -> bool | None:
    return outcome(run_stage('premarket_brief', run_premarket_brief))


@app.task(ignore_result=True)
def close_report() -> bool | None:
    return outcome(run_stage('close_report', run_close_report))


@app.task(ignore_result=True)
def check_health() -> bool | None:
    return outcome(run_stage('health', run_health_round))
