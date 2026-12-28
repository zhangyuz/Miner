import json
import tempfile
import unittest
from pathlib import Path

from intel.evaluate import replay_data as replay


def plan_with(themes, **dates) -> replay.ReplayPlan:
    raw = {'version': 1, 'fetch_start': '2023-10-01', 'fit_start': '2024-01-01', 'check_start': '2024-02-01',
           'break_start': '2024-03-01',
           'end': '2024-04-01', 'themes': themes, **dates}
    return replay.ReplayPlan.model_validate(raw)


def a_theme(key='alpha', basket=('AAA', 'BBB', 'CCC', 'DDD', 'EEE'), keywords=('alpha rally',), polarity=1):
    return {'key': key, 'name_zh': '甲', 'name_en': 'Alpha', 'polarity': polarity,
            'keywords': list(keywords), 'basket': list(basket)}


class PlanFileTest(unittest.TestCase):
    def test_the_packaged_theme_file_validates(self):
        plan = replay.load_plan()
        self.assertEqual(len(plan.themes), 30)
        self.assertEqual(len({t.key for t in plan.themes}), 30)
        self.assertLess(plan.fetch_start, plan.fit_start)
        self.assertLess(plan.fit_start, plan.check_start)
        self.assertLess(plan.check_start, plan.break_start)
        self.assertLess(plan.break_start, plan.end)
        for theme in plan.themes:
            self.assertTrue(5 <= len(theme.basket) <= 15, theme.key)
            self.assertIn(theme.polarity, (1, -1))

    def test_a_basket_outside_five_to_fifteen_symbols_is_refused(self):
        with self.assertRaises(ValueError):
            plan_with([a_theme(basket=('AAA', 'BBB'))])
        with self.assertRaises(ValueError):
            plan_with([a_theme(basket=tuple(f'S{n}' for n in range(16)))])

    def test_repeated_keys_symbols_or_unordered_dates_are_refused(self):
        with self.assertRaises(ValueError):
            plan_with([a_theme(), a_theme()])
        with self.assertRaises(ValueError):
            plan_with([a_theme(basket=('AAA', 'AAA', 'BBB', 'CCC', 'DDD'))])
        with self.assertRaises(ValueError):
            plan_with([a_theme()], break_start='2023-12-01')
        for same in ({'fit_start': '2023-10-01'}, {'check_start': '2024-01-01'}, {'break_start': '2024-02-01'},
                     {'end': '2024-03-01'}):
            with self.subTest(same=same), self.assertRaises(ValueError):
                plan_with([a_theme()], **same)

    def test_at_most_the_configured_keywords_query_gdelt_and_dropped_ones_are_recorded(self):
        limit = replay.MAX_KEYWORDS
        with self.assertRaises(ValueError):
            plan_with([a_theme(keywords=tuple(f'term {n}' for n in range(limit + 1)))])
        theme = {**a_theme(keywords=tuple(f'term {n}' for n in range(limit))), 'dropped_keywords': ['term x']}
        self.assertEqual(plan_with([theme]).themes[0].dropped_keywords, ['term x'])

    def test_the_spec_examples_come_first_in_the_packaged_file(self):
        keys = [t.key for t in replay.load_plan().themes]
        self.assertEqual(keys[:8], ['ai_compute', 'nuclear', 'glp1', 'tariffs', 'quantum', 'gold', 'btc_miners',
                                    'regional_banks'])

    def test_keywords_without_a_usable_gdelt_term_are_refused(self):
        with self.assertRaises(ValueError):
            plan_with([a_theme(keywords=('AI', '算力'))])

    def test_theme_ids_are_stable_and_valid(self):
        plan = plan_with([a_theme(), a_theme(key='beta')])
        ids = [replay.theme_id(t.key) for t in plan.themes]
        self.assertEqual(ids, [replay.theme_id('alpha'), replay.theme_id('beta')])
        self.assertRegex(ids[0], r'^th_[0-9a-f]{12}$')
        self.assertNotEqual(ids[0], ids[1])

    def test_a_plan_loads_from_a_given_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'themes.json'
            path.write_text(json.dumps({'version': 2, 'fetch_start': '2023-10-01', 'fit_start': '2024-01-01',
                                        'check_start': '2024-02-01', 'break_start': '2024-03-01',
                                        'end': '2024-04-01',
                                        'themes': [a_theme()]}))
            self.assertEqual(replay.load_plan(path).version, 2)


if __name__ == '__main__':
    unittest.main()
