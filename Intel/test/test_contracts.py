"""Invariants of the layer contracts: illegal shapes cannot be constructed."""
import unittest
from datetime import datetime

from pydantic import ValidationError

from intel.contracts import (BasketMember, Call, Item, RoundResult, Story, Theme, TickerMention,
                             new_story_id, new_theme_id)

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
    base = dict(theme_id=new_theme_id(), trade_date='20261211', direction='rise', score=0.8,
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

    def test_round_result_fail(self):
        r = RoundResult()
        self.assertTrue(r.ok)
        r.fail('x')
        self.assertFalse(r.ok)
        self.assertEqual(r.errors, ['x'])


if __name__ == '__main__':
    unittest.main()
