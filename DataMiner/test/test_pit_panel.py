import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from dataminer.pit._panel import (adjust, volume_confirms, chains, detect_splits, implied_events, jumps, link_renames, primary,
                                  series_factors)

NYS, NAS = 'XNYS.PILLAR', 'XNAS.ITCH'
SESS = [date(2020, 1, 1) + timedelta(days=k) for k in range(200)]


def rows(feed, symbol, days, close=10.0, volume=1000.0, auc=False, open_=None):
    n = len(days)
    c = np.broadcast_to(np.asarray(close, float), (n,)).copy()
    o = c.copy() if open_ is None else np.broadcast_to(np.asarray(open_, float), (n,)).copy()
    return pd.DataFrame({'feed': feed, 'symbol': symbol, 'day': list(days), 'open': o, 'high': c * 1.02,
                         'low': c * 0.98, 'close': c, 'volume': np.broadcast_to(volume, (n,)).astype(float),
                         'auc_open': o if auc else np.nan, 'auc_close': c if auc else np.nan})


class TestPrimary(unittest.TestCase):
    def test_primary_ignores_unpriced_auction(self):
        f = pd.concat([rows(NAS, 'JPM', SESS[:1], 10.0, 9e6), rows(NYS, 'JPM', SESS[:1], 10.1, 1e6, auc=True)])
        p = primary(f)
        self.assertEqual(p.feed.iloc[0], NYS)
        self.assertTrue(p.official_close.iloc[0])
        self.assertAlmostEqual(p.close.iloc[0], 10.1)

    def test_primary_fallback_uses_prior_20_sessions_volume(self):
        x = rows(NAS, 'A', SESS[:21], volume=100.0)
        y = rows(NYS, 'A', SESS[:21], volume=1000.0)
        x.loc[x.index[-1], 'volume'] = 1e9  # same-day volume must not decide
        p = primary(pd.concat([x, y]))
        self.assertEqual(p[p.day == SESS[20]].feed.iloc[0], NYS)
        self.assertFalse(p.official_close.iloc[-1])

    def test_tied_official_prices_keep_yesterdays_venue(self):
        nys = rows(NYS, 'N', SESS[:6], 10.0, 1e5, auc=True)
        nas = rows(NAS, 'N', SESS[3:6], 10.1, 9e9, auc=True)          # Nasdaq also 'official', far more volume
        p = primary(pd.concat([nys, nas]))
        self.assertEqual(list(p.feed), [NYS] * 6)

    def test_high_low_cover_official_prices(self):
        f = rows(NYS, 'A', SESS[:1], 10.0, auc=True)
        f['auc_close'] = 10.5  # above the venue high (10.2)
        p = primary(f)
        self.assertAlmostEqual(p.high.iloc[0], 10.5)
        self.assertAlmostEqual(p.close.iloc[0], 10.5)


class TestChains(unittest.TestCase):
    def test_chain_breaks_on_gap_over_10_sessions(self):
        p = primary(rows(NYS, 'A', SESS[:5] + SESS[16:20]))   # 11 missing sessions
        self.assertEqual(chains(p, SESS, {}).sid.nunique(), 2)
        p = primary(rows(NYS, 'A', SESS[:5] + SESS[15:20]))   # exactly 10 missing
        self.assertEqual(chains(p, SESS, {}).sid.nunique(), 1)

    def test_non_session_rows_dropped_and_do_not_break(self):
        sess = [d for d in SESS if d.weekday() < 5]
        days = [d for d in SESS[:30]]                         # includes weekend UTC spill-over bars
        c = chains(primary(rows(NYS, 'A', days)), sess, {})
        self.assertEqual(c.sid.nunique(), 1)
        self.assertTrue(all(d.weekday() < 5 for d in c.day))

    def test_sid_names_symbol_and_first_day(self):
        c = chains(primary(rows(NYS, 'A', SESS[3:6])), SESS, {})
        self.assertEqual(c.sid.iloc[0], f'A@{SESS[3]:%Y%m%d}')

    def test_chain_breaks_on_reuse_day(self):
        c = chains(primary(rows(NYS, 'META', SESS[:10])), SESS, {'META': {SESS[5]}})
        self.assertEqual(c.sid.nunique(), 2)
        self.assertEqual(c[c.day == SESS[5]].sid.iloc[0], f'META@{SESS[5]:%Y%m%d}')

    def test_listing_transfer_keeps_chain(self):
        f = pd.concat([rows(NYS, 'WMT', SESS[:5], auc=True), rows(NAS, 'WMT', SESS[5:10], 10.5, auc=True)])
        self.assertEqual(chains(primary(f), SESS, {}).sid.nunique(), 1)

    def test_feed_change_with_big_jump_breaks(self):
        f = pd.concat([rows(NYS, 'X', SESS[:5], auc=True), rows(NAS, 'X', SESS[5:10], 30.0, auc=True)])
        self.assertEqual(chains(primary(f), SESS, {}).sid.nunique(), 2)


