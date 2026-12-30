import os
import re
import signal
import subprocess
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / 'Deploy'
CELERY_SERVICES = ('miner', 'maintainer', 'browserscraper')


def compose() -> dict:
    return yaml.safe_load((DEPLOY / 'compose.yaml').read_text(encoding='utf-8'))


class ResearchTest(unittest.TestCase):
    def test_no_service_uses_or_installs_the_research_code(self):
        packages = {path.parent.name for path in ROOT.glob('*/pyproject.toml')} - {'Research'}
        self.assertIn('MinerService', packages)
        uses = re.compile(r'^\s*(from|import) research\b|[/"\']Research\b|"research"', re.M)
        files = [path for name in packages for path in (ROOT / name).rglob('*')
                 if path.suffix in ('.py', '.toml') and not {'test', 'build', 'examples'} & set(path.parts)]
        files += [path for path in DEPLOY.rglob('*') if path.is_file() and 'test' not in path.parts
                  and (path.name.startswith('Dockerfile') or path.suffix in ('.sh', '.yaml'))]
        self.assertEqual([str(path.relative_to(ROOT)) for path in files
                          if uses.search(path.read_text(encoding='utf-8', errors='replace'))], [])


class ComposeTest(unittest.TestCase):
    def test_qdrant_is_not_published_on_the_host(self):
        self.assertNotIn('ports', compose()['services']['qdrant'])

    def test_the_log_of_every_container_stays_below_100_mb(self):
        for name, service in compose()['services'].items():
            with self.subTest(name):
                options = service['logging']['options']
                self.assertEqual(int(options['max-size'].removesuffix('m')) * int(options['max-file']), 100)

    def test_no_container_can_take_all_the_memory(self):
        for name, service in compose()['services'].items():
            if service.get('profiles') != ['trading']:
                with self.subTest(name):
                    self.assertIn('mem_limit', service)

    def test_what_keeps_data_or_runs_tasks_gets_the_time_to_stop(self):
        for name in ('mongodb', 'redis', 'rabbitmq', 'qdrant', 'intel', *CELERY_SERVICES):
            with self.subTest(name):
                self.assertEqual(compose()['services'][name].get('stop_grace_period'), '60s')

    def test_the_message_broker_knows_its_memory_limit(self):
        settings = (DEPLOY / 'rabbitmq' / 'rabbitmq.conf').read_text(encoding='utf-8')
        known = re.search(r'^total_memory_available_override_value = (\d+)GB$', settings, re.M)
        self.assertEqual(f'{known.group(1)}g', compose()['services']['rabbitmq']['mem_limit'])

    def test_every_volume_belongs_to_a_service(self):
        used = {mount.split(':')[0] for service in compose()['services'].values()
                for mount in service.get('volumes', [])}
        self.assertLessEqual(set(compose()['volumes']), used)


FAKE_CELERY = '''
trap 'echo "$2 told to stop" >> log; sleep 1; echo "$2 ended" >> log; exit' TERM
[ "$2" = worker ] && bash celery --app=fake pool &
echo "$2 runs" >> log
while true; do sleep 0.1; done
'''


class StopTest(unittest.TestCase):
    def test_the_running_task_of_a_worker_ends_before_the_container(self):
        with tempfile.TemporaryDirectory() as work:
            log = Path(work) / 'log'
            (Path(work) / 'celery').write_text(FAKE_CELERY)
            container = subprocess.Popen(
                ['bash', '-c', f'bash celery --app=fake worker & exec {DEPLOY}/common/run_until_stopped.sh'],
                cwd=work, start_new_session=True)
            self.addCleanup(stop_group, container.pid)
            wait_until(lambda: log.exists() and log.read_text().count('runs') == 2 and waits(container.pid))
            log.unlink()
            container.send_signal(signal.SIGTERM)
            self.assertEqual(container.wait(WATCHDOG_S), 0)
            self.assertEqual(log.read_text().splitlines(), ['worker told to stop', 'worker ended'])

    def test_the_signal_reaches_the_script_that_waits(self):
        copied = (DEPLOY / 'deploy.sh').read_text(encoding='utf-8')
        for service, release in (('miner', 'RELEASE_DIR'), ('maintainer', 'MAINTAINER_RELEASE_DIR'),
                                 ('browserscraper', 'BROWSERSCRAPER_RELEASE_DIR')):
            with self.subTest(service):
                self.assertIn('\nENTRYPOINT ["/miner_release/docker_entry.sh"]\n',
                              (DEPLOY / service / 'Dockerfile').read_text(encoding='utf-8'))
                self.assertIn(f'cp -a $MY_DIR/common/run_until_stopped.sh ${release}/\n', copied)


FAKE_COMMANDS = {
    'nc': 'exit 0', 'sudo': 'cat > /dev/null', 'sleep': 'exec /bin/sleep 0.2',
    'Xvfb': 'touch .X11-unix/X99; exec /bin/sleep 60',
    'celery': 'echo "$2 on ${DISPLAY:-no screen}" >> log', 'run_until_stopped.sh': 'echo "waits as $$" >> log',
    'run_service_as_prod_uds.sh': 'exit 0'}


