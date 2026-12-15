"""WP5.4 call decisions (pure)."""
import unittest
from datetime import datetime

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import ThemeMetric
from intel.scoring.calls import decide_calls

from _scoring_kit import theme

AS_OF, NOW = datetime(2026, 12, 10, 22), datetime(2026, 12, 10, 22, 20)
BASKETED = theme(1, datetime(2026, 11, 1), basket=(('AAA', 0.25),))


def row(stage, rise=0.0, fade=0.0, **contributions):
    return ThemeMetric(theme_id=BASKETED.theme_id, period='day', ts=datetime(2026, 12, 10), stage=stage,
                       rise_score=rise, fade_score=fade, attn_ratio=2.0, rs_change=-0.04, sentiment=0.9,
                       contributions=contributions)


def decide(r, previous, settings=DEFAULTS, subject=BASKETED, now=NOW, cooled=frozenset()):
    return decide_calls(subject, r, previous, '20261210', AS_OF, now, settings, cooled)


class DecideCallsTest(unittest.TestCase):
    def test_fade_stage_change_calls_fade_with_the_stage_first(self):
        for stage in ('crowded', 'fading'):
            got, = decide(row(stage, fade=0.1, **{'fade:rs_weakening': 0.1}), 'mainstream')
            self.assertEqual((got.direction, got.call.reasons),
                             ('fade', [f'阶段变为{"拥挤见顶" if stage == "crowded" else "降温"}',
                                       '相对 SPY 强弱转弱（-4.0%）']))

    def test_same_stage_as_before_is_not_a_change(self):
        self.assertEqual(decide(row('fading', fade=0.1, **{'fade:rs_weakening': 0.1}), 'fading'), [])

    def test_threshold_is_inclusive(self):
        at = DEFAULTS.calls.rise_min_score
        got, = decide(row('emerging', rise=at, **{'rise:attn_ratio': at}), 'emerging')
        self.assertEqual((got.direction, got.call.score, got.call.reasons), ('rise', at, ['关注度加速 2.0 倍']))
        self.assertEqual(decide(row('emerging', rise=at - 1e-9, **{'rise:attn_ratio': at}), 'emerging'), [])

    def test_both_directions_can_be_called(self):
        got = decide(row('mainstream', rise=0.6, fade=0.6, **{'rise:attn_ratio': 0.6,
                                                               'fade:rs_weakening': 0.6}), 'mainstream')
        self.assertEqual([d.direction for d in got], ['rise', 'fade'])
        self.assertEqual(got[0].call.contributions, {'attn_ratio': 0.6})

    def test_no_reason_no_call(self):
        settings = IntelSettings.model_validate({'calls': {'rise_min_score': 0.0}})
        self.assertEqual(decide(row('mainstream'), 'mainstream', settings), [])

    def test_missing_basket_is_reported_not_called(self):
        bare = theme(2, datetime(2026, 11, 1))
        got, = decide(row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1}), 'nascent', subject=bare)
        self.assertEqual((got.direction, got.call, got.missing_basket), ('rise', None, True))

    def test_alerting_stages_from_config(self):
        settings = IntelSettings.model_validate({'calls': {'rise_stages': ['mainstream']}})
        got, = decide(row('mainstream', rise=0.1, **{'rise:attn_ratio': 0.1}), 'emerging', settings)
        self.assertEqual(got.call.reasons[0], '阶段变为主流')
        self.assertEqual(decide(row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1}), 'nascent', settings), [])


class CooldownTest(unittest.TestCase):
    def test_a_stage_change_in_a_cooled_direction_makes_no_call(self):
        self.assertEqual(decide(row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1}), 'nascent',
                                cooled=frozenset({'rise'})), [])

    def test_a_score_call_is_not_cooled(self):
        got, = decide(row('emerging', rise=0.6, **{'rise:attn_ratio': 0.6}), 'nascent', cooled=frozenset({'rise'}))
        self.assertEqual((got.direction, got.call.reasons[0]), ('rise', '阶段变为升温'))

    def test_the_other_direction_is_not_cooled(self):
        got, = decide(row('fading', fade=0.1, **{'fade:rs_weakening': 0.1}), 'mainstream',
                      cooled=frozenset({'rise'}))
        self.assertEqual(got.direction, 'fade')


class LateCallTest(unittest.TestCase):
    def test_a_call_created_on_a_later_market_date_says_so_last(self):
        late = datetime(2026, 12, 12, 2, 30)
        got, = decide(row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1}), 'nascent', now=late)
        self.assertEqual(got.call.reasons,
                         ['阶段变为升温', '关注度加速 2.0 倍', '补算：12月11日生成，自该日收盘起评'])
        self.assertEqual(got.call.created_at, late)

    def test_a_call_created_the_same_market_evening_is_on_time(self):
        evening = datetime(2026, 12, 11, 4, 59)
        got, = decide(row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1}), 'nascent', now=evening)
        self.assertEqual(got.call.reasons, ['阶段变为升温', '关注度加速 2.0 倍'])


if __name__ == '__main__':
    unittest.main()
