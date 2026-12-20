"""Replay fetch over several machines: one shared pace, rests after rate limits, stop on a block (no network)."""
import json
import os
import shutil
import subprocess
import threading
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import requests

from intel.config import DEFAULTS
from intel.evaluate import replay
from intel.evaluate.replay_nodes import (ANSWER_GRACE_S, MARK, Node, NodePool, NodeUnreachable, PoolBusy, Reply,
                                         ReplyLost, check_node, load_nodes, send_from)
from intel.ingest.gdelt import GdeltBlocked, GdeltClient, GdeltDeadlineExceeded, RateLimiter, build_query
from test_replay import FakeTimeline, a_theme, plan_with

START = datetime(2026, 12, 20, 12)
WORK = Path(__file__).with_name(f'.work_replay_nodes_{os.getpid()}')
OK = Reply(200, '{"timeline": []}')
LIMITED = Reply(429, 'Please limit requests to one every 5 seconds')


class Clock:
    def __init__(self):
        self.now, self.slept = START, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


class WorkDirTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(WORK, ignore_errors=True)
        WORK.mkdir()
        self.addCleanup(shutil.rmtree, WORK, ignore_errors=True)
        self.clock, self.sent, self.replies, self.takes = Clock(), [], {}, {}

    def send(self, node, url, params, headers, timeout):
        connecting, answering = self.takes.get(node.name, (0, 0))
        self.clock.now += timedelta(seconds=connecting)
        self.sent.append((node.name, self.clock.now))
        self.clock.now += timedelta(seconds=answering)
        reply = self.replies.get(node.name, OK)
        reply = reply.pop(0) if isinstance(reply, list) else reply
        if isinstance(reply, Exception):
            raise reply
        return reply

    def pool(self, names=('a', 'b', 'c'), **kwargs):
        got = NodePool([Node(name=n, ssh=n) for n in names], WORK / 'state.json', DEFAULTS, send=self.send,
                       clock=self.clock, sleep=self.clock.sleep, spread=lambda lo, hi: lo, **kwargs)
        self.addCleanup(got.close)
        return got

    def get(self, pool):
        return pool.get('https://example.org', params={}, headers={}, timeout=5)

    def names(self):
        return [name for name, _ in self.sent]