class EntryTest(unittest.TestCase):
    def start(self, service: str, **fakes: str) -> subprocess.Popen:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)
        for name, body in {**FAKE_COMMANDS, **fakes}.items():
            (self.work / name).write_text(f'#!/bin/bash\n{body}\n')
            (self.work / name).chmod(0o755)
        (self.work / '.X11-unix').mkdir()
        for left_behind in ('.X99-lock', '.X11-unix/X99'):
            (self.work / left_behind).touch()
        script = (DEPLOY / service / 'docker_entry.sh').read_text(encoding='utf-8')
        (self.work / 'entry').write_text(re.sub('/miner_release|/tmp', folder.name, script))
        entry = subprocess.Popen(['bash', 'entry'], cwd=self.work, start_new_session=True, stderr=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 env={'PATH': f'{folder.name}:{os.environ["PATH"]}', 'HOME': folder.name})
        self.addCleanup(stop_group, entry.pid)
        return entry

    def log(self) -> list[str]:
        log = self.work / 'log'
        return log.read_text().splitlines() if log.exists() else []

    def test_the_script_becomes_the_one_that_waits(self):
        for service, screen in (('miner', 'no screen'), ('maintainer', 'no screen'), ('browserscraper', ':99')):
            with self.subTest(service):
                entry = self.start(service)
                self.assertEqual(entry.wait(WATCHDOG_S), 0)
                self.assertIn(f'worker on {screen}', self.log())
                self.assertIn(f'waits as {entry.pid}', self.log())
        self.assertFalse((self.work / '.X99-lock').exists())

    def test_the_worker_is_the_last_to_start(self):
        for service in CELERY_SERVICES:
            with self.subTest(service):
                self.assertEqual(self.start(service).wait(WATCHDOG_S), 0)
                self.assertTrue(self.log()[-2].startswith('worker on'), self.log())

    def test_a_container_that_still_waits_for_the_broker_stops_at_once(self):
        for service in CELERY_SERVICES:
            with self.subTest(service):
                entry = self.start(service, nc='echo asked >> log; exit 1')
                wait_until(lambda: 'asked' in self.log())
                entry.send_signal(signal.SIGTERM)
                self.assertEqual(entry.wait(WATCHDOG_S), 0)

    def test_once_the_worker_runs_only_the_waiting_script_answers_a_stop(self):
        for service in CELERY_SERVICES:
            with self.subTest(service):
                entry = self.start(service, celery='[ "$2" != worker ] || kill -TERM $PPID')
                self.assertEqual(entry.wait(WATCHDOG_S), -signal.SIGTERM)

    def test_browserscraper_waits_up_to_a_minute_for_its_screen(self):
        for naps, answer in ((59, 0), (61, 1)):
            with self.subTest(naps=naps):
                nap = f'echo >> naps; [ $(wc -l < naps) -lt {naps} ] || touch .X11-unix/X99'
                self.assertEqual(self.start('browserscraper', Xvfb='exit 0', sleep=nap).wait(WATCHDOG_S), answer)

    def test_browserscraper_without_a_screen_starts_again(self):
        for screen in ('exit 1', 'exec /bin/sleep 600'):
            with self.subTest(screen):
                entry = self.start('browserscraper', Xvfb=screen, sleep='exit 0')
                self.assertNotEqual(entry.wait(WATCHDOG_S), 0)
                self.assertEqual(self.log(), [])


ENV_EXAMPLE = DEPLOY / '.env.example'
INTEL_ENV = ('ANTHROPIC_API_KEY', 'INTEL_X_ACCOUNTS', 'INTEL_MAIL_RECEIVERS', 'INTEL_ALLOWED_HOSTS',
             'INTEL_DISCORD_BOT_TOKEN', 'INTEL_DISCORD_GUILD_ID', 'INTEL_DISCORD_CHANNELS')
WATCHDOG_S = 60


def wait_until(done) -> None:
    watchdog = time.monotonic() + WATCHDOG_S
    while not done():
        if time.monotonic() > watchdog:
            raise TimeoutError('the processes did not start')
        time.sleep(0.05)


def stop_group(pid: int) -> None:
    with suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)


def waits(pid: int) -> bool:
    return subprocess.run(['pgrep', '-P', str(pid), '-x', 'tail'], capture_output=True, check=False).returncode == 0


def env_names() -> dict[str, str]:
    lines = ENV_EXAMPLE.read_text(encoding='utf-8').splitlines()
    return dict(line.split('=', 1) for line in lines if line and not line.startswith('#'))


class DeployScriptTest(unittest.TestCase):
    def last_steps(self, failing: str) -> subprocess.CompletedProcess:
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
    def bot_loop(self, exits: str) -> str:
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
        self.assertEqual(sorted(used - set(env_names())), [])

    def test_intel_variables_are_names_only(self):
        names = env_names()
        for name in INTEL_ENV:
            with self.subTest(name=name):
                self.assertEqual(names.get(name), '')


if __name__ == '__main__':
    unittest.main()
