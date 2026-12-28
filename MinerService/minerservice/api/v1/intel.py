"""Market intel endpoints (read-only): /api/v1/intel/*

Reads the intel collections through ``dataminer.intel_read`` (never the ``intel`` package, which would
pull the embedding and LLM libraries into this image). Search is keyword search, not semantic: the
embedding model may only run in miner-intel (WP7.3 plan, decision 2).

Intel data is private. The service is reachable on loopback only, its answers carry no CORS header (so a
page on another origin cannot read them) and ``trusted_host`` refuses a Host outside ``INTEL_ALLOWED_HOSTS``
(DNS rebinding: a page whose own name resolves to 127.0.0.1). ``exposure_tripwire`` is NOT access
control: it only catches the accidental case of the API being published through a Cloudflare Tunnel
before Cloudflare Access is in front of it (WP7.3 plan, decision 8). A client that adds the Access header
itself passes; real protection is Access plus JWT validation (docs/TODO.md, cloudflare-tunnel).
"""

import os
from datetime import date, datetime
from typing import Optional

from dataminer import intel_read as ir
from detonator import make_db_connection
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from mongoengine.connection import get_db
from pymongo.database import Database


def exposure_tripwire(request: Request) -> None:
    """403 when a request came through a Cloudflare Tunnel (``cf-connecting-ip``) without any
    ``cf-access-jwt-assertion`` header. Checks header presence only; the JWT is not validated."""
    if 'cf-connecting-ip' in request.headers and 'cf-access-jwt-assertion' not in request.headers:
        raise HTTPException(status_code=403, detail='intel is private: use Cloudflare Access')


MOUNT_PATH = '/api/v1/intel'
ALLOWED_HOSTS_ENV = 'INTEL_ALLOWED_HOSTS'
DEFAULT_ALLOWED_HOSTS = frozenset({'localhost', '127.0.0.1', '::1', 'miner', 'minerservice', 'miner-service'})


def allowed_hosts() -> frozenset[str]:
    """Host names from ``INTEL_ALLOWED_HOSTS`` (comma separated), else the loopback and compose names."""
    configured = {h.strip().lower() for h in os.environ.get(ALLOWED_HOSTS_ENV, '').split(',') if h.strip()}
    return frozenset(configured) or DEFAULT_ALLOWED_HOSTS


def host_name(host_header: str) -> str:
    """The name part of a Host header: ``[::1]:3080`` -> ``::1``, ``localhost:80`` -> ``localhost``."""
    host = host_header.strip().lower()
    if host.startswith('['):
        return host[1:host.index(']')] if ']' in host else host
    return host.rsplit(':', 1)[0] if host.count(':') == 1 else host


def trusted_host(request: Request) -> None:
    """400 when the Host header names a host outside ``allowed_hosts()``."""
    if host_name(request.headers.get('host', '')) not in allowed_hosts():
        raise HTTPException(status_code=400, detail='Invalid host header')


def intel_db() -> Database:
    """The default Miner database (the intel collections live there). Tests override this dependency.
    Any failure to connect (pymongo or mongoengine, as in market_data) is a 503."""
    try:
        make_db_connection()
        return get_db()
    except Exception as error:
        raise HTTPException(status_code=503, detail='intel database unavailable') from error


router = APIRouter(prefix='/intel', tags=['intel'],
                   dependencies=[Depends(exposure_tripwire), Depends(trusted_host)])

Limit = Query(ir.limits.DEFAULT_LIMIT, ge=1, le=ir.limits.MAX_LIMIT)
ThemeIdPath = Path(pattern=f'^{ir.THEME_ID.pattern}$')
StoryIdPath = Path(pattern=f'^{ir.STORY_ID.pattern}$')


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ir.InvalidQuery as error:
        raise HTTPException(status_code=422, detail={'field': error.field, 'message': error.message}) from error
    except ir.DeadlineExceeded as error:
        raise HTTPException(status_code=504, detail='intel query exceeded its time limit') from error
    except ir.Unavailable as error:
        raise HTTPException(status_code=503, detail='intel database unavailable') from error


def _found(value, what: str):
    if value is None:
        raise HTTPException(status_code=404, detail=f'{what} not found')
    return value


@router.get('/items', response_model=ir.ItemPage, description=(
    'Browse (default): newest source time first, page with next_cursor as before/before_id. '
    'Poll: give fetched_since (+ fetched_since_id) to get items stored after it, oldest first; this also '
    'returns late arrivals whose source time is old. Text is cut in lists.'))
