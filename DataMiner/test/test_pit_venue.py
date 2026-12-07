import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

from dataminer.pit._venue import HOLDOUT, load_feed, read_auctions, read_bars, symbol_at

NS_DAY = 86_400_000_000_000
UNDEF = 2 ** 63 - 1


def ts(day: str, hhmm: str = '00:00') -> int:
    return pd.Timestamp(f'{day} {hhmm}', tz='UTC').value


def write_bars(path, recs, dataset='XNYS.PILLAR', start='2018-05-01', end='2018-06-01'):
    """recs: (instrument_id, 'YYYY-MM-DD', close)."""
    import databento_dbn as d
    meta = d.Metadata(dataset=dataset, start=ts(start), end=ts(end), stype_in=d.SType.RAW_SYMBOL,
                      stype_out=d.SType.INSTRUMENT_ID, symbols=['ALL_SYMBOLS'], partial=[], not_found=[],
                      mappings=[], schema=d.Schema.OHLCV_1D, limit=0)
    body = b''.join(bytes(d.OHLCVMsg(rtype=0x23, publisher_id=9, instrument_id=i, ts_event=ts(day),
                                     open=int(c * 1e9), high=int(c * 1.1e9), low=int(c * 0.9e9), close=int(c * 1e9),
                                     volume=1000)) for i, day, c in recs)
    Path(path).write_bytes(bytes(meta.encode()) + body)


def write_stats(path, recs, dataset='XNYS.PILLAR', start='2018-05-01', end='2018-06-01'):
    """recs: (instrument_id, ts_event ns, stat_type int, price float or None)."""
    import databento_dbn as d
    STAT = {1: d.StatType.OPENING_PRICE, 11: d.StatType.CLOSE_PRICE, 16: d.StatType.UNCROSSING_PRICE}
    meta = d.Metadata(dataset=dataset, start=ts(start), end=ts(end), stype_in=d.SType.RAW_SYMBOL,
                      stype_out=d.SType.INSTRUMENT_ID, symbols=['ALL_SYMBOLS'], partial=[], not_found=[],
                      mappings=[], schema=d.Schema.STATISTICS, limit=0)
    body = b''.join(bytes(d.StatMsg(publisher_id=9, instrument_id=i, ts_event=t, ts_recv=t + 1000, ts_ref=0,
                                    price=UNDEF if p is None else int(p * 1e9), quantity=0, sequence=0,
                                    ts_in_delta=0, stat_type=STAT[s], channel_id=0,
                                    update_action=d.StatUpdateAction.NEW, stat_flags=0))
                    for i, t, s, p in recs)
    Path(path).write_bytes(bytes(meta.encode()) + body)


def write_map(path, mapping):
    Path(path).write_text(json.dumps(mapping))


class TestSymbolAt(unittest.TestCase):
    def test_interval_is_half_open(self):
        m = {'AAA': [{'d0': '2018-05-01', 'd1': '2018-05-10', 's': '7'}],
             'BBB': [{'d0': '2018-05-10', 'd1': '2018-06-01', 's': '7'}]}
        from dataminer.pit._venue import invert
        inv = invert(m)
        self.assertEqual(symbol_at(inv, 7, date(2018, 5, 9)), 'AAA')
        self.assertEqual(symbol_at(inv, 7, date(2018, 5, 10)), 'BBB')
        self.assertIsNone(symbol_at(inv, 8, date(2018, 5, 10)))


