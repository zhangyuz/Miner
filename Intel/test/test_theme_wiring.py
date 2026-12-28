import unittest
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import RoundResult
from intel.llm.fake import FakeLLM
from intel.tasks import process

DB = object()


def result(saved=0, error=None, skip=None):
    r = RoundResult(saved=saved)
    if error:
        r.fail(error)
    if skip:
        r.skip(skip)
    return r


class ThemeHooksTest(unittest.TestCase):
    def setUp(self):
        self.client, self.store = FakeLLM(), object()
        patches = [patch('intel.llm.make_client', return_value=self.client),
                   patch('intel.tasks._resources.vector_store', return_value=self.store)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_a_failing_discovery_still_maintains(self):
        with patch('intel.themes.discover.run_discover_round', side_effect=RuntimeError('boom')), \
                patch('intel.themes.maintain.run_maintain_round', return_value=result(1)) as kept, \
                patch('intel.store.vectors.prune_items', return_value=0):
            got = process.run_discover_round(DB, DEFAULTS)
        kept.assert_called_once()
        self.assertFalse(got.ok)
        self.assertEqual(got.saved, 1)
        self.assertTrue(got.errors[0].startswith('discover: RuntimeError'))


if __name__ == '__main__':
    unittest.main()