class TestRenames(unittest.TestCase):
    def test_rename_linked_only_when_unique(self):
        f = pd.concat([rows(NAS, 'FB', SESS[:5], 100.0), rows(NAS, 'META', SESS[5:9], 101.0)])
        links, ambiguous = link_renames(chains(primary(f), SESS, {}), SESS)
        self.assertEqual(links, {f'META@{SESS[5]:%Y%m%d}': f'FB@{SESS[0]:%Y%m%d}'})
        self.assertEqual(ambiguous, 0)
        f2 = pd.concat([f, rows(NAS, 'ZZZ', SESS[5:9], 99.0)])
        links, ambiguous = link_renames(chains(primary(f2), SESS, {}), SESS)
        self.assertEqual(links, {})
        self.assertEqual(ambiguous, 1)

    def test_no_link_across_feeds_or_big_move(self):
        f = pd.concat([rows(NAS, 'FB', SESS[:5], 100.0), rows(NYS, 'META', SESS[5:9], 101.0)])
        self.assertEqual(link_renames(chains(primary(f), SESS, {}), SESS)[0], {})
        f = pd.concat([rows(NAS, 'FB', SESS[:5], 100.0), rows(NAS, 'META', SESS[5:9], 110.0)])
        self.assertEqual(link_renames(chains(primary(f), SESS, {}), SESS)[0], {})


def one(close, volume, open_=None):
    n = len(close)
    return pd.DataFrame({'day': SESS[:n], 'open': close if open_ is None else open_, 'high': close, 'low': close,
                         'close': np.asarray(close, float), 'volume': np.asarray(volume, float)})


class TestSplits(unittest.TestCase):
    def test_detect_split_two_for_one(self):
        c = np.r_[np.full(20, 100.0), np.full(20, 50.0)]
        v = np.r_[np.full(20, 1000.0), np.full(20, 2000.0)]
        self.assertEqual(detect_splits(one(c, v)), [(SESS[20], 2)])

    def test_reverse_split_one_for_ten(self):
        c = np.r_[np.full(20, 1.0), np.full(20, 10.0)]
        v = np.r_[np.full(20, 10000.0), np.full(20, 1000.0)]
        got = detect_splits(one(c, v))
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0][1], 0.1)

    def test_twenty_for_one_detected(self):
        c = np.r_[np.full(20, 2000.0), np.full(20, 100.0)]
        v = np.r_[np.full(20, 100.0), np.full(20, 2000.0)]
        self.assertEqual(detect_splits(one(c, v)), [(SESS[20], 20)])

    def test_three_for_two_sized_crash_is_not_a_split(self):
        c = np.r_[np.full(20, 90.0), np.full(20, 60.0)]          # -33% with a volume spike
        v = np.r_[np.full(20, 1000.0), np.full(20, 2000.0)]
        self.assertEqual(detect_splits(one(c, v)), [])

    def test_implied_events_from_adjusted_reference(self):
        raw = pd.Series(np.r_[np.full(8, 100.0), np.full(6, 25.0), np.full(6, 20.0)], index=SESS[:20])  # 4:1 split
        ref = pd.Series(np.r_[np.full(14, 25.0), np.full(6, 20.0)], index=SESS[:20])                  # then a crash
        ev = implied_events(raw, ref)
        self.assertEqual([d for d, _ in ev], [SESS[8]])
        self.assertAlmostEqual(ev[0][1], 4.0)

    def test_implied_events_ignore_one_bad_reference_bar(self):
        raw = pd.Series(np.full(20, 50.0), index=SESS[:20])
        ref = raw.copy()
        ref.iloc[10] = 54.0                                                    # one bad bar, then back
        self.assertEqual(implied_events(raw, ref), [])

    def test_split_then_wobble_is_one_event(self):
        raw = pd.Series(np.r_[np.full(8, 100.0), 50.0, 52.0, 50.0, np.full(9, 50.0)], index=SESS[:20])
        ref = pd.Series(np.r_[np.full(8, 50.0), 50.0, 50.0, 50.0, np.full(9, 50.0)], index=SESS[:20])  # ref smooth
        ev = implied_events(raw, ref)
        self.assertEqual([d for d, _ in ev], [SESS[8]])
        self.assertAlmostEqual(ev[0][1], 2.0)

    def test_event_dated_on_the_day_the_ratio_moves(self):
        ref = pd.Series(np.full(20, 50.0), index=SESS[:20])
        level = np.r_[np.full(8, 2.0), 2.10, 2.0, np.full(10, 1.0)]       # wobble two sessions before a 2:1 split
        ev = implied_events(ref * level, ref)
        self.assertEqual([d for d, _ in ev], [SESS[10]])

    def test_reverting_dip_before_the_step_is_not_the_event(self):
        ref = pd.Series(np.full(20, 50.0), index=SESS[:20])
        level = np.r_[np.full(8, 1.10), 1.015, 1.10, np.full(10, 1.0)]
        ev = implied_events(ref * level, ref)
        self.assertEqual([d for d, _ in ev], [SESS[10]])

    def test_implied_events_skip_missing_reference_days(self):
        raw = pd.Series([100.0, 50, 50], index=SESS[:3])
        ref = pd.Series([100.0, np.nan, 50], index=SESS[:3])
        self.assertEqual(implied_events(raw, ref), [])

    def test_price_halving_without_volume_is_not_a_split(self):
        c = np.r_[np.full(20, 100.0), np.full(20, 50.0)]
        self.assertEqual(detect_splits(one(c, np.full(40, 1000.0))), [])

    def test_adjust_divides_prices_and_multiplies_volume_before_event(self):
        c = np.r_[np.full(3, 100.0), np.full(3, 50.0)]
        a = adjust(one(c, np.full(6, 1000.0)), [(SESS[3], 2)])
        np.testing.assert_allclose(a.close, 50.0)
        np.testing.assert_allclose(a.volume, [2000.0] * 3 + [1000.0] * 3)
        np.testing.assert_allclose(a.open, 50.0)


