"""Deploy files that intel depends on: compose services, the env template, the operator README."""
import json
import re
import subprocess
import tempfile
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


ENV_EXAMPLE = DEPLOY / '.env.example'
INTEL_ENV = ('ANTHROPIC_API_KEY', 'INTEL_X_ACCOUNTS', 'INTEL_MAIL_RECEIVERS', 'INTEL_ALLOWED_HOSTS',
             'INTEL_DISCORD_BOT_TOKEN', 'INTEL_DISCORD_GUILD_ID', 'INTEL_DISCORD_CHANNELS')
SHELL_BUILTINS = {'PWD'}


def env_names() -> dict[str, str]:
    lines = ENV_EXAMPLE.read_text(encoding='utf-8').splitlines()
    return dict(line.split('=', 1) for line in lines if line and not line.startswith('#'))


def sourced(line: str) -> str:
    """INTEL_X_ACCOUNTS as deploy.sh sees it after ``set -o allexport; source "$MINER_ENV"``."""
    with tempfile.NamedTemporaryFile('w', suffix='.env', delete=False) as env_file:
        env_file.write(line + '\n')
    try:
        return subprocess.run(['bash', '-c', 'set -o allexport; source "$1"; printf %s "$INTEL_X_ACCOUNTS"',
                               '-', env_file.name], capture_output=True, text=True, check=True).stdout
    finally:
        Path(env_file.name).unlink()


class DeployScriptTest(unittest.TestCase):

    def last_steps(self, failing: str) -> subprocess.CompletedProcess:
        """deploy.sh from its main ``compose up`` on, with a ``docker`` that fails when its arguments hold ``failing``."""
        script = (DEPLOY / 'deploy.sh').read_text(encoding='utf-8')
        steps = script[script.index('COMPOSE_BAKE=true docker compose --project-name miner up --build -d'):]
        docker = f'docker() {{ echo "docker $*"; case "$*" in *"{failing}"*) return 17;; esac; }}'
        return subprocess.run(['bash', '-c', f'set -e\n{docker}\n{steps}'], capture_output=True, text=True, check=False)

    def test_a_failed_intel_step_fails_the_deploy_after_the_other_services_are_up(self):
        done = self.last_steps('--profile intel')
        self.assertNotEqual(done.returncode, 0)
        self.assertLess(done.stdout.index('--project-name miner up --build -d'), done.stdout.index('--profile intel'))
        self.assertIn('the other services are deployed', done.stdout)

    def test_a_good_deploy_ends_with_success(self):
        self.assertEqual(self.last_steps('no such step').returncode, 0)


class DiscordDeployTest(unittest.TestCase):

    def test_the_container_gets_the_discord_settings(self):
        env = compose()['services']['intel']['environment']
        for name in INTEL_ENV[-3:]:
            self.assertIn(f'{name}=${{{name}:-}}', env)

    def bot_loop(self, exits: str) -> str:
        """Output of the entry script's bot loop with a fake bot ending with each of ``exits`` in turn."""
        entry = (DEPLOY / 'intel' / 'docker_entry.sh').read_text(encoding='utf-8')
        loop = re.search(r'^run_discord_bot\(\) \{.*?^\}', entry, re.S | re.M).group(0)
        fake = 'python() { read -r code < codes; sed 1d codes > rest; mv rest codes; return "$code"; }'
        with tempfile.TemporaryDirectory() as work:
            (Path(work) / 'codes').write_text(exits)
            return subprocess.run(['bash', '-c', f'set -u; BOT_RETRY_S=0\n{fake}\n{loop}\nrun_discord_bot'],
                                  cwd=work, capture_output=True, text=True, timeout=60, check=True).stdout

    def test_a_crashed_bot_starts_again_until_it_is_off_for_good(self):
        for final in ('0', '2'):
            out = self.bot_loop(f'1\n137\n{final}\n')
            self.assertEqual((out.count('starting it again'), f'off (exit {final})' in out), (2, True))

    def test_restarting_all_day_stays_below_discords_1000_logins(self):
        entry = (DEPLOY / 'intel' / 'docker_entry.sh').read_text(encoding='utf-8')
        pause = int(re.search(r'^BOT_RETRY_S=\$\{BOT_RETRY_S:-(\d+)\}', entry, re.M).group(1))
        self.assertLess(24 * 3600 / pause, 1000)

    def test_a_dead_bot_does_not_end_the_container(self):
        entry = (DEPLOY / 'intel' / 'docker_entry.sh').read_text(encoding='utf-8')
        self.assertIn('run_discord_bot &\nBOT_PID=$!', entry)
        self.assertIn('wait -n "${PIDS[@]}"', entry)


class EnvTemplateTest(unittest.TestCase):

    def test_every_compose_variable_is_in_the_template(self):
        used = set(re.findall(r'\$\{([A-Z_][A-Z0-9_]*)', (DEPLOY / 'compose.yaml').read_text(encoding='utf-8')))
        self.assertEqual(sorted(used - SHELL_BUILTINS - set(env_names())), [])

    def test_intel_variables_are_names_only(self):
        names = env_names()
        for name in INTEL_ENV:
            with self.subTest(name=name):
                self.assertEqual(names.get(name), '')

    def test_documented_x_accounts_example_survives_source(self):
        example = next(line[2:] for line in ENV_EXAMPLE.read_text(encoding='utf-8').splitlines()
                       if line.startswith("# INTEL_X_ACCOUNTS='"))
        accounts = json.loads(sourced(example))
        self.assertIn(';', accounts[0]['cookies'])
        unquoted = example.replace("INTEL_X_ACCOUNTS='", 'INTEL_X_ACCOUNTS=').rstrip("'")
        with self.assertRaises(ValueError):
            json.loads(sourced(unquoted))


class FirstDeployChecklistTest(unittest.TestCase):

    def test_readme_has_the_first_deploy_steps(self):
        readme = (DEPLOY / 'intel' / 'README.md').read_text(encoding='utf-8')
        self.assertIn('## First deploy', readme)
        for step in ('python -m intel.sources seed', 'add-xlist', 'add-youtube', 'INTEL_MAIL_RECEIVERS',
                     'spend limit', 'docker builder prune'):
            with self.subTest(step=step):
                self.assertIn(step, readme)


if __name__ == '__main__':
    unittest.main()


MEASURED_ANON_PEAK_MB = 2700
REQUIRED_HEADROOM_MB = 800


class IntelMemoryLimitTest(unittest.TestCase):

    def test_limit_leaves_headroom_above_the_measured_full_round_peak(self):
        intel = compose()['services']['intel']
        limit_mb = int(intel['mem_limit'].removesuffix('m'))
        self.assertGreaterEqual(limit_mb, MEASURED_ANON_PEAK_MB + REQUIRED_HEADROOM_MB)
        self.assertEqual(intel['deploy']['resources']['limits']['memory'], f'{limit_mb}M')
