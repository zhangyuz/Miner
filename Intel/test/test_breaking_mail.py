from __future__ import annotations

import unittest
from dataclasses import replace
from unittest import mock

from intel.contracts import Alert, AlertKind
from intel.deliver.breaking_mail import EmailSender, render_breaking
from intel.deliver.render import TITLE_CHARS
from intel.mail import receiver_mark
from intel.store import get, insert_new, upsert

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase
from _mail_kit import ME, OPEN, OTHER, Mailbox, T, item, payload, receivers


class RenderBreakingTest(unittest.TestCase):
    def test_a_breaking_mail_says_what_happened_why_it_matters_and_who_reports_it(self):
        news = item('rss:1', author='', title='Fed cuts', text='The Federal Reserve', tickers=['JPM'],
                    url='https://wire.example.com/1')
        mail = render_breaking(payload(items=[news, item('x:9', author='Alice', text='Cut now')]))
        self.assertEqual(mail.subject, '【突发】紧急降息')
        self.assertEqual(mail.text.splitlines(), [
            '紧急降息', '突发 · 已确认 · 12-09 08:35 ET', '',
            '- 发生什么：降息50基点', '- 为何重要：影响全市场', '- 相关股票：$JPM', '',
            '【来源】', '- Flash Wire · 12-09 10:00 ET：Fed cuts https://wire.example.com/1',
            '- Alice · 12-09 10:00 ET：Cut now', '',
            '首次 12-09 08:30 ET · 4 位作者 · 由多位作者触发', '',
            'Miner 情报 · st_0000000000b1 · 只发给本人，请勿转发'])
        unsure = render_breaking(payload(title_zh='传闻'))
        self.assertEqual((unsure.subject, unsure.text.splitlines()[1]),
                         ('【突发·未确认】传闻', '突发 · 未确认 · 12-09 08:35 ET'))
        self.assertNotIn('发生什么', unsure.text)

    def test_a_breaking_mail_says_when_only_one_author_reports_it(self):
        for authors, badge in ((['Alice', 'Alice'], '单一来源'), (['Alice', 'Bob'], '已确认')):
            posts = [item(f'x:{n}', author=who, text=f'post {n}') for n, who in enumerate(authors)]
            sent = replace(payload(items=posts, title_zh='传闻', breaking_confirmed_at=OPEN), trigger='flash')
            lines = render_breaking(sent).text.splitlines()
            self.assertEqual((lines[1], lines[-3]), (f'突发 · {badge} · 12-09 08:35 ET',
                                                     '首次 12-09 08:30 ET · 4 位作者 · 由单条快讯触发'))

    def test_a_breaking_mail_does_not_repeat_what_another_source_says(self):
        posts = [item(f'x:{n}', author=who, text=text) for n, (who, text) in enumerate([
            ('wire', 'BREAKING: Trump will not sign the chip export bill https://t.co/a1'),
            ('echo', 'Trump: I will not sign chip export bill https://t.co/b2'),
            ('other', 'Nvidia rises 3% after hours https://t.co/c3' + '。长文' * 99)])]
        mail = render_breaking(payload(items=posts)).text
        self.assertEqual([who in mail for who in ('wire', 'echo', 'other')], [True, False, True])
        self.assertLess(max(map(len, mail.splitlines())), 160)

    def test_a_title_from_the_web_cannot_add_headers(self):
        subject = render_breaking(payload(title_zh='第一行\r\nBcc: x@example.com' + '长' * 200)).subject
        self.assertNotRegex(subject, r'[\r\n]')
        self.assertLessEqual(len(subject), TITLE_CHARS)


class EmailSenderTest(IntelDbTestCase):
    def send(self, mailbox, given, *to) -> bool:
        with receivers(*to):
            return EmailSender(self.db, FakeLLM(), mailbox).send(given)

    def test_a_refused_receiver_is_tried_again_alone(self):
        alert = payload()
        insert_new(self.db,
                   [Alert(alert_id=alert.alert_id, kind=AlertKind.BREAKING, ref_id=alert.story.story_id, created_at=T)])
        mailbox = Mailbox(OTHER)
        for mailed in ([ME, OTHER], [OTHER]):
            mailbox.sent.clear()
            self.assertEqual((self.send(mailbox, alert, ME, OTHER), mailbox.to()), (False, mailed))
        mailbox.refused = ()
        self.assertTrue(self.send(mailbox, alert, ME, OTHER))
        self.assertEqual(get(self.db, Alert, alert_id=alert.alert_id).mailed_to,
                         [receiver_mark(ME), receiver_mark(OTHER)])

    def test_an_alert_that_was_mailed_is_not_mailed_to_a_new_receiver(self):
        alert, mailbox = payload(), Mailbox()
        upsert(self.db,
               Alert(alert_id=alert.alert_id, kind=AlertKind.BREAKING, ref_id=alert.story.story_id, created_at=T,
                     channels=['email']))
        self.assertTrue(self.send(mailbox, alert, ME))
        self.assertEqual(mailbox.sent, [])

    def test_without_receivers_the_alert_goes_to_the_log(self):
        with receivers():
            sender = EmailSender(self.db, FakeLLM(), mock.Mock(side_effect=AssertionError))
        self.assertEqual((sender.channel, sender.send(payload())), ('log', True))


if __name__ == '__main__':
    unittest.main()
