'''Hang Seng PE: Gurufocus publishes one value a month (dated the 1st, sometimes a non-trading day,
sometimes days late, sometimes revised later). Each published value is an anchor. At an anchor the
implied earnings are E = close / pe, with close the ^HSI close on the last trading day on or before the
anchor date. Between two anchors E moves linearly in calendar days and PE = close / E, so the series
meets every anchor without a jump; after the latest anchor E is held (PE moves with price only).'''
from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Mapping, Sequence

import pandas as pd
from dataminer import MarketDataShovel, TradeCalendarShovel
from dataminer.models import MarketPe
from detonator import get_logger
from pandas import DataFrame

_logger = get_logger('HsiPe')
_DAY = '%Y%m%d'


def _tcs() -> TradeCalendarShovel:
    return TradeCalendarShovel.get_instance()


def _mds() -> MarketDataShovel:
    return MarketDataShovel.get_instance()


def _dt(day: str) -> datetime:
    return datetime.strptime(day, _DAY)


def _hk_trade_days(after: str, until: str = '') -> list[str]:
    '''HK trading days in (after, until], ascending; until defaults to the last closed day.'''
    days = _tcs().hk_trade_dates_since(after, until)
    if days is None:                       # the calendar query failed; [] would hide every anchor
        raise RuntimeError(f'HK trade calendar unavailable for ({after}, {until}]')
    return sorted(days)


def parse_pe_table(raw: DataFrame) -> DataFrame:
    '''One Gurufocus page (Date, Value, YOY (%)) -> day 'YYYYmmdd', pe, yoy_change (0 unless yoy_shown), sorted by day.'''
    yoy = pd.to_numeric(raw['YOY (%)'].astype(str).str.strip().str.rstrip('%'), errors='coerce')
    out = DataFrame({
        'day': pd.to_datetime(raw['Date'], format='%Y-%m-%d').dt.strftime('%Y%m%d'),
        'pe': raw['Value'].astype(float),
        'yoy_change': yoy.fillna(0.0),
        'yoy_shown': yoy.notna(),
    })
    return out.sort_values('day').reset_index(drop=True)


def derive_daily_pe(anchors: Mapping[str, float], closes: Mapping[str, float],
                    trade_dates: Sequence[str]) -> dict[str, float]:
    '''Derived PE for each trade date that is not an anchor date, has a close and has an anchor on or before it.'''
    anchor_days = sorted(anchors)
    close_days = sorted(closes)

    def close_on_or_before(day: str) -> float | None:
        i = bisect_right(close_days, day)
        return closes[close_days[i - 1]] if i else None

    derived = {}
    for day in trade_dates:
        if day in anchors or day not in closes:
            continue
        i = bisect_right(anchor_days, day)
        if not i:
            continue
        anchor = anchor_days[i - 1]
        anchor_close = close_on_or_before(anchor)
        if not anchor_close:
            continue
        earnings = anchor_close / anchors[anchor]
        if i < len(anchor_days):
            nxt = anchor_days[i]
            next_close = close_on_or_before(nxt)
            if next_close:
                w = (_dt(day) - _dt(anchor)).days / (_dt(nxt) - _dt(anchor)).days
                earnings += w * (next_close / anchors[nxt] - earnings)
        derived[day] = round(closes[day] / earnings, 2)
    return derived


def store_hsi_anchors(rows: DataFrame) -> list[str]:
    '''Store every source value that is new or revised, trading day or not; a derived document on the
    same day is replaced in place. Returns the days written, ascending.'''
    if rows.empty:
        return []
    days = sorted(rows['day'])
    before_first = (_dt(days[0]) - timedelta(days=1)).strftime(_DAY)
    trading = set(_hk_trade_days(before_first, days[-1]))
    written = []
    for row in rows.sort_values('day').itertuples():
        query = MarketPe.objects(idx='hsi', trade_date=_dt(row.day))
        values = {'pe': float(row.pe), 'yoy_change': float(row.yoy_change), 'in_series': row.day in trading}
        stored = query.filter(source='gurufocus').first()
        if stored and all(getattr(stored, k) == v for k, v in values.items()):
            continue
        query.update_one(upsert=True, set__source='gurufocus', **{f'set__{k}': v for k, v in values.items()})
        written.append(row.day)
    _logger.info('Stored %d HSI PE anchors: %s', len(written), written)
    return written


def recompute_hsi_derived(since: str | None = None) -> int:
    '''Re-derive every HK trading day from the anchor before the one governing `since` (a changed
    anchor also changes the interpolation of the month before it; None: the first anchor) up to the
    last closed day. Source documents are never touched. Returns documents written.'''
    anchor_docs = MarketPe.objects(idx='hsi', source='gurufocus').only('trade_date', 'pe').order_by('trade_date')
    anchors = {d.trade_date.strftime(_DAY): d.pe for d in anchor_docs}
    if not anchors:
        _logger.warning('No HSI PE anchors stored; nothing to derive')
        return 0
    days = sorted(anchors)
    start = days[0] if since is None else days[max(bisect_right(days, since) - 2, 0)]
    trade_days = _hk_trade_days((_dt(start) - timedelta(days=1)).strftime(_DAY))
    if not trade_days:
        return 0
    daily = _mds().get_ticker_daily_info('^HSI', start_date=_dt(start) - timedelta(days=15),
                                         end_date=_dt(trade_days[-1]))
    closes = {} if daily.empty else {
        datetime.strptime(t, '%Y,%m,%d,%H,%M,%S,%f').strftime(_DAY): float(c)
        for t, c in zip(daily['trade_date'], daily['close'])}
    derived = derive_daily_pe({d: pe for d, pe in anchors.items() if d >= start}, closes, trade_days)
    for day, pe in derived.items():
        MarketPe.objects(idx='hsi', trade_date=_dt(day), source__ne='gurufocus').update_one(
            upsert=True, set__pe=pe, set__yoy_change=0.0, set__source='derived', set__in_series=True)
    _logger.info('Derived HSI PE for %d trading days from %s', len(derived), start)
    return len(derived)
