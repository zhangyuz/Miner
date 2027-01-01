import unittest
from math import cos, pi, sin

import numpy as np

from intel.themes.branches import topics


def fan(centre, n=6, width=0.05):
    """n unit vectors in the plane around this angle."""
    return [(cos(a), sin(a)) for a in centre + width * np.linspace(-1, 1, n)]


class TopicsTest(unittest.TestCase):
    def topics(self, *fans, min_size=5, min_cohesion=0.6, same_topic=0.9):
        return topics(np.array([p for group in fans for p in group]), min_size, 3, min_cohesion, same_topic)

    def test_two_distant_groups_are_two_topics_in_the_order_of_their_rows(self):
        both = fan(0), fan(pi / 2)
        self.assertEqual(self.topics(*both), [[*range(6)], [*range(6, 12)]])
        self.assertEqual(self.topics(*both, same_topic=-0.1), [[*range(12)]])
        mixed = [p for pair in zip(*both) for p in pair]
        self.assertEqual(self.topics(mixed), [[*range(0, 12, 2)], [*range(1, 12, 2)]])

    def test_two_close_groups_are_one_topic(self):
        self.assertEqual(self.topics(fan(0), fan(0.3)), [[*range(12)]])
        self.assertEqual(self.topics(fan(0), fan(0.3), same_topic=0.99), [[*range(6)], [*range(6, 12)]])

    def test_points_in_between_do_not_join_two_topics(self):
        between = fan(pi / 4, n=9, width=pi / 4 - 0.12)
        for cohesion in (0.6, 0.95):
            first, second = self.topics(fan(0), between, fan(pi / 2), min_cohesion=cohesion)
            self.assertLessEqual({*range(6)}, {*first})
            self.assertLessEqual({*range(15, 21)}, {*second})

    def test_what_is_not_cohesive_is_cut_down_to_what_is(self):
        self.assertEqual(self.topics(fan(0), fan(1, n=4, width=0.6)), [[*range(10)]])
        self.assertEqual(self.topics(fan(0), fan(1, n=4, width=0.6), min_cohesion=0.99), [[*range(6)]])

    def test_small_groups_are_left_out(self):
        self.assertEqual(self.topics(fan(0), fan(pi / 2, n=4), min_cohesion=0.95), [[*range(6)]])
        self.assertEqual(self.topics(fan(0), fan(pi / 2, n=4), min_size=4), [[*range(6)], [*range(6, 10)]])
        self.assertEqual((self.topics(fan(0, n=4)), self.topics(fan(0, n=5))), ([], [[*range(5)]]))
        self.assertEqual(topics(np.zeros((0, 2)), 5, 3, 0.6, 0.9), [])
