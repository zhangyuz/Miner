"""The numpy HDBSCAN of theme discovery (WP4.2): clusters, noise, edge cases; parity with
scikit-learn when it is installed (it is not in the conda test env)."""
import importlib.util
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

    def test_labels_ordered_by_first_point(self):
        labels = hdbscan_labels(blobs(), 5, 3)
        self.assertEqual([int(labels[0]), int(labels[20]), int(labels[40])], [0, 1, 2])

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

    def test_no_single_root_cluster(self):
        # one blob alone is the root: without allow_single_cluster it is not selected
        rng = np.random.default_rng(1)
        self.assertEqual(set(hdbscan_labels(rng.normal(0, 0.1, (30, 4)), 5, 3).tolist()), {-1})

    def test_duplicates_stay_finite(self):
        x = np.vstack([np.zeros((6, 3)), np.ones((6, 3)), [[5, 5, 5]]])
        labels = hdbscan_labels(x, 5, 3)
        self.assertEqual(labels[:6].tolist(), [0] * 6)
        self.assertEqual(labels[6:12].tolist(), [1] * 6)
        self.assertEqual(int(labels[12]), -1)

    def test_deterministic(self):
        x = blobs(seed=3)
        self.assertEqual(hdbscan_labels(x, 5, 3).tolist(), hdbscan_labels(x, 5, 3).tolist())

    def test_min_samples_above_n_is_clamped(self):
        labels = hdbscan_labels(blobs(n=6, noise=0, centres=2), 3, 50)
        self.assertEqual(len(labels), 12)


@unittest.skipUnless(importlib.util.find_spec('sklearn'), 'scikit-learn not installed')
class SklearnParityTest(unittest.TestCase):

    def test_same_partition_as_sklearn(self):
        from sklearn.cluster import HDBSCAN  # pylint: disable=import-outside-toplevel,import-error
        for seed in range(5):
            x = blobs(seed=seed, n=15 + seed, centres=3 + seed % 2, spread=0.3, noise=12)
            ours = hdbscan_labels(x, 5, 3)
            ref = HDBSCAN(min_cluster_size=5, min_samples=3).fit(x).labels_
            pairs = {(int(a), int(b)) for a, b in zip(ours, ref)}
            self.assertEqual(len(pairs), len({a for a, _ in pairs}), seed)   # same partition
            self.assertEqual(len(pairs), len({b for _, b in pairs}), seed)
            self.assertEqual(ours.tolist().count(-1), ref.tolist().count(-1), seed)


if __name__ == '__main__':
    unittest.main()
