"""WP1.4 GDELT DOC 2.0 client: query builder, limiter, disk cache, fetch/retry/parse, chunking. No network."""
import unittest

from intel.config import DEFAULTS
from intel.ingest.gdelt import build_query

CFG = DEFAULTS.gdelt_client


class ConfigTest(unittest.TestCase):
    def test_client_section_defaults(self):
        cfg = DEFAULTS.gdelt_client
        self.assertEqual(cfg.max_attempts, 4)
        self.assertEqual(DEFAULTS.gdelt.min_interval_s, 6.0)
        self.assertEqual(set(cfg.chunk_hours), {'day', 'hour', '15min'})
        self.assertTrue(cfg.base_url.startswith('https://api.gdeltproject.org/'))


class QueryTest(unittest.TestCase):
    def test_phrases_quoted_and_or_grouped(self):
        self.assertEqual(build_query(['nuclear power', 'uranium'], CFG),
                         '("nuclear power" OR uranium) sourcelang:english')

    def test_single_term_has_no_parentheses(self):
        self.assertEqual(build_query(['uranium'], CFG), 'uranium sourcelang:english')

    def test_short_single_word_dropped_but_short_word_in_phrase_kept(self):
        self.assertEqual(build_query(['AI', 'AI chips'], CFG), '"AI chips" sourcelang:english')

    def test_non_ascii_keywords_dropped(self):
        self.assertEqual(build_query(['核电', 'uranium'], CFG), 'uranium sourcelang:english')

    def test_syntax_characters_stripped(self):
        q = build_query(['"rare earths"', '(lithium)', '-cobalt', 'theme:TAX', 'S&P 500'], CFG)
        self.assertEqual(q, '("rare earths" OR lithium OR cobalt OR "theme TAX" OR "S&P 500") sourcelang:english')

    def test_case_insensitive_dedupe_keeps_first(self):
        self.assertEqual(build_query(['Uranium', 'uranium ', ' URANIUM'], CFG), 'Uranium sourcelang:english')

    def test_max_terms(self):
        cfg = CFG.model_copy(update={'max_terms': 2})
        self.assertEqual(build_query(['alpha', 'bravo', 'charlie'], cfg), '(alpha OR bravo) sourcelang:english')

    def test_max_query_chars(self):
        words = [f'keyword{i:03d}' for i in range(200)]
        q = build_query(words, CFG)
        self.assertLessEqual(len(q), CFG.max_query_chars)
        self.assertTrue(q.startswith('(keyword000 OR keyword001'))
        self.assertTrue(q.endswith(') sourcelang:english'))

    def test_nothing_usable_raises(self):
        for keywords in ([], ['AI', '核电', '""', '  ']):
            with self.assertRaises(ValueError):
                build_query(keywords, CFG)

    def test_without_english_filter(self):
        self.assertEqual(build_query(['uranium', 'nuclear'], CFG, english=False), '(uranium OR nuclear)')


if __name__ == '__main__':
    unittest.main()