class TestVolumeConfirms(unittest.TestCase):
    def test_split_moves_volume_inversely_spinoff_does_not(self):
        c = np.r_[np.full(20, 100.0), np.full(20, 80.0)]
        split = one(c, np.r_[np.full(20, 1000.0), np.full(20, 1250.0)])
        spin = one(c, np.full(40, 1000.0))
        self.assertTrue(volume_confirms(split, SESS[20], 1.25))
        self.assertFalse(volume_confirms(spin, SESS[20], 1.25))


class TestSeriesFactors(unittest.TestCase):
    def test_event_on_later_segment_adjusts_earlier_segments(self):
        c = pd.DataFrame({'sid': ['JEC@1'] * 3 + ['J@4'] * 3, 'series': 'JEC@1', 'day': SESS[:6]})
        f = series_factors(c, {'J@4': [(SESS[5], 1.2)]})
        np.testing.assert_allclose(f, [1.2] * 5 + [1.0])

    def test_other_series_untouched_and_events_multiply(self):
        c = pd.DataFrame({'sid': ['A@1'] * 4 + ['B@1'] * 4, 'series': ['A@1'] * 4 + ['B@1'] * 4,
                          'day': SESS[:4] + SESS[:4]})
        f = series_factors(c, {'A@1': [(SESS[2], 2.0), (SESS[3], 3.0)]})
        np.testing.assert_allclose(f, [6.0, 6.0, 3.0, 1.0, 1, 1, 1, 1])


class TestJumps(unittest.TestCase):
    def test_jumps_skip_explained_days(self):
        c = chains(primary(rows(NYS, 'A', SESS[:6], [10, 10, 10, 40, 40, 40])), SESS, {})
        j = jumps(c, set())
        self.assertEqual(list(j.day), [SESS[3]])
        self.assertAlmostEqual(j.ratio.iloc[0], 4.0)
        self.assertTrue(jumps(c, {(j.sid.iloc[0], SESS[3])}).empty)

    def test_jumps_compare_in_date_order(self):
        c = chains(primary(rows(NYS, 'A', SESS[:6], [10, 10, 10, 40, 40, 40])), SESS, {})
        self.assertEqual(list(jumps(c.iloc[::-1], set()).day), [SESS[3]])


if __name__ == '__main__':
    unittest.main()
