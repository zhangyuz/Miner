'''Hang Seng PE: Gurufocus publishes one value a month (dated the 1st, sometimes a non-trading day,
sometimes days late). Each published value is an anchor; every other HK trading day is derived as
anchor_pe * close / anchor_close, where anchor_close is the ^HSI close on the last trading day on or
before the anchor date.'''
from bisect import bisect_right
from typing import Mapping, Sequence

import pandas as pd
from pandas import DataFrame


def parse_pe_table(raw: DataFrame) -> DataFrame:
    '''One Gurufocus page (Date, Value, YOY (%)) -> day 'YYYYmmdd', pe, yoy_change, sorted by day.'''
    yoy = raw['YOY (%)'].astype(str).str.strip().str.rstrip('%')
    out = DataFrame({
        'day': pd.to_datetime(raw['Date'], format='%Y-%m-%d').dt.strftime('%Y%m%d'),
        'pe': raw['Value'].astype(float),
        'yoy_change': pd.to_numeric(yoy.where(yoy != '-', '0'), errors='coerce').fillna(0.0),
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
        if anchor_close:
            derived[day] = round(anchors[anchor] * closes[day] / anchor_close, 2)
    return derived
