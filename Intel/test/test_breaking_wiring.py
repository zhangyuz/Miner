"""Breaking detection runs after story clustering with the configured client and the email channel,
and WP7.1 renders the payload WP3.2 actually produces."""
import unittest
from datetime import datetime
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.deliver.email import EMAIL_CHANNEL, LOG_CHANNEL, EmailSender
from intel.llm.fake import FakeLLM
from intel.process.breaking import BreakingPayload, PayloadItem
from intel.tasks import process

DB = object()
T = datetime(2026, 12, 14, 18, 31)


def payload(confirmed: bool) -> BreakingPayload:
    item = PayloadItem(item_id='rss:1', kind='news', source_key='rss:wire', source_name='Wire',
                       author='wire.example', published_at=T, title='Fed cuts 50bp <b>now</b>',
                       text='The Fed cut rates in an unscheduled meeting.', url='https://example.com/a')
    return BreakingPayload(alert_id='breaking:st_aaaaaaaaaaaa', story_id='st_aaaaaaaaaaaa', kind='alert',
                           confirmed=confirmed, trigger='authors', title_zh='美联储紧急降息50基点',
                           reason_zh='非例行会议', first_seen=T, detected_at=T, author_count=4,
                           peak_authors=4, source_kinds=('rss', 'x_list'), tickers=('SPY',),
                           items=(item,))


class Capture:
    def __init__(self):
        self.calls = []

    def __call__(self, subject, text, html, receivers):
        self.calls.append((subject, text, html, receivers))
        return True


class BreakingStageTest(unittest.TestCase):

    def test_breaking_runs_after_stories(self):
        self.assertEqual([n for n, _ in process.ENRICH_STAGES], ['tickers', 'embed', 'stories', 'breaking'])

    def test_stage_uses_the_client_and_an_email_sender(self):
        client, result = FakeLLM(), object()
        with patch('intel.llm.make_client', return_value=client), \
                patch('intel.deliver.email.mail_receivers', return_value=['me@example.com']), \
                patch('intel.process.breaking.run_breaking_round', return_value=result) as ran:
            self.assertIs(process.breaking_stage(DB, DEFAULTS), result)
        args, kwargs = ran.call_args
        self.assertEqual(args[:3], (DB, DEFAULTS, client))
        senders = kwargs['senders']
        self.assertEqual([type(s) for s in senders], [EmailSender])
        self.assertEqual(senders[0].channel, EMAIL_CHANNEL)

    def test_no_receivers_means_the_log_channel(self):
        with patch('intel.llm.make_client', return_value=FakeLLM()), \
                patch('intel.deliver.email.mail_receivers', return_value=[]), \
                patch('intel.process.breaking.run_breaking_round') as ran:
            process.breaking_stage(DB, DEFAULTS)
        self.assertEqual(ran.call_args.kwargs['senders'][0].channel, LOG_CHANNEL)


class RealPayloadRenderTest(unittest.TestCase):

    def send(self, confirmed):
        mail = Capture()
        sender = EmailSender(None, DEFAULTS, sender=mail, receivers=['me@example.com'])
        with patch('intel.deliver.email.get', return_value=None):      # no earlier alert record
            self.assertTrue(sender.send(payload(confirmed)))
        (subject, text, html, receivers), = mail.calls
        return subject, text, html, receivers

    def test_confirmed_alert(self):
        subject, _, html, receivers = self.send(True)
        self.assertIn('美联储紧急降息50基点', subject)
        self.assertNotIn('未确认', subject)
        self.assertNotIn('<b>now</b>', html)
        self.assertEqual(receivers, ['me@example.com'])

    def test_unconfirmed_alert_is_labelled(self):
        subject, text, html, _ = self.send(False)
        self.assertIn('未确认', subject)
        self.assertIn('未确认', html)


if __name__ == '__main__':
    unittest.main()
