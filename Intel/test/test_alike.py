import unittest

from intel.process.alike import Headlines

from fake_embedder import FakeEmbedder


class Vectors(FakeEmbedder):
    OF = {'油价涨': [9, 0], '布油走高': [2, .2], '金价涨': [6, 6], '停火': [0, 3]}

    def vector(self, text):
        return self.OF[text]


class HeadlinesTest(unittest.TestCase):
    def test_the_nearest_in_meaning_come_first_whatever_their_length(self):
        told = ['停火', '金价涨', '布油走高']
        headlines = Headlines(Vectors())
        self.assertEqual(headlines.most_alike([['油价涨'], ['停火']], told, 2), [[2, 1], [0, 1]])
        self.assertEqual(headlines.most_alike([['油价涨']], told, 9), [[2, 1, 0]])

    def test_an_event_is_as_near_as_its_nearest_report(self):
        told = ['停火', '金价涨', '布油走高']
        alike = Headlines(Vectors()).most_alike([['油价涨'], ['油价涨', '停火'], ['停火']], told, 2)
        self.assertEqual(alike, [[2, 1], [0, 2], [0, 1]])

    def test_a_headline_is_read_once_as_long_as_every_round_has_it(self):
        embedder = Vectors()
        headlines = Headlines(embedder)
        headlines.most_alike([['油价涨']], ['停火', '停火', '金价涨'], 1)
        headlines.most_alike([['布油走高']], ['停火', '油价涨'], 1)
        headlines.most_alike([['布油走高']], ['停火', '金价涨'], 1)
        headlines.most_alike([['布油走高']], ['停火'], 1)
        self.assertEqual(embedder.calls, [['油价涨', '停火', '金价涨'], ['布油走高'], ['金价涨']])

    def test_with_nothing_told_there_is_nothing_alike(self):
        embedder = Vectors()
        self.assertEqual(Headlines(embedder).most_alike([['油价涨'], ['停火']], [], 4), [[], []])
        self.assertEqual(embedder.calls, [])


if __name__ == '__main__':
    unittest.main()
