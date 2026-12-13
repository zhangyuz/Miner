"""WP-I: skipped notes (X disabled, page overflow) are announced once and never fail health."""
from datetime import datetime, timedelta
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import Alert, RoundResult, StageState
from intel.health import check_stale, note_skipped
from intel.ingest.x import DISABLED
from intel.store import find, get
from intel.tasks._stage import run_stage

from _intel_testdb import IntelDbTestCase

T0 = datetime(2026, 12, 14, 15, 0)
RECEIVERS = ['me@example.com']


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

    def test_distinct_notes_and_stages_announced_separately(self):
        self.note('x', ['xlist:1: page limit 400 reached', 'xlist:2: page limit 400 reached'])
        self.note('youtube', ['xlist:1: page limit 400 reached'])
        self.assertEqual(len(self.send.calls), 3)

    def test_failed_send_retried_next_round(self):
        self.note('x', [DISABLED], send=Send(ok=False))
        self.note('x', [DISABLED], now=T0 + timedelta(minutes=3))
        self.assertEqual(len(self.send.calls), 1)
        self.assertEqual(find(self.db, Alert, {'ref_id': 'x:skipped'})[0].status, 'sent')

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
