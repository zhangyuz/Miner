import unittest

from intel.process.alike import Headlines

from fake_embedder import FakeEmbedder


class Vectors(FakeEmbedder):
    OF = {'油价涨': [9, 0], '布油走高': [2, .2], '金价涨': [6, 6], '停火': [0, 3], '地震': [-5, 1]}

    def vector(self, text):
        return self.OF[text]


class HeadlinesTest(unittest.TestCase):
    def test_the_nearest_in_meaning_come_first_whatever_their_length(self):
        told = ['停火', '金价涨', '布油走高']
        headlines = Headlines(Vectors())
        self.assertEqual(headlines.compare([['油价涨'], ['停火']], told, 2).told, [[2, 1], [0, 1]])
        self.assertEqual(headlines.compare([['油价涨']], told, 9).told, [[2, 1, 0]])
        self.assertEqual(headlines.compare([['油价涨']] * 3, told, 1, [0, 2, 3]).told, [[2], [2], []])

    def test_an_event_is_as_near_as_its_nearest_report(self):
        told = ['停火', '金价涨', '布油走高']
        alike = Headlines(Vectors()).compare([['油价涨'], ['油价涨', '停火'], ['停火']], told, 2)
        self.assertEqual(alike.told, [[2, 1], [0, 2], [0, 1]])

    def test_a_headline_is_read_once_as_long_as_every_round_has_it(self):
        embedder = Vectors()
        headlines = Headlines(embedder)
        headlines.compare([['油价涨']], ['停火', '停火', '金价涨'], 1)
        headlines.compare([['布油走高']], ['停火', '油价涨'], 1)
        headlines.compare([['布油走高']], ['停火', '金价涨'], 1)
        headlines.compare([['布油走高']], ['停火'], 1)
        self.assertEqual(embedder.calls, [['油价涨', '停火', '金价涨'], ['布油走高'], ['金价涨']])

    def test_a_group_holds_the_events_near_its_first(self):
        for events, groups in (([['停火'], ['油价涨'], ['地震'], ['布油走高', '停火']], [[0, 3], [1], [2]]),
                               ([['地震', '停火'], ['停火']], [[0, 1]]),
                               ([['油价涨'], ['停火'], ['地震']], [[0], [1], [2]]),
                               ([['地震'], ['油价涨'], ['金价涨'], ['布油走高']], [[0], [1, 3, 2]])):
            for told in ([], ['停火']):
                self.assertEqual(Headlines(Vectors()).compare(events, told, 1).groups, groups)

    def test_with_nothing_told_no_line_is_alike(self):
        self.assertEqual(Headlines(Vectors()).compare([['油价涨'], ['停火']], [], 4).told, [[], []])


if __name__ == '__main__':
    unittest.main()
