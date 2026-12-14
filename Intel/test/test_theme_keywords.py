"""Tokens (zh character bigrams, en words) and c-TF-IDF keywords of theme discovery (WP4.2)."""
import unittest

from intel.themes.keywords import ctfidf, tokens


class TokensTest(unittest.TestCase):

    def test_english(self):
        got = tokens('Hyperscaler signs a 20-year PPA with $oklo; Nuclear is the AI trade! '
                     'https://example.com/x?a=1 via @someone 2026')
        self.assertIn('OKLO', got)                 # cashtag -> symbol
        self.assertIn('PPA', got)                  # acronym kept
        self.assertIn('AI', got)
        self.assertIn('nuclear', got)              # lower-cased word
        self.assertIn('hyperscaler', got)
        for gone in ('the', 'is', 'a', 'with', 'someone', '2026', 'https', 'example', 'com', 'via'):
            self.assertNotIn(gone, got)
        self.assertNotIn('Nuclear', got)

    def test_chinese_bigrams(self):
        got = tokens('数据中心核电，我们今天看好')
        self.assertTrue({'数据', '据中', '中心', '心核', '核电', '看好'} <= got)
        self.assertNotIn('我们', got)              # stop bigram
        self.assertNotIn('，我', got)              # punctuation splits runs
        self.assertEqual(tokens('核'), set())       # a lone ideograph is no bigram

    def test_newswire_filler_dropped(self):
        got = tokens('Firm signed a plan first, said the report; behind the deal this year')
        self.assertEqual(got & {'firm', 'signed', 'plan', 'first', 'said', 'report', 'behind', 'year'},
                         set())
        self.assertIn('deal', got)

    def test_tickers_canonical(self):
        # cashtag, bare upper and bare mixed-case forms of a known ticker are one upper-case term
        got = tokens('Oklo jumps; $oklo and OKLO again; oklo', tickers=('OKLO',))
        self.assertIn('OKLO', got)
        self.assertNotIn('oklo', got)
        # a cashtag in the same text counts as a known ticker
        self.assertEqual(tokens('Vistra rallies, $VST', ) & {'VST', 'vistra'}, {'VST', 'vistra'})
        self.assertNotIn('vst', tokens('vst up; $VST'))
        self.assertIn('ON', tokens('$ON rallies'))            # explicit cashtag beats the stopword
        self.assertNotIn('ON', tokens('turn it on', tickers=('ON',)))

    def test_us_kept(self):
        got = tokens('US grid demand rises for us')
        self.assertIn('US', got)
        self.assertNotIn('us', got)

    def test_extra_stopwords(self):
        self.assertNotIn('reactor', tokens('reactor uprate', extra_stop=('Reactor',)))


class CtfidfTest(unittest.TestCase):

    def test_prefers_distinctive_terms(self):
        nuclear = [{'nuclear', 'stock', 'smr'}, {'nuclear', 'stock', 'uranium'},
                   {'nuclear', 'stock', 'smr'}]
        drugs = [{'obesity', 'stock'}, {'obesity', 'stock', 'glp'}, {'obesity', 'stock'}]
        noise = [{'stock', 'market'}, {'stock', 'lunch'}]
        out = ctfidf([nuclear, drugs, noise], top=3, min_docs=2)
        self.assertEqual(out[0][:2], ['nuclear', 'smr'])
        self.assertNotIn('uranium', out[0])        # one story only
        self.assertEqual(out[1][0], 'obesity')
        self.assertEqual(out[0][2], 'stock')        # in every class: ranked below both

    def test_chinese_bigrams_merge_into_phrases(self):
        docs = [tokens(t) for t in ('数据中心需要核电', '核电公司 数据中心', '数据中心电力')]
        out, = ctfidf([docs], top=5, min_docs=2)
        self.assertEqual(out[:2], ['数据中心', '核电'])
        for part in ('数据', '据中', '中心'):
            self.assertNotIn(part, out)

    def test_deterministic_ties_and_empty(self):
        a = ctfidf([[{'b', 'a'}, {'a', 'b'}], [{'c'}, {'c'}]], top=5, min_docs=1)
        self.assertEqual(a[0], ['a', 'b'])
        self.assertEqual(ctfidf([[], [set()]], top=3, min_docs=1), [[], []])


if __name__ == '__main__':
    unittest.main()
