import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from dataminer.pit._daily import fetch_months, months, validate_month



def OK(path, mappings=None):
    """Fake check: the DBN is intact when it reads b'dbn'; mappings must cover the fake record symbol AAA."""
    return Path(path).read_bytes() == b'dbn' and (mappings is None or bool(mappings.get('AAA')))


class FakeTimeseries:
    def __init__(self, fail_on=None):
        self.calls, self.fail_on = [], fail_on

    def get_range(self, dataset, schema, symbols, start, end, path):
        if start == self.fail_on:
            raise RuntimeError('402 insufficient funds')
        self.calls.append(start)
        Path(path).write_bytes(b'dbn')


class FakeSymbology:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    def resolve(self, dataset, symbols, stype_in, stype_out, start_date, end_date):
        self.calls += 1
        if self.fail:
            raise RuntimeError('resolver down')
        return {'result': {'AAA': [{'d0': start_date, 'd1': end_date, 's': '7'}]}}


class FakeClient:
    def __init__(self, fail_on=None, resolve_fails=False):
        self.timeseries, self.symbology = FakeTimeseries(fail_on), FakeSymbology(resolve_fails)


class TestMonths(unittest.TestCase):
    def test_months_cover_range_with_half_open_ends(self):
        self.assertEqual(months(date(2018, 5, 1), date(2018, 7, 1)),
                         [('2018-05', '2018-05-01', '2018-06-01'), ('2018-06', '2018-06-01', '2018-07-01')])

    def test_months_rejects_bounds_that_are_not_month_starts(self):
        with self.assertRaises(ValueError):
            months(date(2018, 5, 15), date(2018, 5, 15))

    def test_months_rejects_reversed_range(self):
        with self.assertRaises(ValueError):
            months(date(2018, 7, 1), date(2018, 5, 1))


class TestFetchMonths(unittest.TestCase):
    def test_writes_bars_and_symbology_per_month(self):
        with tempfile.TemporaryDirectory() as root:
            done = fetch_months(FakeClient(), 'XNYS.PILLAR', months(date(2018, 5, 1), date(2018, 7, 1)), Path(root), valid=OK)
            d = Path(root) / 'XNYS.PILLAR'
            self.assertEqual(done, ['2018-05', '2018-06'])
            self.assertEqual((d / '2018-05.dbn.zst').read_bytes(), b'dbn')
            sym = json.loads((d / '2018-06.symbology.json').read_text())
            self.assertEqual(sym['AAA'][0]['s'], '7')

    def test_rerun_skips_months_already_bought(self):
        with tempfile.TemporaryDirectory() as root:
            ms = months(date(2018, 5, 1), date(2018, 7, 1))
            fetch_months(FakeClient(), 'XNYS.PILLAR', ms, Path(root), valid=OK)
            client = FakeClient()
            self.assertEqual(fetch_months(client, 'XNYS.PILLAR', ms, Path(root), valid=OK), [])
            self.assertEqual(client.timeseries.calls, [])

    def test_vendor_error_keeps_earlier_months_and_stops(self):
        with tempfile.TemporaryDirectory() as root:
            ms = months(date(2018, 5, 1), date(2018, 8, 1))
            with self.assertRaises(RuntimeError):
                fetch_months(FakeClient(fail_on='2018-06-01'), 'XNYS.PILLAR', ms, Path(root), valid=OK)
            d = Path(root) / 'XNYS.PILLAR'
            self.assertTrue((d / '2018-05.symbology.json').exists())
            self.assertFalse((d / '2018-06.dbn.zst').exists())
            self.assertFalse((d / '2018-06.symbology.json').exists())
            client = FakeClient()
            self.assertEqual(fetch_months(client, 'XNYS.PILLAR', ms, Path(root), valid=OK), ['2018-06', '2018-07'])

    def test_resolver_failure_keeps_paid_bars_and_rerun_only_resolves(self):
        with tempfile.TemporaryDirectory() as root:
            ms = months(date(2018, 5, 1), date(2018, 6, 1))
            with self.assertRaises(RuntimeError):
                fetch_months(FakeClient(resolve_fails=True), 'XNYS.PILLAR', ms, Path(root), valid=OK)
            self.assertEqual((Path(root) / 'XNYS.PILLAR' / '2018-05.dbn.zst').read_bytes(), b'dbn')
            client = FakeClient()
            self.assertEqual(fetch_months(client, 'XNYS.PILLAR', ms, Path(root), valid=OK), ['2018-05'])
            self.assertEqual(client.timeseries.calls, [])
            self.assertEqual(client.symbology.calls, 1)

    def test_marker_without_bars_is_an_error_not_a_skip(self):
        with tempfile.TemporaryDirectory() as root:
            ms = months(date(2018, 5, 1), date(2018, 6, 1))
            fetch_months(FakeClient(), 'XNYS.PILLAR', ms, Path(root), valid=OK)
            (Path(root) / 'XNYS.PILLAR' / '2018-05.dbn.zst').unlink()
            with self.assertRaises(ValueError):
                fetch_months(FakeClient(), 'XNYS.PILLAR', ms, Path(root), valid=OK)

    def test_other_schema_is_stored_in_its_own_folder(self):
        with tempfile.TemporaryDirectory() as root:
            ms = months(date(2018, 5, 1), date(2018, 6, 1))
            fetch_months(FakeClient(), 'XNYS.PILLAR', ms, Path(root), schema='statistics', valid=OK)
            self.assertTrue((Path(root) / 'XNYS.PILLAR.statistics' / '2018-05.dbn.zst').exists())
            self.assertFalse((Path(root) / 'XNYS.PILLAR').exists())

    def test_stale_lock_file_from_a_killed_run_does_not_block(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root) / 'XNYS.PILLAR'
            d.mkdir()
            (d / '2018-05.lock').write_text('killed run')
            ms = months(date(2018, 5, 1), date(2018, 6, 1))
            self.assertEqual(fetch_months(FakeClient(), 'XNYS.PILLAR', ms, Path(root), valid=OK), ['2018-05'])

    def test_complete_staged_download_is_promoted_without_buying_again(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root) / 'XNYS.PILLAR'
            d.mkdir()
            (d / '2018-05.dbn.zst.part').write_bytes(b'dbn')
            client = FakeClient()
            fetch_months(client, 'XNYS.PILLAR', months(date(2018, 5, 1), date(2018, 6, 1)), Path(root), valid=OK)
            self.assertEqual(client.timeseries.calls, [])
            self.assertEqual((d / '2018-05.dbn.zst').read_bytes(), b'dbn')

    def test_truncated_staged_download_is_bought_again(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root) / 'XNYS.PILLAR'
            d.mkdir()
            (d / '2018-05.dbn.zst.part').write_bytes(b'db')
            client = FakeClient()
            fetch_months(client, 'XNYS.PILLAR', months(date(2018, 5, 1), date(2018, 6, 1)), Path(root), valid=OK)
            self.assertEqual(client.timeseries.calls, ['2018-05-01'])


