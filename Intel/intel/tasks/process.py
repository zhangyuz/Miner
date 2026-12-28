from __future__ import annotations

from celery.exceptions import SoftTimeLimitExceeded
from detonator import get_logger
from pymongo.database import Database

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import RoundResult, utcnow
from intel.health import check_stale, expect_stages, send_outbox
from intel.tasks import _resources
from intel.tasks._resources import linker, llm_client, vector_store
from intel.tasks._stage import Round, chain, late, stage_task

ANNOTATE_WHEN_WAITING = 100
ITEM_VECTOR_DAYS = 60

_logger = get_logger('Intel.tasks.process')


def link_tickers(db: Database, _settings: IntelSettings) -> RoundResult:
    return late('intel.process.tickers:link_items')(db, linker(db))


def embed(db: Database, _settings: IntelSettings) -> RoundResult:
    try:
        result = late('intel.process.embed:embed_pending')(db, _resources.embedder(), vector_store())
    except Exception:
        _resources.drop_vector_store()
        raise
    if not result.ok:
        _resources.drop_vector_store()
    return result


def cluster_stories(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.process.stories:cluster_pending')(db, settings, vector_store())


def breaking(db: Database, settings: IntelSettings) -> RoundResult:
    client = llm_client(db, settings)
    return late('intel.process.breaking:run_breaking_round')(
        db, settings, client, late('intel.deliver.channels:breaking_senders')(db, client))


def _run_stages(db: Database, settings: IntelSettings, stages: tuple[Round, ...]) -> RoundResult:
    out = RoundResult()
    for stage in stages:
        name = stage.__name__
        try:
            got = stage(db, settings)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # pylint: disable=broad-exception-caught
            _logger.exception('%s failed', name)
            out.fail(f'{name}: {type(exc).__name__}: {exc}')
            continue
        out.saved += got.saved
        out.skipped += [f'{name}: {note}' for note in got.skipped]
        for error in got.errors:
            out.fail(f'{name}: {error}')
    return out


ENRICH = (link_tickers, embed, cluster_stories, breaking)


def run_enrich_round(db: Database, settings: IntelSettings) -> RoundResult:
    return _run_stages(db, settings, ENRICH)


def run_annotate_round(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.process.annotate:run_annotate_round')(db, llm_client(db, settings), linker(db))


def run_assign_round(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.themes.assign:run_assign_round')(db, settings, vector_store(), llm_client(db, settings))


def discover(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.themes.discover:run_discover_round')(db, settings, vector_store(), llm_client(db, settings))


def maintain(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.themes.maintain:run_maintain_round')(db, settings, vector_store())


def prune_vectors(_db: Database, _settings: IntelSettings) -> RoundResult:
    deleted = late('intel.store.vectors:prune_items')(vector_store(), ITEM_VECTOR_DAYS, utcnow())
    _logger.info('vector retention: %d item points deleted', deleted)
    return RoundResult()


THEMES = (run_assign_round, discover, maintain, prune_vectors)


def run_discover_round(db: Database, settings: IntelSettings) -> RoundResult:
    return _run_stages(db, settings, THEMES)


def run_premarket_brief(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.deliver.email:run_brief')('premarket', db, settings, llm_client(db, settings))


def run_close_report(db: Database, settings: IntelSettings) -> RoundResult:
    return late('intel.deliver.email:run_brief')('close', db, settings, llm_client(db, settings))


def run_health_round(db: Database, settings: IntelSettings) -> RoundResult:
    now = utcnow()
    expect_stages(db, settings, now)
    check_stale(db, settings, now)
    return RoundResult(saved=send_outbox(db, now))


def _annotate_when_many_wait(db: Database, _result: RoundResult) -> None:
    if late('intel.process.annotate:annotation_backlog')(db, llm_client(db, DEFAULTS)) >= ANNOTATE_WHEN_WAITING:
        chain(annotate)


def _then_close_report(_db: Database, _result: RoundResult) -> None:
    chain(close_report)


enrich = stage_task('process.enrich', 'enrich', run_enrich_round, _annotate_when_many_wait)
annotate = stage_task('process.annotate', 'annotate', run_annotate_round)
assign_themes = stage_task('process.assign_themes', 'assign_themes', run_assign_round)
discover_themes = stage_task('process.discover_themes', 'discover_themes', run_discover_round)
theme_metrics = stage_task('process.theme_metrics', 'theme_metrics',
                           late('intel.scoring.attention:run_theme_metrics_round'))
after_close = stage_task('process.after_close', 'after_close', late('intel.scoring.daily:run_after_close_round'),
                         _then_close_report)
grade_calls = stage_task('process.grade_calls', 'grade_calls', late('intel.evaluate.forward:run_grade_calls_round'))
premarket_brief = stage_task('process.premarket_brief', 'premarket_brief', run_premarket_brief)
close_report = stage_task('process.close_report', 'close_report', run_close_report)
discord_posts = stage_task('process.discord_posts', 'discord_posts', late('intel.deliver.discord:run_discord_round'))
check_health = stage_task('process.check_health', 'health', run_health_round)
