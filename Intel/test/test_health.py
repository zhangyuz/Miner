import os
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import Alert, LlmUsage, StageState
from intel.health import (MAIL_BUDGET_S, NOTES_MAILED_PER_STAGE_AND_DAY, check_budget, check_stale, expect_stages,
                          note_skipped, record_error, record_ok, send_outbox)
from intel.market_time import trade_date, utc_at
from intel.store import find, get, upsert

from _intel_testdb import IntelDbTestCase

T0 = datetime(2026, 12, 14, 15, 0)


def minutes(n):
    return T0 + timedelta(minutes=n)


class HealthTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.mails = []

    def send(self, subject, body, receivers):
        self.mails.append((subject, body, receivers[0]))
        return True

    def check(self, now, send=None, receivers=('me@example.com',)):
        check_stale(self.db, DEFAULTS, now)
        return send_outbox(self.db, now, send or self.send, receivers)

    def subjects(self):
        return [subject for subject, _, _ in self.mails]

    def test_an_outage_and_its_end_are_mailed_once(self):
        record_ok(self.db, 'x', now=T0)
        for minute in range(3, 61, 3):
            record_error(self.db, 'x', 'timeline empty', now=minutes(minute))
            self.check(minutes(minute))
        self.assertEqual(self.subjects(), ['Intel: x down'])
        self.assertIn('timeline empty', self.mails[0][1])
        record_ok(self.db, 'x', now=minutes(63))
        for minute in (63, 66):
            self.check(minutes(minute))
        self.assertEqual(self.subjects(), ['Intel: x down', 'Intel: x recovered'])

    def test_a_stage_that_never_ran_is_an_outage(self):
        expect_stages(self.db, DEFAULTS, T0)
        expect_stages(self.db, DEFAULTS, minutes(60))
        self.check(minutes(30))
        self.assertEqual(self.mails, [])
        self.check(minutes(31))
        self.assertEqual(self.subjects(), ['Intel: x down', 'Intel: news down'])
        self.assertIsNone(get(self.db, StageState, name='discord_bot'))

    def test_youtube_is_given_six_hours(self):
        record_ok(self.db, 'youtube', now=T0)
        self.check(minutes(360))
        self.assertEqual(self.mails, [])
        self.check(minutes(361))
        self.assertEqual(self.subjects(), ['Intel: youtube down'])

    def test_the_bot_is_watched_only_while_discord_is_switched_on(self):
        record_ok(self.db, 'discord_bot', now=T0)
        for token, expected in (('', []), (' ', []), ('not-a-token', ['Intel: discord_bot down'])):
            with patch.dict(os.environ, {'INTEL_DISCORD_BOT_TOKEN': token}):
                self.check(minutes(31))
            self.assertEqual(self.subjects(), expected)

    def test_a_daily_stage_is_judged_by_its_last_weekday_slot(self):
        friday, saturday, sunday, monday = (date(2026, 12, day) for day in (11, 12, 13, 14))
        record_ok(self.db, 'premarket_brief', now=utc_at(friday, '08:30'))
        for now in (utc_at(saturday, '12:00'), utc_at(sunday, '23:00'), utc_at(monday, '10:59')):
            self.check(now)
        self.assertEqual(self.mails, [])
        self.check(utc_at(monday, '11:01'))
        self.assertEqual(self.subjects(), ['Intel: premarket_brief down'])
        self.assertIn('since its 08:30 New York slot', self.mails[0][1])

    def test_a_summary_missing_on_a_saturday_is_reported_in_that_night(self):
        friday, sunday = date(2026, 12, 11), date(2026, 12, 13)
        record_ok(self.db, 'close_report', now=utc_at(friday, '22:30'))
        self.check(utc_at(sunday, '00:44'))
        self.assertEqual(self.mails, [])
        self.check(utc_at(sunday, '00:46'))
        self.assertEqual(self.subjects(), ['Intel: close_report down'])

    def test_a_refused_receiver_is_retried_without_mailing_the_others_again(self):
        record_ok(self.db, 'x', now=T0)
        both = ('a@x.com', 'b@x.com')
        self.assertEqual(self.check(minutes(31), lambda s, b, to: to == ['a@x.com'], both), 0)
        self.assertEqual(self.check(minutes(41), receivers=both), 1)
        self.assertEqual(self.check(minutes(51), receivers=both), 0)
        self.assertEqual([to for _, _, to in self.mails], ['b@x.com'])
        self.assertNotIn('a@x.com', str(find(self.db, Alert, {})))

    def test_a_dead_mail_server_is_tried_once_per_receiver_and_round(self):
        for name in ('x', 'news'):
            record_ok(self.db, name, now=T0)
        tried = []
        self.check(minutes(31), lambda *mail: tried.append(mail))
        self.assertEqual(len(tried), 1)
        self.check(minutes(41))
        self.assertEqual(self.subjects(), ['Intel: x down', 'Intel: news down'])

    def test_mail_stops_at_the_time_budget_and_goes_on_in_the_next_round(self):
        for name in ('x', 'news'):
            record_ok(self.db, name, now=T0)
        with patch('intel.health.monotonic', side_effect=[0.0, 0.0, MAIL_BUDGET_S]):
            self.assertEqual(self.check(minutes(31)), 1)
        self.assertEqual(self.check(minutes(41)), 1)
        self.assertEqual(self.subjects(), ['Intel: x down', 'Intel: news down'])

    def test_errors_carry_no_url_secrets(self):
        record_ok(self.db, 'news', now=T0)
        record_error(self.db, 'news', 'for url: https://feeds.example.com/rss?key=SECRET1#f; '
                                      'https://user:SECRET2@feeds.example.com/a', now=minutes(1))
        self.check(minutes(31))
        self.assertIn('https://feeds.example.com/rss', self.mails[0][1])
        self.assertNotIn('SECRET', self.mails[0][1])

    def note(self, notes, now=T0):
        note_skipped(self.db, 'x', notes, now)
        send_outbox(self.db, now, self.send, ['me@example.com'])

    def test_the_monthly_budget_warns_once_at_each_mark(self):
        for spent, now, mails in ((79.9, T0, 0), (0.1, T0, 1), (15, T0, 1), (5, T0, 2), (1, T0, 2),
                                  (85, T0 + timedelta(days=31), 3)):
            upsert(self.db, LlmUsage(date=trade_date(now), model='m', purpose=f'p{spent}', usd=spent))
            for _ in range(2):
                check_budget(self.db, DEFAULTS, now)
                self.check(now)
            self.assertEqual(len(self.mails), mails, (spent, self.subjects()))
        self.assertEqual(self.subjects()[:2], ['Intel: 80% of the monthly Claude budget is spent',
                                               'Intel: 100% of the monthly Claude budget is spent'])
        self.assertIn('100.00 of 100 USD', self.mails[1][1])
        self.assertIn('hourly mails and summaries stop', self.mails[1][1])

    def test_a_note_is_mailed_once_a_day_whatever_its_numbers_and_ids(self):
        self.note(['3 of 12 lists failed: xlist:42'])
        self.note(['4 of 13 lists failed: xlist:77'], minutes(60))
        self.assertEqual(self.subjects(), ['Intel: x skipped'])
        self.note(['the feed fed1 has nothing'], minutes(61))
        self.note(['the feed fed2 has nothing'], minutes(62))
        self.assertEqual(len(self.mails), 3)
        self.note(['3 of 12 lists failed: xlist:42'], T0 + timedelta(days=1))
        self.assertEqual(len(self.mails), 4)

    def test_notes_are_capped_per_day(self):
        self.note([f'note {letter}' for letter in 'abcdefgh'])
        self.note(['one more'], minutes(5))
        self.assertEqual(len(self.mails), NOTES_MAILED_PER_STAGE_AND_DAY)


if __name__ == '__main__':
    unittest.main()
