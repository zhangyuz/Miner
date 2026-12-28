import os
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from unittest.mock import Mock, patch

import requests

from intel.config import DEFAULTS
from intel.contracts import Alert, StageState
from intel.health import check_stale, record_error, record_ok, skip_note_key
from intel.store import find, get

from _intel_testdb import IntelDbTestCase

T0 = datetime(2026, 12, 14, 15, 0)
RECEIVERS = ['me@example.com']


class FakeSend:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def __call__(self, subject, body, receivers):
        self.calls.append((subject, body, receivers))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Clock:
    def __init__(self):
        self.seconds = 0.0

    def __call__(self):
        return self.seconds

    def slow(self, send, seconds):
        def sending(*args):
            self.seconds += seconds
            return send(*args)
        return sending


def minutes(n):
    return T0 + timedelta(minutes=n)


class HealthTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.send = FakeSend()

    def check(self, now, settings=DEFAULTS, receivers=RECEIVERS, send=None):
        return check_stale(self.db, settings, now, send=send or self.send, receivers=receivers)

    def state(self, name='x'):
        return get(self.db, StageState, name=name)

    def health_alerts(self):
        return find(self.db, Alert, {'kind': 'health'}, sort=[('created_at', 1)])

    def stop_x_for(self, total_minutes, step=3):
        record_ok(self.db, 'x', now=T0)
        sent = []
        for m in range(step, total_minutes + 1, step):
            record_error(self.db, 'x', RuntimeError('timeline empty'), now=minutes(m))
            sent += self.check(minutes(m))
        return sent

    def test_stored_and_mailed_errors_carry_no_url_secrets(self):
        err = requests.HTTPError('403 Client Error: Forbidden for url: '
                                 'https://feeds.example.com/rss?key=SECRET1&x=1#frag')
        record_ok(self.db, 'news', now=T0)
        record_error(self.db, 'news', f'rss:paid: {err!r}; https://user:SECRET2@feeds.example.com/a',
                     now=minutes(1))
        stored = self.state('news').last_error
        self.assertIn('https://feeds.example.com/rss', stored)
        self.check(minutes(31))
        for text in (stored, self.send.calls[0][1]):
            self.assertNotIn('SECRET1', text)
            self.assertNotIn('SECRET2', text)
            self.assertNotIn('x=1', text)

    def test_acceptance_10_stop_x_for_31_minutes_alerts_once(self):
        alerts = self.stop_x_for(33)
        self.assertEqual(len(self.send.calls), 1)
        self.assertEqual([a.alert_id for a in alerts], [f'health:x:{T0.isoformat()}'])
        subject, body, receivers = self.send.calls[0]
        self.assertIn('x', subject)
        self.assertIn('timeline empty', body)
        self.assertEqual(receivers, RECEIVERS)
        self.assertEqual(self.health_alerts()[0].status, 'sent')
        self.assertEqual(self.check(minutes(60)), [])
        self.assertEqual(len(self.send.calls), 1)

    def test_acceptance_10_restore_sends_one_recovery(self):
        self.stop_x_for(33)
        record_ok(self.db, 'x', now=minutes(36))
        recovered = self.check(minutes(36))
        self.check(minutes(39))
        self.check(minutes(42))
        self.assertEqual(len(self.send.calls), 2)
        self.assertEqual([a.alert_id for a in recovered],
                         [f'health:x:{T0.isoformat()}:recovered'])
        self.assertIn('recovered', self.send.calls[1][0])

    def test_the_bot_is_watched_only_while_discord_is_switched_on(self):
        long_silent = minutes(DEFAULTS.health.stale_minutes.discord_bot + 1)
        record_ok(self.db, 'discord_bot', now=T0)
        for token in ('', ' '):
            with patch.dict(os.environ, {'INTEL_DISCORD_BOT_TOKEN': token}):
                self.assertEqual(self.check(long_silent), [])
        with patch.dict(os.environ, {'INTEL_DISCORD_BOT_TOKEN': 'not-a-token'}):
            self.assertEqual([a.ref_id for a in self.check(long_silent)], ['discord_bot:down'])

    def test_every_outage_is_recorded_before_any_mail_goes_out(self):
        for name in ('x', 'news'):
            record_ok(self.db, name, now=T0)
        with self.assertRaises(KeyboardInterrupt):
            check_stale(self.db, DEFAULTS, minutes(31), send=Mock(side_effect=KeyboardInterrupt),
                        receivers=RECEIVERS)
        self.assertEqual({a.ref_id for a in self.health_alerts()}, {'x:down', 'news:down'})
        self.check(minutes(36))
        self.assertEqual([c[0] for c in self.send.calls], ['Intel: news down'])

    def test_mail_stops_at_the_time_budget_and_goes_on_in_the_next_round(self):
        for name in ('x', 'news', 'enrich'):
            record_ok(self.db, name, now=T0)
        clock = Clock()
        with patch('intel.health.monotonic', clock):
            self.check(minutes(100), send=clock.slow(self.send, DEFAULTS.runtime.health_mail_budget_s))
        self.assertEqual([c[0] for c in self.send.calls], ['Intel: x down'])
        self.check(minutes(105))
        self.assertEqual([c[0] for c in self.send.calls[1:]], ['Intel: news down', 'Intel: enrich down'])

    def test_a_mail_that_ran_out_of_time_between_receivers_says_so(self):
        record_ok(self.db, 'x', now=T0)
        clock = Clock()
        with patch('intel.health.monotonic', clock):
            self.check(minutes(100), receivers=['a@x.com', 'b@x.com'],
                       send=clock.slow(self.send, DEFAULTS.runtime.health_mail_budget_s))
        [alert] = self.health_alerts()
        self.assertEqual((alert.status, alert.last_error), ('failed', 'no time left for every receiver'))
        self.check(minutes(110), receivers=['a@x.com', 'b@x.com'])
        self.assertEqual([c[2] for c in self.send.calls], [['a@x.com'], ['b@x.com']])

    def test_a_refused_receiver_is_retried_without_mailing_the_others_again(self):
        record_ok(self.db, 'x', now=T0)
        mailed = []

        def send(_subject, _body, receivers):
            mailed.extend(receivers)
            return receivers != ['b@x.com'] or mailed.count('b@x.com') > 1
        for now in (minutes(31), minutes(36)):
            check_stale(self.db, DEFAULTS, now, send=send, receivers=['a@x.com', 'b@x.com'])
        self.assertEqual(mailed, ['a@x.com', 'b@x.com', 'b@x.com'])
        [alert] = self.health_alerts()
        self.assertEqual(alert.status, 'sent')
        self.assertNotIn('a@x.com', str(alert))

    def test_never_succeeded_stage_alerts_after_threshold_from_first_record(self):
        record_error(self.db, 'youtube', 'blocked', now=T0)
        record_error(self.db, 'youtube', 'blocked', now=minutes(60))
        self.assertEqual(self.state('youtube').since, T0)
        self.assertEqual(self.check(minutes(120)), [])
        alerts = self.check(minutes(121))
        self.assertEqual([a.alert_id for a in alerts], ['health:youtube:never'])

    def test_failed_send_is_retried_then_settles(self):
        record_ok(self.db, 'x', now=T0)
        self.send.result = False
        self.check(minutes(31))
        self.assertEqual(self.health_alerts()[0].status, 'failed')
        self.send.result = True
        self.check(minutes(41))
        self.check(minutes(51))
        self.assertEqual(len(self.send.calls), 2)
        self.assertEqual(self.health_alerts()[0].status, 'sent')


