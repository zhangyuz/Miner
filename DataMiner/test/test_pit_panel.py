import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from dataminer.pit._panel import adjust, chains, detect_splits, jumps, link_renames, primary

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

    def test_price_halving_without_volume_is_not_a_split(self):
        c = np.r_[np.full(20, 100.0), np.full(20, 50.0)]
        self.assertEqual(detect_splits(one(c, np.full(40, 1000.0))), [])

    def test_adjust_divides_prices_and_multiplies_volume_before_event(self):
        c = np.r_[np.full(3, 100.0), np.full(3, 50.0)]
        a = adjust(one(c, np.full(6, 1000.0)), [(SESS[3], 2)])
        np.testing.assert_allclose(a.close, 50.0)
        np.testing.assert_allclose(a.volume, [2000.0] * 3 + [1000.0] * 3)
        np.testing.assert_allclose(a.open, 50.0)


class TestJumps(unittest.TestCase):
    def test_jumps_skip_explained_days(self):
        c = chains(primary(rows(NYS, 'A', SESS[:6], [10, 10, 10, 40, 40, 40])), SESS, {})
        j = jumps(c, set())
        self.assertEqual(list(j.day), [SESS[3]])
        self.assertAlmostEqual(j.ratio.iloc[0], 4.0)
        self.assertTrue(jumps(c, {(j.sid.iloc[0], SESS[3])}).empty)


if __name__ == '__main__':
    unittest.main()
