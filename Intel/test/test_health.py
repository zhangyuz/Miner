"""Stage health: one alert per outage, one recovery, never two emails for one event."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from unittest.mock import Mock, patch

import requests

from intel.config import DEFAULTS
from intel.contracts import Alert, AlertUpdate, StageState
from intel.health import RoundMail, check_stale, expect_stages, mail_receivers, record_error, record_ok, skip_note_key
from intel.store import find, get, insert_new, set_fields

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
    """``monotonic`` that moves only when a mail is sent through ``slow``."""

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
        """X ok at T0, then every ``step`` minutes a failed round and a health check."""
        record_ok(self.db, 'x', now=T0)
        sent = []
        for m in range(step, total_minutes + 1, step):
            record_error(self.db, 'x', RuntimeError('timeline empty'), now=minutes(m))
            sent += self.check(minutes(m))
        return sent

    # ------------------------------------------------------------ recording

    def test_record_ok_and_error_keep_other_fields(self):
        record_ok(self.db, 'x', now=T0)
        set_fields(self.db, StageState, {'name': 'x'}, watermark=T0)
        record_error(self.db, 'x', 'e' * 2000, now=minutes(1))
        record_ok(self.db, 'x', now=minutes(2))
        s = self.state()
        self.assertEqual((s.last_ok_at, s.last_error_at, s.watermark),
                         (minutes(2), minutes(1), T0))
        self.assertEqual(len(s.last_error), DEFAULTS.runtime.error_chars)

    def test_stored_and_mailed_errors_carry_no_url_secrets(self):
        """A paid feed URL may carry a token in its query or credentials in its authority."""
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

    def test_error_from_exception_without_message_names_its_type(self):
        record_error(self.db, 'news', TimeoutError(), now=T0)
        self.assertEqual(self.state('news').last_error, 'TimeoutError')

    # ------------------------------------------------------------ acceptance #10

    def test_acceptance_10_stop_x_for_31_minutes_alerts_once(self):
        alerts = self.stop_x_for(33)
        self.assertEqual(len(self.send.calls), 1)
        self.assertEqual([a.alert_id for a in alerts], [f'health:x:{T0.isoformat()}'])
        subject, body, receivers = self.send.calls[0]
        self.assertIn('x', subject)
        self.assertIn('timeline empty', body)
        self.assertEqual(receivers, RECEIVERS)
        self.assertEqual(self.health_alerts()[0].status, 'sent')
        # still down: further checks send nothing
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

    def test_not_alerted_at_exactly_the_threshold(self):
        self.stop_x_for(30)
        self.assertEqual(self.send.calls, [])

    # ------------------------------------------------------------ what counts as down

    def test_worker_stopped_without_errors_still_alerts(self):
        record_ok(self.db, 'news', now=T0)
        self.check(minutes(31))
        self.assertEqual(len(self.send.calls), 1)

    def test_never_ran_stage_is_not_alerted(self):
        self.check(minutes(500))
        self.assertEqual(self.send.calls, [])

    def test_an_expected_stage_that_never_starts_is_alerted_after_its_threshold(self):
        expect_stages(self.db, DEFAULTS, T0)
        expect_stages(self.db, DEFAULTS, minutes(25))
        self.assertEqual(self.check(minutes(29)), [])
        self.assertEqual([a.alert_id for a in self.check(minutes(31))], ['health:x:never', 'health:news:never'])

    def test_every_scheduled_stage_is_expected_but_not_the_optional_bot(self):
        expect_stages(self.db, DEFAULTS, T0)
        names = {s.name for s in find(self.db, StageState, {})}
        self.assertEqual(names, {'x', 'news', 'youtube', 'enrich', 'annotate', 'assign_themes', 'discover_themes',
                                 'discord_posts', 'gdelt', 'theme_metrics', 'after_close', 'grade_calls',
                                 'premarket_brief', 'close_report', 'video_summaries', 'video_speech'})

    def test_the_bot_is_watched_only_while_discord_is_switched_on(self):
        long_silent = minutes(DEFAULTS.health.stale_minutes.discord_bot + 1)
        record_ok(self.db, 'discord_bot', now=T0)
        for token in ('', ' '):
            with patch.dict(os.environ, {'INTEL_DISCORD_BOT_TOKEN': token}):
                self.assertEqual(self.check(long_silent), [])
        with patch.dict(os.environ, {'INTEL_DISCORD_BOT_TOKEN': 'not-a-token'}):
            self.assertEqual([a.ref_id for a in self.check(long_silent)], ['discord_bot:down'])

    def test_scoring_that_fails_all_evening_is_alerted(self):
        for name in ('after_close', 'grade_calls'):                       # T0 is a Monday, 10:00 ET
            record_ok(self.db, name, now=T0)
            record_error(self.db, name, 'mongo', now=minutes(8 * 60))
        self.assertEqual(self.check(minutes(14 * 60 + 40)), [])
        self.assertEqual([a.ref_id for a in self.check(minutes(14 * 60 + 50))], ['after_close:down', 'grade_calls:down'])

    def test_a_recovery_is_mailed_when_only_one_receiver_got_the_alert(self):
        record_ok(self.db, 'x', now=T0)
        both, mailed = ['a@x.com', 'b@x.com'], []

        def send(subject, _body, receivers):
            mailed.append((subject, *receivers))
            return receivers == ['a@x.com']
        check_stale(self.db, DEFAULTS, minutes(31), send=send, receivers=both)
        record_ok(self.db, 'x', now=minutes(32))
        check_stale(self.db, DEFAULTS, minutes(33), send=send, receivers=both)
        self.assertIn(('Intel: x recovered', 'a@x.com'), mailed)

    def test_an_outage_whose_mail_never_left_is_told_with_the_recovery(self):
        record_ok(self.db, 'x', now=T0)
        record_error(self.db, 'x', 'bars missing', now=minutes(20))
        self.send.result = False
        self.check(minutes(31))
        record_ok(self.db, 'x', now=minutes(40))
        self.send.result = True
        self.check(minutes(41))
        subject, body, _ = self.send.calls[-1]
        self.assertEqual(subject, 'Intel: x recovered')
        for part in (f'Reported down: {minutes(31):%Y-%m-%d %H:%M} UTC', 'bars missing'):
            self.assertIn(part, body)
        self.check(minutes(50))
        self.assertEqual(len(self.send.calls), 2)

    def test_each_outage_is_told_after_a_mail_server_was_down_through_all_of_them(self):
        self.send.result = False
        for ok_at in range(0, 280, 40):
            record_ok(self.db, 'x', now=minutes(ok_at))
            self.check(minutes(ok_at))
            self.check(minutes(ok_at + 31))
        self.send.calls.clear()
        self.send.result = True
        record_ok(self.db, 'x', now=minutes(280))
        self.check(minutes(280))
        self.assertEqual([c[0] for c in self.send.calls], ['Intel: x recovered'] * 7)
        for (_, body, _), reported in zip(self.send.calls, range(31, 311, 40)):
            self.assertIn(f'Reported down: {minutes(reported):%Y-%m-%d %H:%M} UTC', body)
        self.check(minutes(285))
        self.assertEqual(len(self.send.calls), 7)

    def test_one_failure_a_round_per_receiver_and_every_outage_is_still_recorded(self):
        for name in ('x', 'news', 'enrich'):
            record_ok(self.db, name, now=T0)
        tried = []

        def send(subject, _body, receivers):
            tried.append((subject, *receivers))
            return receivers == ['a@x.com']
        check_stale(self.db, DEFAULTS, minutes(100), send=send, receivers=['b@x.com', 'a@x.com'])
        self.assertEqual([t for t in tried if t[1] == 'b@x.com'], [('Intel: x down', 'b@x.com')])
        self.assertEqual(len([t for t in tried if t[1] == 'a@x.com']), 3)
        self.assertEqual({a.ref_id for a in self.health_alerts()}, {'x:down', 'news:down', 'enrich:down'})

    def test_every_outage_is_recorded_before_any_mail_goes_out(self):
        for name in ('x', 'news'):
            record_ok(self.db, name, now=T0)
        with self.assertRaises(KeyboardInterrupt):
            check_stale(self.db, DEFAULTS, minutes(31), send=Mock(side_effect=KeyboardInterrupt),
                        receivers=RECEIVERS)
        self.assertEqual({a.ref_id for a in self.health_alerts()}, {'x:down', 'news:down'})
        self.check(minutes(36))
        self.assertEqual([c[0] for c in self.send.calls], ['Intel: news down'])     # x may still be in flight

    def test_mail_stops_at_the_time_budget_and_goes_on_in_the_next_round(self):
        for name in ('x', 'news', 'enrich'):
            record_ok(self.db, name, now=T0)
        clock = Clock()
        with patch('intel.health.monotonic', clock):
            self.check(minutes(100), send=clock.slow(self.send, DEFAULTS.runtime.health_mail_budget_s))
        self.assertEqual([c[0] for c in self.send.calls], ['Intel: x down'])
        self.check(minutes(105))
        self.assertEqual([c[0] for c in self.send.calls[1:]], ['Intel: news down', 'Intel: enrich down'])

    def test_a_mail_put_off_by_the_budget_is_not_an_attempt(self):
        for name in ('x', 'news'):
            record_ok(self.db, name, now=T0)
        clock = Clock()
        with patch('intel.health.monotonic', clock):
            told = self.check(minutes(100), send=clock.slow(self.send, DEFAULTS.runtime.health_mail_budget_s))
        self.assertEqual([a.ref_id for a in told], ['x:down'])
        waiting = next(a for a in self.health_alerts() if a.ref_id == 'news:down')
        self.assertEqual((waiting.status, waiting.updates, waiting.last_error), ('pending', [], ''))

    def test_a_mail_put_off_because_its_receiver_just_failed_is_not_an_attempt(self):
        for name in ('x', 'news'):
            record_ok(self.db, name, now=T0)
        self.send.result = False
        self.check(minutes(100))
        rows = {a.ref_id: (a.status, len(a.updates)) for a in self.health_alerts()}
        self.assertEqual(rows, {'x:down': ('failed', 1), 'news:down': ('pending', 0)})

    def test_a_failed_mail_put_off_later_keeps_its_record(self):
        record_ok(self.db, 'x', now=T0)
        self.send.result = False
        self.check(minutes(100))
        [before] = self.health_alerts()
        out_of_time = RoundMail(self.send, budget_s=0)
        self.assertEqual(self.check(minutes(110), send=out_of_time), [])
        self.assertEqual(self.health_alerts(), [before])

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

    def test_the_end_of_an_outage_of_many_weeks_is_told(self):
        record_ok(self.db, 'x', now=T0)
        self.check(minutes(31))
        weeks = minutes(60 * 24 * 45)
        record_ok(self.db, 'x', now=weeks)
        self.check(weeks)
        self.assertEqual(self.send.calls[-1][0], 'Intel: x recovered')

    def test_a_crash_while_the_outage_is_mailed_does_not_lose_the_recovery(self):
        record_ok(self.db, 'x', now=T0)
        with self.assertRaises(KeyboardInterrupt):
            check_stale(self.db, DEFAULTS, minutes(31), send=Mock(side_effect=KeyboardInterrupt),
                        receivers=RECEIVERS)
        record_ok(self.db, 'x', now=minutes(32))
        self.check(minutes(33))
        self.assertEqual(self.send.calls[-1][0], 'Intel: x recovered')


    def test_a_worker_that_stops_after_the_first_evening_run_is_alerted(self):
        record_ok(self.db, 'after_close', now=minutes(7 * 60 + 16))
        self.assertEqual([a.ref_id for a in self.check(minutes(14 * 60 + 50))], ['after_close:down'])

    def test_the_last_evening_run_counts_when_the_window_is_no_multiple_of_the_interval(self):
        settings = DEFAULTS.model_copy(update={
            'after_close': DEFAULTS.after_close.model_copy(update={'last_run_time': '22:05'})})
        record_ok(self.db, 'after_close', now=minutes(12 * 60 + 6))                    # 22:06 ET, T0 is 10:00 ET
        self.assertEqual(self.check(minutes(16 * 60), settings), [])
        self.db.intel_state.delete_many({})
        record_ok(self.db, 'after_close', now=minutes(11 * 60 + 46))
        self.assertEqual([a.ref_id for a in self.check(minutes(16 * 60), settings)], ['after_close:down'])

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

    def test_gdelt_and_theme_metrics_are_watched(self):
        for name in ('gdelt', 'theme_metrics'):
            record_ok(self.db, name, now=T0)
        self.assertEqual([a.ref_id for a in self.check(minutes(241))], ['theme_metrics:down'])
        self.assertEqual([a.ref_id for a in self.check(minutes(36 * 60 + 1))], ['gdelt:down'])

    def test_never_succeeded_stage_alerts_after_threshold_from_first_record(self):
        record_error(self.db, 'youtube', 'blocked', now=T0)
        record_error(self.db, 'youtube', 'blocked', now=minutes(60))
        self.assertEqual(self.state('youtube').since, T0)
        self.assertEqual(self.check(minutes(120)), [])
        alerts = self.check(minutes(121))
        self.assertEqual([a.alert_id for a in alerts], ['health:youtube:never'])

    def test_since_set_once_by_first_record(self):
        record_ok(self.db, 'news', now=T0)
        record_error(self.db, 'news', 'e', now=minutes(5))
        record_ok(self.db, 'news', now=minutes(9))
        self.assertEqual(self.state('news').since, T0)

    def test_threshold_per_stage_from_settings(self):
        record_ok(self.db, 'youtube', now=T0)
        self.check(minutes(119))
        self.assertEqual(self.send.calls, [])
        self.check(minutes(121))
        self.assertEqual(len(self.send.calls), 1)
        settings = DEFAULTS.model_copy(update={'health': DEFAULTS.health.model_copy(update={
            'stale_minutes': DEFAULTS.health.stale_minutes.model_copy(update={'x': 5})})})
        record_ok(self.db, 'x', now=minutes(121))
        self.check(minutes(127), settings=settings)
        self.assertEqual(len(self.send.calls), 2)
        self.assertEqual(self.send.calls[1][0], 'Intel: x down')

    def test_stage_without_threshold_is_ignored(self):
        record_error(self.db, 'themes', 'quota', now=T0)      # no stale_minutes entry
        self.check(minutes(500))
        self.assertEqual(self.send.calls, [])

    # ------------------------------------------------------------ delivery

    def test_no_receivers_logs_only(self):
        record_ok(self.db, 'x', now=T0)
        with self.assertLogs('Intel.health', level='WARNING'):
            alerts = self.check(minutes(31), receivers=[])
        self.assertEqual(self.send.calls, [])
        self.assertEqual((alerts[0].status, alerts[0].channels), ('sent', ['log']))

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

    def test_fresh_pending_claim_not_resent_stale_one_is(self):
        """A crash between claim and send leaves a pending alert. While it may still be in flight
        it is not resent; older than 2 health-check intervals it counts as failed (at least once)."""
        record_ok(self.db, 'x', now=T0)
        insert_new(self.db, [Alert(alert_id=f'health:x:{T0.isoformat()}', kind='health',
                                   ref_id='x:down', created_at=minutes(31),
                                   updates=[AlertUpdate(at=minutes(31), text='attempt via email')])])
        self.check(minutes(34))
        self.check(minutes(51))                    # 20 min after the claim: still in flight
        self.assertEqual(self.send.calls, [])
        self.check(minutes(52))                    # 21 min: stale -> resend
        self.check(minutes(55))
        self.assertEqual(len(self.send.calls), 1)
        self.assertEqual(self.health_alerts()[0].status, 'sent')

    def test_retry_claim_ages_from_the_retry(self):
        """A failed send re-claimed later is in flight from that retry, not from its creation."""
        record_ok(self.db, 'x', now=T0)
        self.send.result = False
        self.check(minutes(31))                    # attempt 1 fails
        self.send.result = RuntimeError('worker killed mid-send')
        with self.assertRaises(RuntimeError):
            self.check(minutes(41))                # attempt 2 crashes: left pending
        self.assertEqual([u.at for u in self.health_alerts()[0].updates], [minutes(31), minutes(41)])
        self.send.result = True
        self.check(minutes(61))                    # 20 min after the retry: not resent
        self.assertEqual(len(self.send.calls), 2)
        self.check(minutes(62))
        self.assertEqual(len(self.send.calls), 3)
        self.assertEqual(self.health_alerts()[0].status, 'sent')

    def test_second_outage_gets_its_own_alert(self):
        self.stop_x_for(33)
        record_ok(self.db, 'x', now=minutes(40))
        self.check(minutes(40))
        self.check(minutes(80))
        self.assertEqual([a.alert_id for a in self.health_alerts()],
                         [f'health:x:{T0.isoformat()}', f'health:x:{T0.isoformat()}:recovered',
                          f'health:x:{minutes(40).isoformat()}'])
        self.assertEqual(len(self.send.calls), 3)

    def test_new_outage_alerts_even_if_the_recovery_mail_failed(self):
        self.stop_x_for(33)
        record_ok(self.db, 'x', now=minutes(40))
        self.send.result = False
        self.check(minutes(40))                    # recovery mail fails
        self.send.result = True
        record_error(self.db, 'x', RuntimeError('all lists failing'), now=minutes(75))
        alerts = self.check(minutes(75))
        self.assertEqual([a.alert_id for a in alerts], [f'health:x:{T0.isoformat()}:recovered',
                                                        f'health:x:{minutes(40).isoformat()}'])
        self.assertIn('all lists failing', self.send.calls[-1][1])

    def test_mail_receivers_from_env(self):
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ' a@example.com, ,b@example.com '}):
            self.assertEqual(mail_receivers(), ['a@example.com', 'b@example.com'])
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': 'a@example.com,b@example.com,a@example.com'}):
            self.assertEqual(mail_receivers(), ['a@example.com', 'b@example.com'])
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(mail_receivers(), [])


def et(day, hhmm):
    """Naive UTC of ``hhmm`` New York time on 2026-12-``day`` (Fri 11, Sat 12, Mon 14)."""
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
    """Brief and close report run once a weekday: down when the last weekday slot passed its
    grace (last retry + expiry + time limit) without a successful round; weekends never alarm."""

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

    def test_close_report_recovery_the_next_day(self):
        record_ok(self.db, 'close_report', now=et(11, '22:15'))
        self.assertEqual(self.check(et(15, '00:44')), [])
        self.check(et(15, '00:46'))
        self.assertEqual(self.subjects(), ['Intel: close_report down'])
        record_ok(self.db, 'close_report', now=et(15, '17:15'))
        self.check(et(15, '17:20'))
        self.assertEqual(self.subjects(), ['Intel: close_report down',
                                           'Intel: close_report recovered'])

    def test_brief_that_never_ran_is_not_alerted(self):
        self.check(et(15, '23:00'))
        self.assertEqual(self.send.calls, [])