class PaceTest(WorkDirTest):
    def test_nodes_take_turns_and_share_one_request_spacing(self):
        pool = self.pool()
        for _ in range(6):
            self.get(pool)
        self.assertEqual(self.names(), ['a', 'b', 'c', 'a', 'b', 'c'])
        times = [at for _, at in self.sent]
        self.assertTrue(all((b - a).total_seconds() >= DEFAULTS.gdelt.min_interval_s for a, b in zip(times, times[1:])))

    def test_a_restart_keeps_the_spacing_and_the_turn(self):
        first = self.pool()
        self.get(first)
        first.close()
        self.get(self.pool())
        self.assertEqual(self.names(), ['a', 'b'])
        self.assertEqual((self.sent[1][1] - START).total_seconds(), DEFAULTS.gdelt.min_interval_s)

    def test_a_rate_limit_pauses_every_node_and_rests_the_limited_one_longer(self):
        self.replies = {'a': [LIMITED, OK]}
        pool = self.pool(('a', 'b'))
        self.assertEqual(self.get(pool).status_code, 429)
        for _ in range(2):
            self.get(pool)
        self.assertEqual(self.names(), ['a', 'b', 'b'])
        self.assertEqual(self.sent[1][1] - START, timedelta(minutes=DEFAULTS.replay.cool_off_minutes[0]))
        self.clock.now = START + timedelta(minutes=DEFAULTS.replay.node_rest_minutes[0])
        self.get(pool)
        self.assertEqual(self.names()[-1], 'a')

    def test_rests_grow_survive_a_restart_and_reset_after_a_success(self):
        self.replies = {'a': [LIMITED, LIMITED, OK, LIMITED, OK]}
        for _ in range(5):
            pool = self.pool(('a',))
            self.get(pool)
            pool.close()
        gaps = [(b - a).total_seconds() / 60 for (_, a), (_, b) in zip(self.sent, self.sent[1:])]
        first, second = DEFAULTS.replay.node_rest_minutes[:2]
        self.assertEqual(gaps, [first, second, DEFAULTS.gdelt.min_interval_s / 60, first])

    def test_a_limit_notice_with_status_200_counts_as_a_rate_limit(self):
        self.replies = {'a': [Reply(200, LIMITED.text), OK]}
        pool = self.pool(('a',))
        self.get(pool)
        self.get(pool)
        self.assertEqual(self.sent[1][1] - START, timedelta(minutes=DEFAULTS.replay.node_rest_minutes[0]))

    def test_a_wait_past_the_deadline_sends_nothing(self):
        self.replies = {'a': LIMITED}
        pool = self.pool(('a',), until=START + timedelta(minutes=5))
        self.get(pool)
        with self.assertRaises(GdeltDeadlineExceeded):
            self.get(pool)
        self.assertEqual((len(self.sent), self.clock.slept), (1, []))

    def test_a_request_exactly_at_the_deadline_is_still_sent(self):
        pool = self.pool(until=START + timedelta(seconds=DEFAULTS.gdelt.min_interval_s))
        self.get(pool)
        self.get(pool)
        self.assertEqual(len(self.sent), 2)

    def test_the_spacing_is_only_ever_stretched(self):
        asked = []
        pool = NodePool([Node(name='a')], WORK / 'spread.json', DEFAULTS, send=self.send, clock=self.clock,
                        sleep=self.clock.sleep, spread=lambda lo, hi: asked.append((lo, hi)) or hi)
        self.addCleanup(pool.close)
        self.get(pool)
        self.get(pool)
        lowest, highest = asked[0]
        self.assertEqual(lowest, DEFAULTS.gdelt.min_interval_s)
        self.assertGreater(highest, lowest)
        self.assertEqual(self.sent[1][1] - START, timedelta(seconds=highest))

    def test_a_slow_connection_or_a_lost_reply_never_shortens_the_spacing(self):
        self.takes = {'a': (12, 60)}
        self.replies = {'a': requests.ConnectionError('no answer')}
        pool = self.pool(('a', 'b'))
        with self.assertRaises(requests.ConnectionError):
            self.get(pool)
        finished = self.clock.now
        self.get(pool)
        self.assertEqual(self.sent[1][1] - finished, timedelta(seconds=DEFAULTS.gdelt.min_interval_s))

    def test_a_crash_while_sending_still_keeps_the_spacing(self):
        saved = []
        pool = self.pool(('a',))
        pool._send = lambda *args: saved.append(json.loads((WORK / 'state.json').read_text())) or OK
        self.get(pool)
        self.assertEqual(datetime.fromisoformat(saved[0]['next_request_at']) - START,
                         timedelta(seconds=DEFAULTS.gdelt.min_interval_s))

    def test_the_state_directory_is_created(self):
        pool = NodePool([Node(name='a')], WORK / 'new' / 'cache' / 'state.json', DEFAULTS, send=self.send,
                        clock=self.clock, sleep=self.clock.sleep)
        self.addCleanup(pool.close)
        self.get(pool)
        self.assertTrue((WORK / 'new' / 'cache' / 'state.json').exists())

    def test_two_pools_cannot_run_at_once(self):
        self.pool()
        with self.assertRaises(PoolBusy):
            self.pool()


class FailureTest(WorkDirTest):
    def test_an_unreachable_node_is_skipped_for_the_run(self):
        self.replies = {'a': NodeUnreachable('a')}
        pool = self.pool(('a', 'b'))
        for _ in range(3):
            self.assertEqual(self.get(pool).status_code, 200)
        self.assertEqual(self.names(), ['a', 'b', 'b', 'b'])

    def test_no_reachable_node_stops(self):
        self.replies = {'a': NodeUnreachable('a')}
        with self.assertRaises(GdeltBlocked):
            self.get(self.pool(('a',)))

    def test_an_unreadable_reply_stops_every_node_even_after_a_restart(self):
        self.replies = {'a': ReplyLost('a: no reply in its output')}
        pool = self.pool()
        with self.assertRaises(GdeltBlocked):
            self.get(pool)
        pool.close()
        with self.assertRaises(GdeltBlocked):
            self.get(self.pool())
        self.assertEqual(self.names(), ['a'])

    def test_a_block_is_never_retried_from_another_node_even_after_a_restart(self):
        self.replies = {'a': Reply(403, 'Forbidden')}
        pool = self.pool()
        with self.assertRaises(GdeltBlocked):
            self.get(pool)
        pool.close()
        with self.assertRaises(GdeltBlocked):
            self.get(self.pool())
        self.assertEqual(self.names(), ['a'])


