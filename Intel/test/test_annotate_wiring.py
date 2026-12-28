import unittest

from intel.tasks import process

DB = object()


class AnnotateHooksTest(unittest.TestCase):
    def test_stories_cluster_after_linking_and_embedding(self):
        self.assertEqual([name for name, _ in process.ENRICH_STAGES], ['tickers', 'embed', 'stories', 'breaking'])


if __name__ == '__main__':
    unittest.main()
