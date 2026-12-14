"""Theme stages: assignment every cadence.assign interval; discovery then maintenance every
cadence.discover interval, with the process-wide vector store and the configured LLM client."""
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

    def test_assignment_uses_the_shared_store_and_client(self):
        got = result(3)
        with patch('intel.themes.assign.run_assign_round', return_value=got) as ran:
            self.assertIs(process.run_assign_round(DB, DEFAULTS), got)
        ran.assert_called_once_with(DB, DEFAULTS, self.store, self.client)

    def test_discovery_then_maintenance_then_vector_retention(self):
        calls = []
        with patch('intel.themes.discover.run_discover_round',
                   side_effect=lambda *a: calls.append(('discover', a)) or result(2, skip='naming off')), \
                patch('intel.themes.maintain.run_maintain_round',
                      side_effect=lambda *a: calls.append(('maintain', a)) or result(1)), \
                patch('intel.store.vectors.prune_items',
                      side_effect=lambda *a, **kw: calls.append(('retention', a, kw)) or 4):
            got = process.run_discover_round(DB, DEFAULTS)
        self.assertEqual([name for name, _ in process.THEME_STAGES],
                         ['discover', 'maintain', 'vector_retention'])
        self.assertEqual(calls[:2], [('discover', (DB, DEFAULTS, self.store, self.client)),
                                     ('maintain', (DB, DEFAULTS, self.store))])
        (name, args, kw), = calls[2:]
        self.assertEqual((name, args, kw['retention_days']),
                         ('retention', (self.store,), DEFAULTS.embed.item_retention_days))
        self.assertTrue(got.ok)
        self.assertEqual(got.saved, 3)
        self.assertEqual(got.skipped, ['discover: naming off'])

    def test_a_failing_discovery_still_maintains(self):
        with patch('intel.themes.discover.run_discover_round', side_effect=RuntimeError('boom')), \
                patch('intel.themes.maintain.run_maintain_round', return_value=result(1)) as kept, \
                patch('intel.store.vectors.prune_items', return_value=0):
            got = process.run_discover_round(DB, DEFAULTS)
        kept.assert_called_once()
        self.assertFalse(got.ok)
        self.assertEqual(got.saved, 1)
        self.assertTrue(got.errors[0].startswith('discover: RuntimeError'))

    def test_theme_stages_have_stale_thresholds(self):
        stale = DEFAULTS.health.stale_minutes
        self.assertGreaterEqual(stale.assign_themes, 4 * DEFAULTS.cadence.assign_minutes)
        self.assertGreaterEqual(stale.discover_themes, 3 * DEFAULTS.cadence.discover_minutes)


if __name__ == '__main__':
    unittest.main()
