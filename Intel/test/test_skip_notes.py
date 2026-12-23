"""WP-I: skipped notes (X disabled, page overflow) are announced once a day and never fail health."""
from datetime import datetime, timedelta
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import Alert, RoundResult, StageState
from intel.health import RoundMail, check_stale, note_skipped, resend_skip_notes
from intel.ingest.x import DISABLED
from intel.store import find, get, insert_new
from intel.tasks._stage import run_stage

from _intel_testdb import IntelDbTestCase

T0 = datetime(2026, 12, 14, 15, 0)
RECEIVERS = ['me@example.com']
BACKOFF = timedelta(minutes=DEFAULTS.runtime.health_check_minutes * DEFAULTS.runtime.pending_resend_after_checks)


class Send:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def __call__(self, subject, body, receivers):
        self.calls.append((subject, body, receivers))
        return self.ok


class NoteSkippedTest(IntelDbTestCase):
    def note(self, name, notes, now=T0, send=None):
        return note_skipped(self.db, DEFAULTS, name, notes, now, send=send or self.send,
                            receivers=RECEIVERS)

    def setUp(self):
        super().setUp()
        self.send = Send()

    def test_each_note_announced_once(self):
        self.note('x', [DISABLED])
        self.note('x', [DISABLED], now=T0 + timedelta(minutes=3))
        self.assertEqual(len(self.send.calls), 1)
        subject, body, receivers = self.send.calls[0]
        self.assertEqual(subject, 'Intel: x skipped')
        self.assertIn(DISABLED, body)
        self.assertEqual(receivers, RECEIVERS)
        [alert] = find(self.db, Alert, {'ref_id': 'x:skipped'})
        self.assertEqual(alert.status, 'sent')

    def test_recurring_note_announced_again_each_utc_day(self):
        """LLM over budget / unavailable recurs: mailed at most once a day, not once ever."""
        note = 'breaking: LLM over its daily budget; multi-author bursts alert unconfirmed'
        for hours in (0, 3, 8):                                 # 15:00, 18:00, 23:00 UTC
            self.note('enrich', [note], now=T0 + timedelta(hours=hours))
        self.assertEqual(len(self.send.calls), 1)
        self.note('enrich', [note], now=T0 + timedelta(hours=9))    # 00:00 UTC next day
        self.note('enrich', [note], now=T0 + timedelta(hours=10))
        self.assertEqual(len(self.send.calls), 2)
        self.assertIn('at most once a day', self.send.calls[0][1])

    def test_distinct_notes_and_stages_announced_separately(self):
        self.note('x', ['xlist:1: page limit 400 reached', DISABLED,
                        'xlist:2: page limit 400 reached'])     # same note for another list
        self.note('youtube', ['xlist:1: page limit 400 reached'])
        self.assertEqual(len(self.send.calls), 3)
        self.assertIn('xlist:1:', self.send.calls[0][1])       # the first variant is the one sent

    def resend(self, now, send=None, settings=DEFAULTS):
        return resend_skip_notes(self.db, settings, now, send=send or self.send, receivers=RECEIVERS)

    def test_a_note_reported_once_while_the_mail_server_was_down_is_mailed_later(self):
        """The health round sends it again; the stage never repeats it and a failing server is not hit every round."""
        self.note('x', [DISABLED], send=Send(ok=False))
        self.note('x', [DISABLED], now=T0 + BACKOFF + timedelta(minutes=1))
        self.assertEqual(self.resend(T0 + BACKOFF), [])
        self.assertEqual(self.send.calls, [])
        [alert] = self.resend(T0 + BACKOFF + timedelta(minutes=1))
        self.assertEqual((alert.ref_id, alert.status), ('x:skipped', 'sent'))
        [(subject, body, _)] = self.send.calls
        self.assertEqual(subject, 'Intel: x skipped')
        self.assertIn(DISABLED, body)
        self.assertEqual(self.resend(T0 + timedelta(hours=5)), [])
        self.assertEqual(len(self.send.calls), 1)

    def test_a_down_mail_server_is_tried_once_and_every_note_arrives_later(self):
        cap = DEFAULTS.health.max_skip_notes_per_round
        notes = [f'note {chr(97 + i)} varies' for i in range(cap + 2)]
        down = Send(ok=False)
        self.note('x', notes, send=down)
        self.assertEqual(len(down.calls), 1)
        self.resend(T0 + timedelta(hours=1))
        self.assertCountEqual([c[0] for c in self.send.calls],
                              ['Intel: x skipped'] * cap + ['Intel: x skipped (more notes)'])
        told = ' '.join(c[1] for c in self.send.calls)
        for note in notes:
            self.assertIn(note, told)

    def test_a_note_is_given_up_after_a_week(self):
        self.note('x', [DISABLED], send=Send(ok=False))
        self.assertEqual(self.resend(T0 + timedelta(days=7, minutes=1)), [])
        self.assertEqual(len(self.resend(T0 + timedelta(days=7))), 1)

    def test_notes_are_sent_again_oldest_first_within_the_rounds_budget(self):
        self.note('x', ['second'], now=T0 + timedelta(minutes=5), send=Send(ok=False))
        self.note('news', ['first'], send=Send(ok=False))
        self.assertEqual(self.resend(T0 + timedelta(hours=1), send=RoundMail(self.send, budget_s=0)), [])
        self.resend(T0 + timedelta(hours=1))
        self.assertEqual([c[0] for c in self.send.calls], ['Intel: news skipped', 'Intel: x skipped'])

    def test_nothing_is_sent_again_when_notes_are_switched_off(self):
        self.note('x', [DISABLED], send=Send(ok=False))
        off = DEFAULTS.model_copy(update={'health': DEFAULTS.health.model_copy(update={'notify_skipped': False})})
        self.assertEqual(self.resend(T0 + timedelta(hours=1), settings=off), [])

    def test_only_skip_notes_are_sent_again(self):
        insert_new(self.db, [Alert(alert_id='health:x:never', kind='health', ref_id='x:down', created_at=T0)])
        self.assertEqual(self.resend(T0 + timedelta(hours=1)), [])

    def test_item_ids_and_numbers_do_not_make_new_notes(self):
        """Per-item notes ('x:123 embedded but no vector') must not mail per item per round."""
        self.note('embed', ['x:1001 has no text; no vector', 'rss:9f3a77 has no text; no vector'])
        self.note('embed', ['x:1002 has no text; no vector'], now=T0 + timedelta(minutes=5))
        self.assertEqual(len(self.send.calls), 1)
        self.assertIn('x:1001 has no text', self.send.calls[0][1])

    def test_new_announcements_capped_then_one_summary_a_day(self):
        cap = DEFAULTS.health.max_skip_notes_per_round
        notes = [f'note {chr(97 + i)} varies' for i in range(cap + 4)]
        self.note('x', notes)
        subjects = [c[0] for c in self.send.calls]
        self.assertEqual(subjects, ['Intel: x skipped'] * cap + ['Intel: x skipped (more notes)'])
        self.assertIn('4 more', self.send.calls[-1][1])
        # the summarized notes are never mailed one by one; a second burst the same day is
        # announced up to the cap but gets no second summary
        more = [f'other {chr(97 + i)} varies' for i in range(cap + 2)]
        self.note('x', notes + more, now=T0 + timedelta(minutes=5))
        self.assertEqual(len(self.send.calls), cap + 1 + cap)
        # next day: a new summary is allowed
        later = [f'later {chr(97 + i)} varies' for i in range(cap + 1)]
        self.note('x', later, now=T0 + timedelta(days=1))
        self.assertEqual(self.send.calls[-1][0], 'Intel: x skipped (more notes)')

    def test_disabled_by_config(self):
        settings = DEFAULTS.model_copy(update={
            'health': DEFAULTS.health.model_copy(update={'notify_skipped': False})})
        note_skipped(self.db, settings, 'x', [DISABLED], T0, send=self.send, receivers=RECEIVERS)
        self.assertEqual((self.send.calls, find(self.db, Alert, {})), ([], []))


