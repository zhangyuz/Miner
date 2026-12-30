import unittest

from research.intel_replay import replay_data as replay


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

    def test_keywords_without_a_usable_gdelt_term_are_refused(self):
        with self.assertRaises(ValueError):
            plan_with([a_theme(keywords=('AI', '算力'))])


if __name__ == '__main__':
    unittest.main()
