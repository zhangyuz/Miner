from __future__ import annotations

from collections.abc import Callable

from celery.exceptions import SoftTimeLimitExceeded
from detonator import get_logger, send_plain_email
from minerworkers import app
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult, utcnow
from intel.health import (RoundMail, check_settings, check_stale, check_x_query, expect_stages, mail_receivers,
                          resend_skip_notes)
from intel.tasks import _resources
from intel.tasks._stage import NotWired, outcome, run_stage, time_limits

Stage = Callable[[Database, IntelSettings], RoundResult]

_logger = get_logger('Intel.tasks.process')


def link_tickers_stage(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.process.tickers import link_items  # pylint: disable=import-outside-toplevel
    return link_items(db, settings, linker=_resources.linker(db, settings))


def embed_stage(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.process.embed import embed_pending  # pylint: disable=import-outside-toplevel
    embedder = _resources.embedder(settings.embed, settings.runtime.embed_mem_arena)
    try:
        result = embed_pending(db, settings, embedder, _resources.vector_store(settings.embed))
    except Exception:
        _resources.drop_vector_store()
        raise
    if not result.ok:
        _resources.drop_vector_store()
    return result


def stories_stage(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.process.stories import cluster_pending  # pylint: disable=import-outside-toplevel
    return cluster_pending(db, settings, _resources.vector_store(settings.embed))


def breaking_senders(db: Database, settings: IntelSettings) -> list:
    # pylint: disable=import-outside-toplevel
    from intel.deliver.discord import DiscordConfig, DiscordSender
    from intel.deliver.email import EmailSender
    senders = [EmailSender(db, settings)]
    try:
        config = DiscordConfig.from_env()
    except ValueError as exc:
        _logger.error('breaking alerts go by email only: %s', exc)
        return senders
    if config is not None and 'breaking' in config.channels:
        senders.append(DiscordSender(settings, config))
    return senders


def breaking_stage(db: Database, settings: IntelSettings) -> RoundResult:
    # pylint: disable=import-outside-toplevel
    from intel.llm import make_client
    from intel.process import breaking
    return breaking.run_breaking_round(db, settings, make_client(db, settings),
                                       senders=breaking_senders(db, settings))


ENRICH_STAGES: list[tuple[str, Stage]] = [
    ('tickers', link_tickers_stage),
    ('embed', embed_stage),
    ('stories', stories_stage),
    ('breaking', breaking_stage),
]


def _run_stages(db: Database, settings: IntelSettings, chain: str,
                stages: list[tuple[str, Stage]]) -> RoundResult:
    out = RoundResult()
    for name, stage in stages:
        try:
            got = stage(db, settings)
        except NotWired as exc:
            _logger.info('%s stage %s is not wired yet (%s)', chain, name, exc)
            continue
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            _logger.exception('%s stage %s failed', chain, name)
            out.fail(f'{name}: {type(exc).__name__}: {exc}')
            continue
        out.saved += got.saved
        out.skipped.extend(f'{name}: {msg}' for msg in got.skipped)
        if not got.ok:
            for msg in got.errors or ['failed']:
                out.fail(f'{name}: {msg}')
    return out


def run_enrich_round(db: Database, settings: IntelSettings) -> RoundResult:
    return _run_stages(db, settings, 'enrich', ENRICH_STAGES)


def count_annotation_backlog(db: Database, settings: IntelSettings) -> int:
    from intel.llm import make_client
    from intel.process.annotate import annotation_backlog
    client = make_client(db, settings)
    if not client.available:
        return 0
    return annotation_backlog(db, settings, client)


def run_annotate_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.llm import make_client
    from intel.process import annotate as _annotate
    from intel.tasks import _resources
    return _annotate.run_annotate_round(db, settings, make_client(db, settings),
                                        _resources.linker(db, settings))


def run_assign_round(db: Database, settings: IntelSettings) -> RoundResult:
    # pylint: disable=import-outside-toplevel
    from intel.llm import make_client
    from intel.themes import assign
    return assign.run_assign_round(db, settings, _resources.vector_store(settings.embed),
                                   make_client(db, settings))


def discover_stage(db: Database, settings: IntelSettings) -> RoundResult:
    # pylint: disable=import-outside-toplevel
    from intel.llm import make_client
    from intel.themes import discover
    return discover.run_discover_round(db, settings, _resources.vector_store(settings.embed),
                                       make_client(db, settings))


def maintain_stage(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.themes import maintain  # pylint: disable=import-outside-toplevel
    return maintain.run_maintain_round(db, settings, _resources.vector_store(settings.embed))


def vector_retention_stage(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.store import vectors  # pylint: disable=import-outside-toplevel
    deleted = vectors.prune_items(_resources.vector_store(settings.embed),
                                  retention_days=settings.embed.item_retention_days, now=utcnow())
    _logger.info('vector retention: %d item points deleted', deleted)
    return RoundResult()


THEME_STAGES: list[tuple[str, Stage]] = [
    ('discover', discover_stage),
    ('maintain', maintain_stage),
    ('vector_retention', vector_retention_stage),
]


def run_discover_round(db: Database, settings: IntelSettings) -> RoundResult:
    return _run_stages(db, settings, 'themes', THEME_STAGES)


def run_theme_metrics_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.scoring import attention
    return attention.run_theme_metrics_round(db, settings)


def run_after_close_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.scoring import daily
    return daily.run_after_close_round(db, settings)


def run_grade_calls_round(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.evaluate import forward
    return forward.run_grade_calls_round(db, settings)


def run_premarket_brief(db: Database, settings: IntelSettings) -> RoundResult:
    from detonator import send_html_email  # pylint: disable=import-outside-toplevel
    from intel.deliver import email  # pylint: disable=import-outside-toplevel
    from intel.llm import make_client  # pylint: disable=import-outside-toplevel
    return email.run_premarket_brief(db, settings, make_client(db, settings), send_html_email)


def run_close_report(db: Database, settings: IntelSettings) -> RoundResult:
    from detonator import send_html_email  # pylint: disable=import-outside-toplevel
    from intel.deliver import email  # pylint: disable=import-outside-toplevel
    from intel.llm import make_client  # pylint: disable=import-outside-toplevel
    return email.run_close_report(db, settings, make_client(db, settings), send_html_email)


def run_health_round(db: Database, settings: IntelSettings) -> RoundResult:
    now, receivers, send = utcnow(), mail_receivers(), RoundMail.of(send_plain_email, settings)
    expect_stages(db, settings, now)
    alerts = [alert for check in (check_stale, check_settings, check_x_query, resend_skip_notes)
              for alert in check(db, settings, now, send=send, receivers=receivers)]
    return RoundResult(saved=len(alerts))


def run_discord_posts(db: Database, settings: IntelSettings) -> RoundResult:
    from intel.deliver import discord  # pylint: disable=import-outside-toplevel
    return discord.run_discord_round(db, settings)


def _chain_annotate(db: Database, settings: IntelSettings, result: RoundResult) -> None:
    if count_annotation_backlog(db, settings) >= settings.cadence.annotate_backlog:
        annotate.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


def _chain_close_report(_db: Database, settings: IntelSettings, _result: RoundResult) -> None:
    close_report.apply_async(expires=settings.runtime.chain_expires_minutes * 60)


@app.task(ignore_result=True, **time_limits('enrich'))
def enrich() -> bool | None:
    return outcome(run_stage('enrich', run_enrich_round, then=_chain_annotate))


@app.task(ignore_result=True, **time_limits('annotate'))
def annotate() -> bool | None:
    return outcome(run_stage('annotate', run_annotate_round))


@app.task(ignore_result=True, **time_limits('assign_themes'))
def assign_themes() -> bool | None:
    return outcome(run_stage('assign_themes', run_assign_round))


@app.task(ignore_result=True, **time_limits('discover_themes'))
def discover_themes() -> bool | None:
    return outcome(run_stage('discover_themes', run_discover_round))


@app.task(ignore_result=True, **time_limits('theme_metrics'))
def theme_metrics() -> bool | None:
    return outcome(run_stage('theme_metrics', run_theme_metrics_round))


@app.task(ignore_result=True, **time_limits('after_close'))
def after_close() -> bool | None:
    return outcome(run_stage('after_close', run_after_close_round, then=_chain_close_report))


@app.task(ignore_result=True, **time_limits('grade_calls'))
def grade_calls() -> bool | None:
    return outcome(run_stage('grade_calls', run_grade_calls_round))


@app.task(ignore_result=True, **time_limits('premarket_brief'))
def premarket_brief() -> bool | None:
    return outcome(run_stage('premarket_brief', run_premarket_brief))


@app.task(ignore_result=True, **time_limits('close_report'))
def close_report() -> bool | None:
    return outcome(run_stage('close_report', run_close_report))


@app.task(ignore_result=True, **time_limits('discord_posts'))
def discord_posts() -> bool | None:
    return outcome(run_stage('discord_posts', run_discord_posts))


@app.task(ignore_result=True, **time_limits('health'))
def check_health() -> bool | None:
    return outcome(run_stage('health', run_health_round))
