import unittest

import numpy as np

from intel.themes.hdbscan import hdbscan_labels


def blobs(seed=0, n=20, centres=3, spread=0.1, noise=10, dim=5):
    rng = np.random.default_rng(seed)
    parts = [rng.normal(0, spread, (n, dim)) + 2.0 * i for i in range(centres)]
    parts.append(rng.uniform(-3, 2.0 * centres + 2, (noise, dim)))
    return np.vstack(parts)


class HdbscanTest(unittest.TestCase):
    def test_three_blobs_and_noise(self):
        labels = hdbscan_labels(blobs(), 5, 3)
        for i in range(3):
            block = labels[20 * i:20 * (i + 1)]
            self.assertEqual(len(set(block.tolist())), 1, block)
            self.assertNotEqual(block[0], -1)
        self.assertEqual(sorted({int(labels[20 * i]) for i in range(3)}), [0, 1, 2])
        self.assertGreaterEqual(int((labels[60:] == -1).sum()), 8)

    def test_non_finite_rows_are_noise(self):
        x = blobs()
        bad = x.copy()
        bad[3, 1], bad[25, 0], bad[61] = np.nan, np.inf, -np.inf
        with self.assertLogs('intel.themes.hdbscan', 'WARNING') as logs:
            labels = hdbscan_labels(bad, 5, 3)
        self.assertIn('3 non-finite', logs.output[0])
        self.assertEqual(labels[[3, 25, 61]].tolist(), [-1, -1, -1])
        keep = np.ones(len(x), dtype=bool)
        keep[[3, 25, 61]] = False
        self.assertEqual(labels[keep].tolist(), hdbscan_labels(x[keep], 5, 3).tolist())

    def test_too_few_points_all_noise(self):
        self.assertEqual(hdbscan_labels(blobs()[:4], 5, 3).tolist(), [-1] * 4)
        self.assertEqual(hdbscan_labels(np.zeros((0, 3)), 5, 3).tolist(), [])

    def test_a_cluster_is_split_only_into_more_stable_ones(self):
        rng = np.random.default_rng(1)

        def line(*centres, spread):
            return np.concatenate([rng.normal(centre, spread, 12) for centre in centres])[:, None]
        far = line(50, spread=0.1)
        for name, x, sizes in (('two dense halves', np.vstack([line(0, 4, spread=0.1), far]), [12, 12, 12]),
                               ('two overlapping halves', np.vstack([line(0, 0.3, spread=0.4), far]), [24, 12])):
            for min_cluster_size in (5, 12):
                with self.subTest(name, min_cluster_size=min_cluster_size):
                    labels = hdbscan_labels(x, min_cluster_size, 3)
                    self.assertEqual(np.bincount(labels + 1)[1:].tolist(), sizes)

    def test_two_points_can_be_a_cluster(self):
        x = np.array([0.0, 0.1, 5.0, 5.2, 9.0, 9.3])[:, None]
        self.assertEqual(hdbscan_labels(x, 2, 1).tolist(), [0, 0, 1, 1, 2, 2])


if __name__ == '__main__':
    unittest.main()
