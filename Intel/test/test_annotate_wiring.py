"""The annotate hooks in intel.tasks.process call WP2.3 with the configured client and the
process-wide ticker linker; no API key means no annotate runs are chained."""
import unittest
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.llm.fake import FakeLLM
from intel.tasks import process

DB = object()


class AnnotateHooksTest(unittest.TestCase):

    def test_backlog_is_zero_without_a_usable_client(self):
        with patch('intel.llm.make_client', return_value=FakeLLM(available=False)), \
                patch('intel.process.annotate.annotation_backlog', return_value=7) as counted:
            self.assertEqual(process.count_annotation_backlog(DB, DEFAULTS), 0)
        counted.assert_not_called()

    def test_backlog_excludes_in_flight_via_the_client(self):
        client = FakeLLM()
        with patch('intel.llm.make_client', return_value=client), \
                patch('intel.process.annotate.annotation_backlog', return_value=7) as counted:
            self.assertEqual(process.count_annotation_backlog(DB, DEFAULTS), 7)
        counted.assert_called_once_with(DB, DEFAULTS, client)

    def test_round_uses_client_and_shared_linker(self):
        client, linker, result = FakeLLM(), object(), object()
        with patch('intel.llm.make_client', return_value=client), \
                patch('intel.tasks._resources.linker', return_value=linker), \
                patch('intel.process.annotate.run_annotate_round', return_value=result) as ran:
            self.assertIs(process.run_annotate_round(DB, DEFAULTS), result)
        ran.assert_called_once_with(DB, DEFAULTS, client, linker)

    def test_stories_cluster_after_linking_and_embedding(self):
        self.assertEqual([name for name, _ in process.ENRICH_STAGES], ['tickers', 'embed', 'stories', 'breaking'])

    def test_stories_stage_uses_the_shared_vector_store(self):
        store, result = object(), object()
        with patch('intel.tasks._resources.vector_store', return_value=store), \
                patch('intel.process.stories.cluster_pending', return_value=result) as ran:
            self.assertIs(process.stories_stage(DB, DEFAULTS), result)
        ran.assert_called_once_with(DB, DEFAULTS, store)

    def test_annotate_stage_has_a_stale_threshold(self):
        self.assertIn('annotate', type(DEFAULTS.health.stale_minutes).model_fields)


if __name__ == '__main__':
    unittest.main()