def et(day, hhmm):
    hour, minute = map(int, hhmm.split(':'))
    local = datetime(2026, 12, day, hour, minute, tzinfo=ZoneInfo('America/New_York'))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


class SkipNoteKeyTest(unittest.TestCase):
    def test_counts_and_ids_are_one_announcement_but_names_are_not(self):
        same = [('news: 3 of 12 failed', 'news: 4 of 13 failed'), ('x: list xlist:42 failed', 'x: list xlist:77 failed'),
                ('scored 2026-12-13', 'scored 2026-11-09')]
        for one, other in same:
            self.assertEqual(skip_note_key(one), skip_note_key(other))
        for one, other in (('the feed fed1 has', 'the feed fed2 has'), ('the feed fed12 has', 'the feed fed13 has'),
                           ('the feed fed-1 has', 'the feed fed-2 has')):
            self.assertNotEqual(skip_note_key(one), skip_note_key(other))


class DailyStageHealthTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.send = FakeSend()

    def check(self, now):
        return check_stale(self.db, DEFAULTS, now, send=self.send, receivers=RECEIVERS)

    def subjects(self):
        return [c[0] for c in self.send.calls]

    def test_friday_brief_does_not_alarm_over_the_weekend(self):
        record_ok(self.db, 'premarket_brief', now=et(11, '08:30'))
        for day, hhmm in ((12, '12:00'), (13, '23:00'), (14, '10:55')):
            self.check(et(day, hhmm))
        self.assertEqual(self.send.calls, [])

    def test_failed_brief_alerts_once_its_slot_grace_is_over(self):
        record_ok(self.db, 'premarket_brief', now=et(11, '08:30'))
        record_error(self.db, 'premarket_brief', 'send failed', now=et(14, '09:30'))
        self.assertEqual(self.check(et(14, '10:59')), [])
        alerts = self.check(et(14, '11:01'))
        self.assertEqual([a.alert_id for a in alerts],
                         [f'health:premarket_brief:{et(11, "08:30").isoformat()}'])
        self.assertEqual(self.subjects(), ['Intel: premarket_brief down'])
        self.assertIn('08:30', self.send.calls[0][1])
        self.assertIn('send failed', self.send.calls[0][1])
        self.check(et(14, '16:00'))
        self.assertEqual(len(self.send.calls), 1)
