"""Daily swing pullback scan: runs after the US daily data update and emails the result."""
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, Optional

import pytz

from dataminer.market_data._sessions import get_schedule
from dataminer.swing import (INDEX_PROXIES, ScanResult, latest_memberships,
                             load_daily_bars, scan, to_payload,
                             tracked_positions)
from detonator import get_logger, get_redis_client

from ..utils import send_email
from ..utils.swing_email import render_swing_html

TOP_N = 15
LATEST_KEY = 'swing:pullback:latest'
SENT_KEY = 'swing:pullback:sent:'
LATEST_TTL = 5 * 24 * 3600
HISTORY_DAYS = 3 * 365  # enough for EMA200 and the 63-session relative strength
NEW_YORK = pytz.timezone('America/New_York')

_logger = get_logger('SwingPullback', logging.INFO)


def session_to_scan(now_utc: datetime) -> Optional[date]:
    """Today's New York session if it has closed, else None (weekend, holiday, before the close)."""
    latest = get_schedule(now_utc).latest_closed_session(now_utc)
    ny_today = now_utc.astimezone(NEW_YORK).date()
    return latest if latest == ny_today else None


def run_scan(as_of: date) -> ScanResult:
    memberships = latest_memberships(('spx', 'ndx'))
    start = as_of - timedelta(days=HISTORY_DAYS)
    stocks = load_daily_bars(memberships, start=start, end=as_of)
    indexes = load_daily_bars(INDEX_PROXIES, start=start, end=as_of)
    _logger.info('Scanning %d stocks and %d indexes for %s', len(stocks), len(indexes), as_of)
    return scan(stocks, memberships, indexes=indexes, as_of=as_of)


def run_daily(now_utc: Optional[datetime] = None,
              scanner: Callable[[date], ScanResult] = run_scan,
              redis_client=None, mailer: Callable = send_email) -> Dict:
    """Scan the session that just closed, email it once, and publish the list to Redis."""
    now_utc = now_utc or datetime.now(timezone.utc)
    as_of = session_to_scan(now_utc)
    if as_of is None:
        _logger.info('No session closed today, skipping swing scan')
        return {'skipped': 'no session'}
    redis = redis_client or get_redis_client()
    result = scanner(as_of)
    payload = to_payload(result, TOP_N)
    redis.set(LATEST_KEY, json.dumps(payload), ex=LATEST_TTL)
    if not redis.set(SENT_KEY + as_of.isoformat(), '1', nx=True, ex=LATEST_TTL):
        _logger.info('Swing email for %s already sent', as_of)
        return {**payload, 'emailed': False}
    positions = tracked_positions(result, TOP_N)
    mailer({'swing_setups': payload['setups'], 'holding': payload['holding'],
            'index_setups': [s.ticker for s in result.index_setups]},
           html_body=render_swing_html(result, positions, TOP_N),
           subject=f'Swing pullbacks {as_of.isoformat()}: {len(result.setups)} setups, '
                   f'{sum(p.action != "hold" for p in positions)} to sell')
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
    status = {t: 'holding' for t in data.get('holding', [])}
    status.update({t: 'setup' for t in data.get('setups', [])})
    return status