class TestReaders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_bars_maps_symbols_by_interval(self):
        write_bars(self.d / 'b.dbn.zst', [(7, '2018-05-02', 10.0), (7, '2018-05-15', 11.0)])
        write_map(self.d / 'b.json', {'AAA': [{'d0': '2018-05-01', 'd1': '2018-05-10', 's': '7'}],
                                      'BBB': [{'d0': '2018-05-10', 'd1': '2018-06-01', 's': '7'}]})
        b = read_bars(self.d / 'b.dbn.zst', self.d / 'b.json')
        self.assertEqual(list(zip(b.symbol, b.day)), [('AAA', date(2018, 5, 2)), ('BBB', date(2018, 5, 15))])
        self.assertAlmostEqual(b.close.iloc[1], 11.0)
        self.assertEqual(b.volume.iloc[0], 1000)

    def test_auction_nan_price_dropped(self):
        write_stats(self.d / 's.dbn.zst', [(7, ts('2018-05-02', '20:00'), 11, None),
                                           (7, ts('2018-05-02', '13:30'), 1, 9.5)])
        write_map(self.d / 's.json', {'AAA': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7'}]})
        a = read_auctions(self.d / 's.dbn.zst', self.d / 's.json')
        self.assertEqual(len(a), 1)
        self.assertAlmostEqual(a.auc_open.iloc[0], 9.5)
        self.assertTrue(pd.isna(a.auc_close.iloc[0]))

    def test_auction_last_record_wins(self):
        write_stats(self.d / 's.dbn.zst', [(7, ts('2018-05-02', '13:30'), 1, 9.5),
                                           (7, ts('2018-05-02', '13:31'), 1, 9.7)])
        write_map(self.d / 's.json', {'AAA': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7'}]})
        self.assertAlmostEqual(read_auctions(self.d / 's.dbn.zst', self.d / 's.json').auc_open.iloc[0], 9.7)

    def test_auction_day_is_new_york_date(self):
        write_stats(self.d / 's.dbn.zst', [(7, ts('2018-05-03', '00:30'), 11, 10.0)])  # 20:30 ET on 05-02
        write_map(self.d / 's.json', {'AAA': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7'}]})
        self.assertEqual(read_auctions(self.d / 's.dbn.zst', self.d / 's.json').day.iloc[0], date(2018, 5, 2))

    def test_unrelated_stat_types_ignored(self):
        write_stats(self.d / 's.dbn.zst', [(7, ts('2018-05-02', '13:00'), 16, 9.0),
                                           (7, ts('2018-05-02', '20:00'), 11, 10.0)])
        write_map(self.d / 's.json', {'AAA': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7'}]})
        a = read_auctions(self.d / 's.dbn.zst', self.d / 's.json')
        self.assertEqual(len(a), 1)
        self.assertTrue(pd.isna(a.auc_open.iloc[0]))


class TestLoadFeed(unittest.TestCase):
    def test_load_feed_joins_and_drops_holdout(self):
        with tempfile.TemporaryDirectory() as root:
            m = {'AAA': [{'d0': '2025-11-01', 'd1': '2026-01-01', 's': '7'}]}
            for label, start, end, day in (('2025-11', '2025-11-01', '2025-12-01', '2025-11-28'),
                                           ('2025-12', '2025-12-01', '2026-01-01', '2025-12-01')):
                for sub in ('XNYS.PILLAR', 'XNYS.PILLAR.statistics'):
                    (Path(root) / sub).mkdir(exist_ok=True)
                    write_map(Path(root) / sub / f'{label}.symbology.json', m)
                write_bars(Path(root) / 'XNYS.PILLAR' / f'{label}.dbn.zst', [(7, day, 10.0)], start=start, end=end)
                write_stats(Path(root) / 'XNYS.PILLAR.statistics' / f'{label}.dbn.zst',
                            [(7, ts(day, '21:00'), 11, 10.1)], start=start, end=end)
            f = load_feed(root, 'XNYS.PILLAR', date(2025, 11, 1), date(2026, 1, 1))
            self.assertEqual(f.day.max(), date(2025, 11, 28))
            self.assertTrue((f.day < HOLDOUT).all())
            self.assertAlmostEqual(f.auc_close.iloc[0], 10.1)
            self.assertEqual(f.feed.iloc[0], 'XNYS.PILLAR')


if __name__ == '__main__':
    unittest.main()
