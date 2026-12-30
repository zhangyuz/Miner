"""Backtest the pullback rules on stored daily bars (read-only).

    python -m research.swing.backtest                       # SPX + NDX members, 2000 on
    python -m research.swing.backtest --indexes ndx --stop  # with the 3 ATR stop
    python -m research.swing.backtest --index-series        # ^SPX ^NDX ^RUT (no survivorship)
    python -m research.swing.backtest --kell --indexes iwm  # Kell Wedge Pop / EMA Crossback

Uses the MONGO_* settings like every other entry point. Universes are today's members,
so absolute returns carry survivorship bias; compare pullback rows with the baseline,
and check the index series, which have none.
"""
import argparse
from datetime import date

import pandas as pd
from detonator import make_db_connection

from dataminer.swing import INDEX_PROXIES, latest_memberships, load_daily_bars

from ._backtest import evaluate, evaluate_kell


def main(argv=None) -> pd.DataFrame:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--indexes', default='spx,ndx', help='constituent lists to use (default spx,ndx)')
    parser.add_argument('--index-series', action='store_true', help='test ^SPX/^NDX/^RUT themselves')
    parser.add_argument('--start', default='2000-01-01', help='first signal date (default 2000-01-01)')
    parser.add_argument('--stop', action='store_true', help='apply the 3 ATR protective stop')
    parser.add_argument('--cost-bps', type=float, default=5.0, help='cost per side in bp (default 5)')
    parser.add_argument('--kell', action='store_true', help='test the Kell stages instead of the pullback')
    args = parser.parse_args(argv)

    make_db_connection()
    if args.index_series:
        tickers = list(INDEX_PROXIES)
    else:
        tickers = list(latest_memberships(args.indexes.split(',')))
    # one extra year so EMA200 is settled by the first signal date
    load_from = date.fromisoformat(args.start).replace(year=date.fromisoformat(args.start).year - 1)
    frames = load_daily_bars(tickers, start=load_from)
    if not frames:
        parser.error(f'no daily bars found for {len(tickers)} tickers; check the MONGO_* settings')
    if args.kell:
        spx = load_daily_bars(['^SPX'], start=load_from).get('^SPX')
        if spx is None:
            # without ^SPX the market filter would silently be off
            parser.error('--kell needs ^SPX daily bars for the market filter; none found')
        result = evaluate_kell(frames, spx['close'], cost=args.cost_bps / 1e4, start=args.start)
    else:
        result = evaluate(frames, use_stop=args.stop, cost=args.cost_bps / 1e4,
                          with_rank=not args.index_series, start=args.start)
    pd.set_option('display.width', 200)
    print(f'{len(frames)} series, signals from {args.start}, cost {args.cost_bps} bp/side, stop={args.stop}')
    print(result.round(2).to_string(index=False))
    return result


if __name__ == '__main__':
    main()
