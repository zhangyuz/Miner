"""WP-I: container paths from env (volumes in production, config values elsewhere)."""
import unittest
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import RoundResult
from intel.tasks._env import EMBED_CACHE_ENV, GDELT_CACHE_ENV, X_POOL_DB_ENV, with_env_paths
from intel.tasks._stage import run_stage

from _intel_testdb import IntelDbTestCase


class EnvPathsTest(unittest.TestCase):
    def test_unset_keeps_the_same_settings(self):
        self.assertIs(with_env_paths(DEFAULTS, {}), DEFAULTS)
        self.assertIs(with_env_paths(DEFAULTS, {EMBED_CACHE_ENV: '  ', GDELT_CACHE_ENV: ''}),
                      DEFAULTS)

    def test_env_overrides_each_path(self):
        got = with_env_paths(DEFAULTS, {EMBED_CACHE_ENV: '/v/models', GDELT_CACHE_ENV: '/v/gdelt',
                                        X_POOL_DB_ENV: '/v/x.db'})
        self.assertEqual((got.embed.cache_dir, got.gdelt_client.cache_dir, got.x.pool_db),
                         ('/v/models', '/v/gdelt', '/v/x.db'))
        # everything else untouched
        self.assertEqual(got.embed.model_copy(update={'cache_dir': DEFAULTS.embed.cache_dir}),
                         DEFAULTS.embed)
        self.assertEqual(got.cadence, DEFAULTS.cadence)

    def test_one_override_leaves_the_others(self):
        got = with_env_paths(DEFAULTS, {GDELT_CACHE_ENV: '/v/gdelt'})
        self.assertEqual(got.gdelt_client.cache_dir, '/v/gdelt')
        self.assertEqual(got.embed.cache_dir, DEFAULTS.embed.cache_dir)
        self.assertEqual(got.x.pool_db, DEFAULTS.x.pool_db)


class StageUsesEnvPathsTest(IntelDbTestCase):
    def test_round_sees_env_paths(self):
        seen = []

        def round_(db, settings):
            seen.append(settings.embed.cache_dir)
            return RoundResult()

        with patch.dict('os.environ', {EMBED_CACHE_ENV: '/v/models'}):
            run_stage('news', round_, db=self.db, settings=DEFAULTS)
        self.assertEqual(seen, ['/v/models'])


if __name__ == '__main__':
    unittest.main()
