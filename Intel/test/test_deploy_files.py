"""Deploy files that intel depends on: compose services, the env template, the operator README."""
import unittest
from pathlib import Path

import yaml

DEPLOY = Path(__file__).resolve().parents[2] / 'Deploy'


def compose() -> dict:
    return yaml.safe_load((DEPLOY / 'compose.yaml').read_text(encoding='utf-8'))


class QdrantExposureTest(unittest.TestCase):

    def test_qdrant_is_not_published_on_the_host(self):
        self.assertNotIn('ports', compose()['services']['qdrant'])

    def test_intel_reaches_qdrant_on_the_compose_network(self):
        env = compose()['services']['intel']['environment']
        self.assertIn('INTEL_QDRANT_URL=http://miner-qdrant:6333', env)

    def test_readme_explains_how_to_reach_qdrant(self):
        readme = (DEPLOY / 'intel' / 'README.md').read_text(encoding='utf-8')
        self.assertIn('docker exec', readme)
        self.assertIn('miner-qdrant', readme)


if __name__ == '__main__':
    unittest.main()