def get_items(kind: Optional[str] = Query(None, description='tweet | video | news'),
              ticker: Optional[str] = None,
              since: Optional[datetime] = Query(None, description='published after (exclusive)'),
              before: Optional[datetime] = Query(None, description='browse cursor: next_cursor.at'),
              before_id: Optional[str] = Query(None, description='browse cursor: next_cursor.item_id'),
              fetched_since: Optional[datetime] = Query(None, description='poll cursor: next_cursor.at'),
              fetched_since_id: Optional[str] = Query(None, description='poll cursor: next_cursor.item_id'),
              limit: int = Limit, db: Database = Depends(intel_db)) -> ir.ItemPage:
    if fetched_since is None and fetched_since_id is None:
        return _call(ir.latest_items, db, kind=kind, ticker=ticker, since=since, before=before,
                     before_id=before_id, limit=limit)
    if any(v is not None for v in (since, before, before_id)):
        raise HTTPException(status_code=422, detail={'field': 'fetched_since',
                                                     'message': 'polling cannot be combined with since/before'})
    if fetched_since is None:
        raise HTTPException(status_code=422, detail={'field': 'fetched_since_id', 'message': 'needs fetched_since'})
    return _call(ir.items_fetched_since, db, fetched_since=fetched_since, fetched_since_id=fetched_since_id,
                 kind=kind, ticker=ticker, limit=limit)


@router.get('/stories', response_model=ir.StoryList, description='Most recently active stories first')
def get_stories(since: Optional[datetime] = None, ticker: Optional[str] = None,
                theme_id: Optional[str] = None, breaking: Optional[bool] = None,
                limit: int = Limit, db: Database = Depends(intel_db)) -> ir.StoryList:
    return ir.StoryList(stories=_call(ir.list_stories, db, since=since, ticker=ticker, theme_id=theme_id,
                                      breaking=breaking, limit=limit))


@router.get('/stories/{story_id}', response_model=ir.StoryDetail, description='A story with its items')
def get_story(story_id: str = StoryIdPath, db: Database = Depends(intel_db)) -> ir.StoryDetail:
    return _found(_call(ir.story_detail, db, story_id), 'story')


@router.get('/themes', response_model=ir.ThemeList, description='Themes, most recently active first')
def get_themes(status: Optional[str] = Query('active', description='active | dormant | merged | all'),
               stage: Optional[str] = None,
               limit: int = Query(ir.limits.DEFAULT_THEMES, ge=1, le=ir.limits.MAX_LIMIT),
               db: Database = Depends(intel_db)) -> ir.ThemeList:
    return ir.ThemeList(themes=_call(ir.list_themes, db, status=None if status == 'all' else status,
                                     stage=stage, limit=limit))


@router.get('/themes/{theme_id}', response_model=ir.ThemeDetail,
            description='A theme with lineage, metrics of one period, recent stories and calls')
def get_theme(theme_id: str = ThemeIdPath, period: str = Query('day', description='hour | day'),
              metrics: int = Query(ir.limits.DEFAULT_METRICS, ge=1, le=ir.limits.MAX_METRICS),
              db: Database = Depends(intel_db)) -> ir.ThemeDetail:
    return _found(_call(ir.theme_detail, db, theme_id, period=period, metric_limit=metrics), 'theme')


@router.get('/ticker/{symbol}', response_model=ir.TickerView,
            description='Items, stories and themes mentioning a symbol')
def get_ticker(symbol: str, since: Optional[datetime] = None, limit: int = Limit,
               db: Database = Depends(intel_db)) -> ir.TickerView:
    return _call(ir.ticker_view, db, symbol, since=since, limit=limit)


@router.get('/calls', response_model=ir.CallList, description='Rise/fade calls, newest trade date first')
def get_calls(theme_id: Optional[str] = None, direction: Optional[str] = Query(None, description='rise | fade'),
              since_date: Optional[date] = Query(None, description='trade date YYYY-MM-DD, inclusive'),
              limit: int = Limit, db: Database = Depends(intel_db)) -> ir.CallList:
    return ir.CallList(calls=_call(ir.list_calls, db, theme_id=theme_id, direction=direction,
                                   since_date=since_date, limit=limit))


@router.get('/search', response_model=ir.SearchResult,
            description='Keyword search (every term must match, case-insensitive); not semantic')
def get_search(q: str = Query(..., min_length=1, max_length=400),
               days: int = Query(ir.limits.SEARCH_DEFAULT_DAYS, ge=1, le=ir.limits.SEARCH_MAX_DAYS),
               limit: int = Query(20, ge=1, le=ir.limits.MAX_LIMIT),
               db: Database = Depends(intel_db)) -> ir.SearchResult:
    return _call(ir.search, db, q, days=days, limit=limit)
