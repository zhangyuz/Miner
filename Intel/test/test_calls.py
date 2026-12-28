import unittest
from datetime import datetime

from intel.config import DEFAULTS
from intel.contracts import ThemeMetric
from intel.scoring.calls import decide_calls

from _scoring_kit import theme

AS_OF, NOW = datetime(2026, 12, 10, 22), datetime(2026, 12, 10, 22, 20)
BASKETED = theme(1, datetime(2026, 11, 1), basket=(('AAA', 0.25),))


def row(stage, rise=0.0, fade=0.0, **contributions):
    return ThemeMetric(theme_id=BASKETED.theme_id, period='day', ts=datetime(2026, 12, 10), stage=stage,
                       rise_score=rise, fade_score=fade, attn_ratio=2.0, rs_change=-0.04, sentiment=0.9,
                       contributions=contributions)


def decide(r, previous, subject=BASKETED, now=NOW, cooled=frozenset()):
    return decide_calls(subject, r, previous, AS_OF, now, DEFAULTS, cooled)


class DecideCallsTest(unittest.TestCase):
    def test_same_stage_as_before_is_not_a_change(self):
        self.assertEqual(decide(row('fading', fade=0.1, **{'fade:rs_weakening': 0.1}), 'fading'), [])

    def test_threshold_is_inclusive(self):
        at = DEFAULTS.calls.rise_min_score
        got, = decide(row('emerging', rise=at, **{'rise:attn_ratio': at}), 'emerging')
        self.assertEqual((got.direction, got.score, got.reasons), ('rise', at, ['关注度加速 2.0 倍']))
        self.assertEqual(decide(row('emerging', rise=at - 1e-9, **{'rise:attn_ratio': at}), 'emerging'), [])

    def test_both_directions_can_be_called(self):
        got = decide(row('mainstream', rise=0.6, fade=0.6, **{'rise:attn_ratio': 0.6,
                                                               'fade:rs_weakening': 0.6}), 'mainstream')
        self.assertEqual([d.direction for d in got], ['rise', 'fade'])
        self.assertEqual(got[0].contributions, {'attn_ratio': 0.6})

    def test_a_theme_without_a_basket_gets_no_call(self):
        rising = row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1})
        self.assertEqual(len(decide(rising, 'nascent')), 1)
        self.assertEqual(decide(rising, 'nascent', subject=theme(2, datetime(2026, 11, 1))), [])

    def test_a_stage_change_in_a_cooled_direction_makes_no_call(self):
        self.assertEqual(decide(row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1}), 'nascent',
                                cooled=frozenset({'rise'})), [])

    def test_a_call_created_on_a_later_market_date_says_so_last(self):
        late = datetime(2026, 12, 12, 2, 30)
        got, = decide(row('emerging', rise=0.1, **{'rise:attn_ratio': 0.1}), 'nascent', now=late)
        self.assertEqual(got.reasons,
                         ['阶段变为升温', '关注度加速 2.0 倍', '补算：12月11日生成，自该日收盘起评'])
        self.assertEqual(got.created_at, late)


if __name__ == '__main__':
    unittest.main()