class FetchTest(WorkDirTest):
    themes = [a_theme(), a_theme(key='beta', keywords=('beta boom',)), a_theme(key='gamma', keywords=('gamma wave',))]

    def test_a_block_ends_the_fetch_without_asking_for_the_other_themes(self):
        pool = self.pool()
        self.replies = {'a': Reply(403, 'Forbidden')}
        settings = replay.settings_with_cache(str(WORK / 'cache'))
        client = GdeltClient(settings, session=pool, limiter=RateLimiter(sleep=lambda s: None))
        got = replay.fetch_all(client, plan_with(self.themes), settings, pause=self.fail)
        self.assertEqual((got.missing, self.names()), (['alpha', 'beta', 'gamma'], ['a']))

    def test_a_403_without_nodes_also_ends_the_fetch(self):
        fake = FakeTimeline(fail_on=[build_query(['alpha rally'], DEFAULTS.gdelt_client)],
                            error=GdeltBlocked('403'))
        got = replay.fetch_all(fake, plan_with(self.themes), DEFAULTS, pause=self.fail)
        self.assertEqual((got.missing, len(fake.asked)), (['alpha', 'beta', 'gamma'], 1))

    def test_weekly_buckets_end_the_fetch_whatever_their_label(self):
        for label in ('week', 'day', None):
            with self.subTest(label=label):
                shutil.rmtree(WORK / 'cache', ignore_errors=True)
                self.sent.clear()
                rows = [{'date': f'{START - timedelta(days=d):%Y%m%d}T000000Z', 'value': 1, 'norm': 9}
                        for d in (1130, 1123, 1116, 1109)]
                body = {'query_details': {'date_resolution': label}, 'timeline': [{'data': rows}]}
                self.replies = {'a': Reply(200, json.dumps(body))}
                settings = replay.settings_with_cache(str(WORK / 'cache'), window_days=1200)
                pool = self.pool(('a',))
                client = GdeltClient(settings, session=pool, limiter=RateLimiter(sleep=lambda s: None))
                got = replay.fetch_all(client, plan_with(self.themes), settings, pause=self.fail)
                pool.close()
                self.assertEqual((len(got.missing), len(self.sent)), (3, 1))

    def test_too_many_rate_limits_in_a_row_end_the_fetch(self):
        most = DEFAULTS.replay.max_rate_limits_in_a_row
        fake, pauses = FakeTimeline(rate_limits=[True] * 99), []
        got = replay.fetch_all(fake, plan_with(self.themes), DEFAULTS, pause=pauses.append)
        self.assertEqual((len(fake.asked), len(pauses), len(got.missing)), (most, most - 1, 3))


class SendTest(WorkDirTest):
    def test_a_request_really_runs_in_a_separate_interpreter(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers['User-Agent']))
                self.send_response(429 if 'limited' in self.path else 200)
                self.end_headers()
                self.wfile.write('naïve "quoted"'.encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}/'
        here = Node(name='here')
        got = send_from(here, url, {'query': '("a b" OR c)'}, {'User-Agent': 'miner-intel/0.1'}, 10)
        self.assertEqual(got, Reply(200, 'naïve "quoted"'))
        self.assertEqual(seen, [('/?query=%28%22a+b%22+OR+c%29', 'miner-intel/0.1')])
        self.assertEqual(send_from(here, url, {'query': 'limited'}, {}, 10).status_code, 429)

    def test_a_connection_failure_on_the_node_is_a_request_error(self):
        with self.assertRaises(requests.ConnectionError):
            send_from(Node(name='here'), 'http://127.0.0.1:1/', {}, {}, 5)

    def ssh(self, code, stdout=''):
        return patch('intel.evaluate.replay_nodes.subprocess.run',
                     return_value=subprocess.CompletedProcess([], code, stdout, 'boom'))

    def test_a_remote_node_is_reached_by_ssh_without_prompts(self):
        banner = 'Welcome {to} the VPS\n'
        with self.ssh(0, banner + MARK + json.dumps({'status': 200, 'text': 'x'}) + '\nbye\n') as run:
            self.assertEqual(send_from(Node(name='v', ssh='me@vps'), 'http://x', {}, {}, 5), Reply(200, 'x'))
        command = run.call_args.args[0]
        self.assertIn(f'{5 + ANSWER_GRACE_S}]', run.call_args.kwargs['input'])
        self.assertGreater(run.call_args.kwargs['timeout'], 5 + ANSWER_GRACE_S)
        self.assertEqual((command[0], command[-3:]), ('ssh', ['--', 'me@vps', 'python3 -I -']))
        self.assertIn('BatchMode=yes', command)

    def test_output_without_a_reply_is_reported_as_lost(self):
        for stdout in ('', 'Welcome\n', MARK + '{"status": 4', MARK + '{}'):
            with self.subTest(stdout=stdout), self.ssh(0, stdout), self.assertRaises(ReplyLost):
                send_from(Node(name='v', ssh='vps'), 'http://x', {}, {}, 5)

    def test_a_request_ends_itself_before_the_coordinator_stops_waiting(self):
        release = threading.Event()

        class Drip(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                while not release.wait(0.2):
                    try:
                        self.wfile.write(b'x')
                        self.wfile.flush()
                    except OSError:
                        return

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Drip)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        with patch('intel.evaluate.replay_nodes.ANSWER_GRACE_S', 0), \
                self.assertRaisesRegex(requests.ConnectionError, 'exit'):
            send_from(Node(name='here'), f'http://127.0.0.1:{server.server_port}/', {}, {}, 1)

    def test_ssh_failure_or_no_python_means_unreachable(self):
        for code in (255, 127):
            with self.ssh(code), self.assertRaises(NodeUnreachable):
                send_from(Node(name='v', ssh='vps'), 'http://x', {}, {}, 5)

    def test_a_node_that_dies_midway_is_a_request_error(self):
        with self.ssh(1), self.assertRaises(requests.ConnectionError):
            send_from(Node(name='v', ssh='vps'), 'http://x', {}, {}, 5)
        with patch('intel.evaluate.replay_nodes.subprocess.run', side_effect=subprocess.TimeoutExpired('ssh', 5)), \
                self.assertRaises(requests.ConnectionError):
            send_from(Node(name='v', ssh='vps'), 'http://x', {}, {}, 5)

    def test_checking_a_node_opens_a_connection_only(self):
        with self.ssh(0, f'Welcome\n{MARK}"ok"\n'):
            self.assertEqual(check_node(Node(name='v', ssh='vps'), 'https://example.org/api'), 'ok')
        with self.ssh(255):
            self.assertIn('boom', check_node(Node(name='v', ssh='vps'), 'https://example.org/api'))