class DisabledXHealthTest(IntelDbTestCase):
    def disabled_round(self, db, settings):
        result = RoundResult()
        result.skip(DISABLED)
        return result

    def test_disabled_x_is_healthy_and_announced_once(self):
        send = Send()
        with patch('intel.health.send_plain_email', send), \
                patch('intel.health.mail_receivers', return_value=RECEIVERS):
            for _ in range(3):
                result = run_stage('x', self.disabled_round, db=self.db, settings=DEFAULTS)
                self.assertTrue(result.ok)
        self.assertEqual(len(send.calls), 1)
        self.assertIsNotNone(get(self.db, StageState, name='x').last_ok_at)
        # a health check an hour later finds nothing stale
        check_send = Send()
        alerts = check_stale(self.db, DEFAULTS, get(self.db, StageState, name='x').last_ok_at
                             + timedelta(minutes=DEFAULTS.health.stale_minutes.x - 1),
                             send=check_send, receivers=RECEIVERS)
        self.assertEqual((alerts, check_send.calls), ([], []))

    def test_announcement_failure_never_fails_the_stage(self):
        with patch('intel.tasks._stage.note_skipped', side_effect=RuntimeError('smtp')):
            result = run_stage('x', self.disabled_round, db=self.db, settings=DEFAULTS)
        self.assertTrue(result.ok)
        self.assertIsNotNone(get(self.db, StageState, name='x').last_ok_at)
