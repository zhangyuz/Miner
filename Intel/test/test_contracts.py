"""Invariants of the layer contracts: illegal shapes cannot be constructed."""
import unittest
from datetime import datetime

from pydantic import ValidationError

from intel.contracts import (Alert, BasketMember, Call, Item, RoundResult, Story, Theme,
                             ThemeMetric, TickerMention, alert_id, new_story_id, new_theme_id,
                             utcnow)

T0 = datetime(2026, 12, 13, 15, 0)


def item(**kw):
    base = dict(item_id='x:1', kind='tweet', source_key='xlist:L1', published_at=T0,
                fetched_at=T0, text='hello')
    base.update(kw)
    return Item(**base)


def theme(**kw):
    base = dict(theme_id=new_theme_id(), name_zh='核电', name_en='Nuclear', first_seen=T0,
                last_active=T0)
    base.update(kw)
    return Theme(**base)


def story(**kw):
    base = dict(story_id=new_story_id(), first_seen=T0, last_seen=T0, item_count=1,
                author_count=1, source_kinds=['x_list'])
    base.update(kw)
    return Story(**base)


def call(**kw):
    base = dict(theme_id=new_theme_id(), trade_date='20261211', as_of=T0, created_at=T0,
                direction='rise', score=0.8,
                stage='emerging', reasons=['attention accelerating'], contributions={'attn': 0.5},
                basket=[BasketMember(symbol='OKLO', weight=0.25)])
    base.update(kw)
    return Call(**base)