class NodesFileTest(WorkDirTest):
    def write(self, rows):
        path = WORK / 'nodes.json'
        path.write_text(json.dumps(rows))
        return path

    def test_nodes_load_from_a_file(self):
        got = load_nodes(self.write([{'name': 'mac'}, {'name': 'v1', 'ssh': 'root@10.0.0.1'}]))
        self.assertEqual([(n.name, n.ssh) for n in got], [('mac', None), ('v1', 'root@10.0.0.1')])

    def test_empty_repeated_or_option_like_nodes_are_refused(self):
        for rows in ([], [{'name': 'a'}, {'name': 'a'}], [{'name': 'a', 'ssh': '-oProxyCommand=x'}],
                     [{'name': 'a', 'ssh': 'host; rm'}], [{'name': 'a', 'ssh': 'v'}, {'name': 'b', 'ssh': 'v'}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                load_nodes(self.write(rows))

    def test_the_cli_fetches_through_the_nodes(self):
        themes = WORK / 'themes.json'
        themes.write_text(plan_with([a_theme()]).model_dump_json())
        nodes = self.write([{'name': 'v1', 'ssh': 'vps'}])
        with patch.object(replay, 'GdeltClient', return_value=FakeTimeline()) as client:
            code = replay.main(['fetch', '--themes', str(themes), '--cache', str(WORK), '--nodes', str(nodes),
                                '--window-days', '1200'])
        self.assertEqual(code, 0)
        self.assertIsInstance(client.call_args.kwargs['session'], NodePool)
        self.assertEqual(client.call_args.args[0].gdelt.max_timespan_days, 1200)

    def test_a_fetch_without_nodes_obeys_a_saved_block(self):
        themes = WORK / 'themes.json'
        themes.write_text(plan_with([a_theme()]).model_dump_json())
        (WORK / 'nodes-state.json').write_text('{"blocked": "HTTP 403"}')
        with patch('intel.evaluate.replay_nodes.subprocess.run', side_effect=AssertionError('sent')), \
                patch('requests.Session.get', side_effect=AssertionError('sent')):
            self.assertEqual(replay.main(['fetch', '--themes', str(themes), '--cache', str(WORK)]), 1)

    def test_a_zero_day_window_is_refused(self):
        with self.assertRaises(ValueError):
            replay.settings_with_cache(str(WORK), window_days=0)

    def test_the_cli_checks_every_node(self):
        nodes = self.write([{'name': 'v1', 'ssh': 'vps'}, {'name': 'v2', 'ssh': 'vps2'}])
        for answers, code in ((['ok', 'ok'], 0), (['ok', 'no route'], 1)):
            with patch.object(replay, 'check_node', side_effect=answers):
                self.assertEqual(replay.main(['check-nodes', '--nodes', str(nodes)]), code)


if __name__ == '__main__':
    unittest.main()