class TestValidateMonth(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, bars=b'dbn', sym='{"AAA": [{"d0": "2018-05-01", "d1": "2018-06-01", "s": "7"}]}'):
        if bars is not None:
            (self.d / '2018-05.dbn.zst').write_bytes(bars)
        if sym is not None:
            (self.d / '2018-05.symbology.json').write_text(sym)

    def test_complete_pair_is_valid(self):
        self.write()
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'ok')

    def test_bars_without_marker_need_free_resolve_only(self):
        self.write(sym=None)
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'resolve')

    def test_nothing_stored_means_buy(self):
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'buy')

    def test_empty_symbology_is_invalid(self):
        self.write(sym='{}')
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'invalid')

    def test_mappings_not_covering_the_records_are_invalid(self):
        self.write(sym='{"FAKE": []}')
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'invalid')

    def test_complete_staged_download_needs_only_free_resolve(self):
        (self.d / '2018-05.dbn.zst.part').write_bytes(b'dbn')
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'resolve')

    def test_malformed_nested_symbology_is_invalid(self):
        self.write(sym='{"AAA": [{"d0": "2018-05-01"}]}')
        self.assertEqual(validate_month(self.d, '2018-05', lambda p, m=None: OK(p, m) and all(
            'd1' in x for xs in (m or {}).values() for x in xs)), 'invalid')

    def test_corrupt_bars_are_invalid(self):
        self.write(bars=b'd')
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'invalid')

    def test_marker_without_bars_is_invalid(self):
        self.write(bars=None)
        self.assertEqual(validate_month(self.d, '2018-05', OK), 'invalid')



def real_dbn(path, symbols=('ALL_SYMBOLS',), limit=0, records=1, first_ts=1525132800000000000, rtype=0x23,
             publisher=9, step=86_400_000_000_000, distinct_ids=False):
    """Write an uncompressed DBN month (2018-05, XNYS.PILLAR ohlcv-1d) the way the vendor would."""
    import databento_dbn as d
    meta = d.Metadata(dataset='XNYS.PILLAR', start=1525132800000000000, end=1527811200000000000,
                      stype_in=d.SType.RAW_SYMBOL, stype_out=d.SType.INSTRUMENT_ID, symbols=list(symbols),
                      partial=[], not_found=[], mappings=[], schema=d.Schema.OHLCV_1D, limit=limit)
    body = b''.join(bytes(d.OHLCVMsg(rtype=rtype, publisher_id=publisher, instrument_id=k + 1 if distinct_ids else 7,
                                     ts_event=first_ts + k * step, open=10**9,
                                     high=2 * 10**9, low=5 * 10**8, close=15 * 10**8, volume=100))
                    for k in range(records))
    Path(path).write_bytes(bytes(meta.encode()) + body)