class ContractsTest(unittest.TestCase):
    def test_aware_datetime_becomes_naive_utc(self):
        it = item(published_at='2026-12-13T10:00:00-05:00')
        self.assertEqual(it.published_at, datetime(2026, 12, 13, 15, 0))
        self.assertIsNone(it.published_at.tzinfo)

    def test_item_kind_must_match_prefix(self):
        with self.assertRaises(ValidationError):
            item(item_id='x:1', kind='news')
        with self.assertRaises(ValidationError):
            item(item_id='foo', kind='news')
        for item_id, kind in [('x:1', 'tweet'), ('yt:abc', 'video'), ('rss:ab12', 'news'),
                              ('gdelt:ab12', 'news')]:
            self.assertEqual(item(item_id=item_id, kind=kind).kind, kind)

    def test_extra_field_rejected(self):
        with self.assertRaises(ValidationError):
            item(bogus=1)

    def test_symbol_normalized(self):
        self.assertEqual(TickerMention(symbol=' $brk.b ', source='cashtag').symbol, 'BRK.B')
        for bad in ('TOOLONGXX', '1ABC', ''):
            with self.assertRaises(ValidationError):
                TickerMention(symbol=bad, source='cashtag')

    def test_theme_merge_state(self):
        with self.assertRaises(ValidationError):
            theme(status='merged')
        with self.assertRaises(ValidationError):
            theme(status='active', merged_into=new_theme_id())
        target = new_theme_id()
        self.assertEqual(theme(status='merged', merged_into=target).merged_into, target)

    def test_basket_rules(self):
        with self.assertRaises(ValidationError):
            BasketMember(symbol='OKLO', weight=0.3)
        with self.assertRaises(ValidationError):
            theme(basket=[BasketMember(symbol='OKLO', weight=0.2),
                          BasketMember(symbol='oklo', weight=0.1)])
        five = [BasketMember(symbol=s, weight=0.25) for s in ('A', 'B', 'C', 'D', 'E')]
        with self.assertRaises(ValidationError):
            theme(basket=five)
        self.assertEqual(len(theme(basket=five[:4]).basket), 4)

    def test_story_rules(self):
        with self.assertRaises(ValidationError):
            story(first_seen=T0, last_seen=datetime(2026, 12, 13, 14, 0))
        primary = new_theme_id()
        with self.assertRaises(ValidationError):
            story(primary_theme_id=primary, secondary_theme_ids=[primary])

    def test_call_needs_reason_and_basket(self):
        with self.assertRaises(ValidationError):
            call(reasons=[])
        with self.assertRaises(ValidationError):
            call(basket=[])
        with self.assertRaises(ValidationError):
            call(trade_date='2026-12-13')
        self.assertEqual(call().direction, 'rise')

    def test_summary_length(self):
        from intel.contracts import Annotation
        ann = dict(lang='en', market_relevant=True, event_type='earnings', stance='bullish',
                   is_fact=True, breaking_candidate=False, model='claude-haiku-5-5',
                   annotated_at=T0)
        self.assertEqual(Annotation(summary_zh='好' * 280, **ann).stance, 'bullish')
        with self.assertRaises(ValidationError):
            Annotation(summary_zh='好' * 281, **ann)

    def test_new_ids_match_patterns(self):
        self.assertNotEqual(new_theme_id(), new_theme_id())
        self.assertNotEqual(new_story_id(), new_story_id())
        theme(theme_id=new_theme_id())
        story(story_id=new_story_id())
        with self.assertRaises(ValidationError):
            theme(theme_id='th_XYZ')

    def test_datetimes_truncated_to_milliseconds(self):
        it = item(published_at=datetime(2026, 12, 13, 15, 0, 0, 123456))
        self.assertEqual(it.published_at.microsecond, 123000)

    def test_utcnow_is_naive_and_millisecond(self):
        now = utcnow()
        self.assertIsNone(now.tzinfo)
        self.assertEqual(now.microsecond % 1000, 0)

    def test_theme_cannot_merge_into_itself_or_end_before_start(self):
        tid = new_theme_id()
        with self.assertRaises(ValidationError):
            theme(theme_id=tid, status='merged', merged_into=tid)
        with self.assertRaises(ValidationError):
            theme(first_seen=T0, last_active=datetime(2026, 12, 13, 14, 0))

    def test_metric_ts_aligned_to_period(self):
        tid = new_theme_id()
        ThemeMetric(theme_id=tid, period='hour', ts=datetime(2026, 12, 13, 15, 0))
        ThemeMetric(theme_id=tid, period='day', ts=datetime(2026, 12, 11))
        with self.assertRaises(ValidationError):
            ThemeMetric(theme_id=tid, period='hour', ts=datetime(2026, 12, 13, 15, 7, 3))
        with self.assertRaises(ValidationError):
            ThemeMetric(theme_id=tid, period='day', ts=datetime(2026, 12, 11, 15, 0))

    def test_alert_claim_before_send(self):
        a = Alert(alert_id=alert_id('breaking', 'st_1'), kind='breaking', ref_id='st_1',
                  created_at=T0)
        self.assertEqual(a.alert_id, 'breaking:st_1')
        self.assertEqual(a.status, 'pending')
        self.assertIsNone(a.sent_at)
        with self.assertRaises(ValidationError):
            Alert(alert_id='x', kind='breaking', ref_id='st_1', created_at=T0, status='sent')

    def test_briefs_have_their_own_alert_kind(self):
        from intel.contracts import AlertKind
        self.assertEqual(AlertKind('brief'), AlertKind.BRIEF)     # not counted as health alerts

    def test_story_remembers_breaking_judgments(self):
        s = story()
        self.assertEqual((s.breaking_checked_at, s.breaking_checked_authors, s.breaking_check_requests,
                          s.breaking_reason), (None, 0, 0, ''))
        with self.assertRaises(ValidationError):
            story(breaking_check_requests=-1)

    def test_story_remembers_discovery_outcomes(self):
        s = story()
        self.assertEqual((s.discover_rejected_at, s.discover_failed_at), (None, None))
        self.assertEqual(story(discover_rejected_at=T0, discover_failed_at=T0).discover_failed_at, T0)

    def test_stage_state_has_a_data_field_for_round_memory(self):
        from intel.contracts import StageState
        self.assertEqual(StageState(name='x').data, {})
        self.assertEqual(StageState(name='x', data={'refresh': ['th_1']}).data['refresh'], ['th_1'])

    def test_story_assigned_at_marks_the_unassigned_pool(self):
        self.assertIsNone(story().assigned_at)
        pooled = story(assigned_at=T0)          # assignment ran, no theme fitted
        self.assertIsNone(pooled.primary_theme_id)
        self.assertEqual(pooled.assigned_at, T0)

    def test_story_merged_into(self):
        live = story()
        self.assertIsNone(live.merged_into)
        gone = story(item_count=0, author_count=0, merged_into='st_aaaaaaaaaaaa')
        self.assertEqual(gone.merged_into, 'st_aaaaaaaaaaaa')
        with self.assertRaises(ValidationError):
            story(item_count=0, author_count=0)          # only a merged story may be empty
        with self.assertRaises(ValidationError):
            story(story_id=live.story_id, merged_into=live.story_id)   # never into itself

    def test_round_result_fail(self):
        r = RoundResult()
        self.assertTrue(r.ok)
        r.fail('x')
        self.assertFalse(r.ok)
        self.assertEqual(r.errors, ['x'])

    def test_round_result_skip_keeps_ok(self):
        r = RoundResult()
        r.skip('x: disabled')
        self.assertTrue(r.ok)
        self.assertEqual(r.skipped, ['x: disabled'])
        self.assertEqual(r.errors, [])

    def test_item_wave2_markers_default_empty(self):
        i = item()
        self.assertFalse(i.date_estimated)
        self.assertIsNone(i.clustered_at)
        i2 = item(date_estimated=True, clustered_at=T0)
        self.assertTrue(i2.date_estimated)
        self.assertEqual(i2.clustered_at, T0)


if __name__ == '__main__':
    unittest.main()
