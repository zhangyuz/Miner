"""Daily swing pullback scan: runs after the US daily data update and emails the result."""
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, Optional


from dataminer.market_data._sessions import get_schedule
from dataminer.swing import (INDEX_PROXIES, ScanResult, is_watch_only, latest_memberships,
                             load_daily_bars, scan, to_payload,
                             tracked_positions)
from detonator import get_logger, get_redis_client

from ..utils import send_email
from ..utils.swing_email import render_swing_html

TOP_N = 15
LATEST_KEY = 'swing:pullback:latest'
SENT_KEY = 'swing:pullback:sent:'
LATEST_TTL = 5 * 24 * 3600
MAX_STALE_SHARE = 0.2
HISTORY_DAYS = 3 * 365  # enough for EMA200 and the 63-session relative strength

_logger = get_logger('SwingPullback', logging.INFO)


def session_to_scan(now_utc: datetime) -> date:
    """Latest NYSE session that has closed.

    The task runs as a step of the daily data chain, after the daily bars are synced, and
    that can be late. Using the latest closed session (instead of "today") keeps a run that
    slips past midnight ET working; the per-session sent key stops holidays and repeated
    runs from emailing the same session twice.
    """
    return get_schedule(now_utc).latest_closed_session(now_utc)


def run_scan(as_of: date) -> ScanResult:
    memberships = latest_memberships(('spx', 'ndx'))
    start = as_of - timedelta(days=HISTORY_DAYS)
    stocks = load_daily_bars(memberships, start=start, end=as_of)
    indexes = load_daily_bars(INDEX_PROXIES, start=start, end=as_of)
    _logger.info('Scanning %d stocks and %d indexes for %s', len(stocks), len(indexes), as_of)
    return scan(stocks, memberships, indexes=indexes, as_of=as_of)


def needs_retry(outcome: Dict) -> bool:
    """True when a run_daily outcome left the session unsent for a reason that may clear."""
    return 'error' in outcome or outcome.get('skipped') == 'stale data'


def run_daily(now_utc: Optional[datetime] = None,
              scanner: Callable[[date], ScanResult] = run_scan,
              redis_client=None, mailer: Callable = send_email, as_of: Optional[date] = None) -> Dict:
    """Scan the session that just closed (or ``as_of``), email it once, and publish the list to Redis."""
    now_utc = now_utc or datetime.now(timezone.utc)
    as_of = as_of or session_to_scan(now_utc)
    redis = redis_client or get_redis_client()
    sent_key = SENT_KEY + as_of.isoformat()
    if redis.get(sent_key):
        _logger.info('Swing email for %s already sent', as_of)
        return {'as_of': as_of.isoformat(), 'skipped': 'already sent'}
    result = scanner(as_of)
    if result.stale_stock_share() > MAX_STALE_SHARE:
        # Daily sync for this session is incomplete; leave it unsent so a later run can retry.
        _logger.error('Daily bars for %s missing for %.0f%% of %d stocks, not sending',
                      as_of, 100 * result.stale_stock_share(), result.scanned)
        return {'as_of': as_of.isoformat(), 'skipped': 'stale data', 'stale': len(result.stale)}
    payload = to_payload(result, TOP_N)
    redis.set(LATEST_KEY, json.dumps(payload), ex=LATEST_TTL)
    if not redis.set(sent_key, '1', nx=True, ex=LATEST_TTL):
        return {**payload, 'emailed': False}
    positions = tracked_positions(result, TOP_N)
    exits = sum(p.action != 'hold' for p in [*positions, *result.kell_positions])
    kell_n = sum(not is_watch_only(s.stage, s.signal_date) for s in result.kell_setups)
    sent = mailer({'swing_setups': payload['setups'], 'holding': payload['holding'],
                   'index_setups': [s.ticker for s in result.index_setups], 'kell': payload['kell']},
                  html_body=render_swing_html(result, positions, TOP_N),
                  subject=f'Swing {as_of.isoformat()}: {len(result.setups)} pullbacks, '
                          f'{kell_n} Kell setups, {exits} exits')
    if not sent:
        # Release the claim so a rerun for the same session can send it.
        redis.delete(sent_key)
        _logger.error('Swing email for %s was not sent', as_of)
        return {**payload, 'emailed': False, 'error': 'send failed', 'stale': len(result.stale)}
    return {**payload, 'emailed': True, 'stale': len(result.stale)}


def load_latest(redis_client=None, max_age_days: int = 4) -> Dict[str, str]:
    """Ticker -> 'setup' / 'holding' from the latest scan, empty if missing or old."""
    try:
        raw = (redis_client or get_redis_client()).get(LATEST_KEY)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.warning('Could not read %s', LATEST_KEY, exc_info=True)
        return {}
    if not raw:
        return {}
    data = json.loads(raw)
    if (date.today() - date.fromisoformat(data['as_of'])).days > max_age_days:
        return {}
    status = {t: 'kell' for t in data.get('kell', [])}
    status.update({t: 'holding' for t in data.get('holding', [])})
    status.update({t: 'setup' for t in data.get('setups', [])})
    return status