MAP = {'AAA': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7'}]}


class TestRealValidator(unittest.TestCase):
    """dbn_ok on real DBN bytes, bound to the 2018-05 XNYS.PILLAR ohlcv-1d request."""

    def setUp(self):
        from dataminer.pit._daily import month_check
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'm.dbn.zst'
        self.check = month_check('XNYS.PILLAR', 'ohlcv-1d', '2018-05-01', '2018-06-01')

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_month_with_covering_mappings_passes(self):
        real_dbn(self.path, records=3)
        self.assertTrue(self.check(self.path, MAP))

    def test_single_symbol_request_fails(self):
        real_dbn(self.path, symbols=('AAPL',))
        self.assertFalse(self.check(self.path))

    def test_record_limited_request_fails(self):
        real_dbn(self.path, limit=22)
        self.assertFalse(self.check(self.path))

    def test_metadata_only_file_fails(self):
        real_dbn(self.path, records=0)
        self.assertFalse(self.check(self.path))

    def test_truncated_record_fails(self):
        real_dbn(self.path, records=2)
        self.path.write_bytes(self.path.read_bytes()[:-5])
        self.assertFalse(self.check(self.path))

    def test_record_outside_its_mapping_interval_fails(self):
        real_dbn(self.path, records=2)
        self.assertFalse(self.check(self.path, {'AAA': [{'d0': '2018-05-02', 'd1': '2018-06-01', 's': '7'}]}))

    def test_record_dated_outside_the_month_fails(self):
        real_dbn(self.path, first_ts=1527811200000000000)  # 2018-06-01 in a May file
        self.assertFalse(self.check(self.path))

    def test_minute_record_under_a_daily_header_fails(self):
        real_dbn(self.path, rtype=0x21)
        self.assertFalse(self.check(self.path))

    def test_record_from_another_venue_fails(self):
        real_dbn(self.path, publisher=2)
        self.assertFalse(self.check(self.path))

    def test_malformed_mapping_entry_fails_instead_of_raising(self):
        real_dbn(self.path)
        self.assertFalse(self.check(self.path, {'AAA': [{'d0': '2018-05-01'}]}))

    def test_duplicate_daily_bar_fails(self):
        real_dbn(self.path, records=2, step=0)
        self.assertFalse(self.check(self.path))

    def test_daily_bar_not_at_midnight_fails(self):
        real_dbn(self.path, first_ts=1525132800000000000 + 3_600_000_000_000)
        self.assertFalse(self.check(self.path))

    def test_mapping_with_fractional_id_fails(self):
        real_dbn(self.path)
        self.assertFalse(self.check(self.path, {'AAA': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7.9'}]}))

    def test_mapping_with_empty_symbol_fails(self):
        real_dbn(self.path)
        self.assertFalse(self.check(self.path, {'': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7'}]}))

    def test_mapping_with_reversed_dates_fails(self):
        real_dbn(self.path)
        self.assertFalse(self.check(self.path, {'AAA': [{'d0': '2018-06-01', 'd1': '2018-05-01', 's': '7'}],
                                                'BBB': [{'d0': '2018-05-01', 'd1': '2018-06-01', 's': '7'}]}))

    def test_truncated_compressed_month_fails(self):
        import subprocess
        real_dbn(self.path, records=70_000, step=0, distinct_ids=True)
        raw = self.path.with_suffix('.raw')
        self.path.rename(raw)
        subprocess.run(['zstd', '-q', '-f', str(raw), '-o', str(self.path)], check=True)
        self.path.write_bytes(self.path.read_bytes()[:-8])
        self.assertFalse(self.check(self.path))

    def test_week_date_in_mapping_fails(self):
        real_dbn(self.path, first_ts=1525132800000000000 + 7 * 86_400_000_000_000)  # a 2018-05-08 bar
        self.assertFalse(self.check(self.path, {'AAA': [{'d0': '2018-04-30', 'd1': '2018-W18-2', 's': '7'}]}))

    def test_two_instruments_resolving_to_one_symbol_day_fail(self):
        import databento_dbn as d
        real_dbn(self.path)
        other = bytes(d.OHLCVMsg(rtype=0x23, publisher_id=9, instrument_id=8, ts_event=1525132800000000000,
                                 open=10**9, high=2 * 10**9, low=5 * 10**8, close=15 * 10**8, volume=100))
        self.path.write_bytes(self.path.read_bytes() + other)
        self.assertFalse(self.check(self.path, {'AAA': [{'d0': '2018-05-01', 'd1': '2018-05-02', 's': '7'},
                                                        {'d0': '2018-05-01', 'd1': '2018-05-02', 's': '8'}]}))

    def test_other_month_request_fails(self):
        from dataminer.pit._daily import month_check
        real_dbn(self.path)
        self.assertFalse(month_check('XNYS.PILLAR', 'ohlcv-1d', '2018-06-01', '2018-07-01')(self.path))


class TestStatisticsTimestamps(unittest.TestCase):
    """statistics records are indexed by ts_recv: an event stamped in April but received in May belongs to May."""

    def test_record_received_inside_the_month_passes(self):
        import databento_dbn as d
        from dataminer.pit._daily import month_check
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 's.dbn.zst'
            meta = d.Metadata(dataset='XNYS.PILLAR', start=1525132800000000000, end=1527811200000000000,
                              stype_in=d.SType.RAW_SYMBOL, stype_out=d.SType.INSTRUMENT_ID, symbols=['ALL_SYMBOLS'],
                              partial=[], not_found=[], mappings=[], schema=d.Schema.STATISTICS, limit=0)
            rec = d.StatMsg(publisher_id=9, instrument_id=7, ts_event=1525046400000000000,
                            ts_recv=1525150000000000000, ts_ref=0, price=10**9, quantity=0, sequence=0,
                            ts_in_delta=0, stat_type=d.StatType.OPENING_PRICE, channel_id=0,
                            update_action=d.StatUpdateAction.NEW, stat_flags=0)
            path.write_bytes(bytes(meta.encode()) + bytes(rec))
            self.assertTrue(month_check('XNYS.PILLAR', 'statistics', '2018-05-01', '2018-06-01')(path, MAP))


class TestNullStatisticsTimestamp(unittest.TestCase):
    def test_undefined_receive_time_fails(self):
        import databento_dbn as d
        from dataminer.pit._daily import month_check
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 's.dbn.zst'
            meta = d.Metadata(dataset='XNYS.PILLAR', start=1525132800000000000, end=1527811200000000000,
                              stype_in=d.SType.RAW_SYMBOL, stype_out=d.SType.INSTRUMENT_ID, symbols=['ALL_SYMBOLS'],
                              partial=[], not_found=[], mappings=[], schema=d.Schema.STATISTICS, limit=0)
            rec = d.StatMsg(publisher_id=9, instrument_id=7, ts_event=1525150000000000000,
                            ts_recv=2 ** 64 - 1, ts_ref=0, price=10**9, quantity=0, sequence=0,
                            ts_in_delta=0, stat_type=d.StatType.OPENING_PRICE, channel_id=0,
                            update_action=d.StatUpdateAction.NEW, stat_flags=0)
            path.write_bytes(bytes(meta.encode()) + bytes(rec))
            self.assertFalse(month_check('XNYS.PILLAR', 'statistics', '2018-05-01', '2018-06-01')(path))


class TestEmptyResolver(unittest.TestCase):
    def test_null_resolver_result_leaves_month_unmarked(self):
        class Null(FakeSymbology):
            def resolve(self, *a, **k):
                return {'result': None}
        with tempfile.TemporaryDirectory() as root:
            client = FakeClient()
            client.symbology = Null()
            with self.assertRaises(ValueError):
                fetch_months(client, 'XNYS.PILLAR', months(date(2018, 5, 1), date(2018, 6, 1)), Path(root),
                             valid=lambda p, m=None: Path(p).read_bytes() == b'dbn')
            self.assertFalse((Path(root) / 'XNYS.PILLAR' / '2018-05.symbology.json').exists())

    def test_empty_resolver_result_leaves_month_unmarked(self):
        class Empty(FakeSymbology):
            def resolve(self, *a, **k):
                return {'result': {}}
        with tempfile.TemporaryDirectory() as root:
            client = FakeClient()
            client.symbology = Empty()
            with self.assertRaises(ValueError):
                fetch_months(client, 'XNYS.PILLAR', months(date(2018, 5, 1), date(2018, 6, 1)), Path(root), valid=OK)
            self.assertFalse((Path(root) / 'XNYS.PILLAR' / '2018-05.symbology.json').exists())
            self.assertTrue((Path(root) / 'XNYS.PILLAR' / '2018-05.dbn.zst').exists())


if __name__ == '__main__':
    unittest.main()
