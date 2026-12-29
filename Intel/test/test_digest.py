from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

from intel.config import DEFAULTS
from intel.contracts import Alert, AlertKind, Brief, Story, alert_id
from intel.deliver.digest import NO_TEXT_NOTE, NOTHING, run_digest_round
from intel.deliver.mailing import SEND_FAILED
from intel.deliver.summary import MAX_NEWS, NO_SUMMARY_NOTE
from intel.store import get, insert_new

from _fake_llm import FakeLLM
from test_summary import SUMMARY, NewsTestCase

NOW = datetime(2026, 12, 9, 19)
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
SINCE = NOW - HOUR
LIST = '新闻清单：'
NEWS = {'topics': [{'topic_zh': '原油', 'text_zh': '13:55 布油涨4%。'},
                   {'topic_zh': '英伟达', 'text_zh': '13:40 下跌3%。'}]}
ME, OTHER = 'me@example.com', 'second@example.com'


def llm(news=NEWS, summary=SUMMARY, **options) -> FakeLLM:
    return FakeLLM({'generate': {'digest': [{'output': news}], 'day_summary': [{'output': summary}]}}, **options)


@mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ME})
class DigestTest(NewsTestCase):
    def setUp(self):
        super().setUp()
        self.mailbox = mock.Mock(return_value=True)

    def news(self, said, *authors, at=NOW - 5 * MINUTE, **fields):
        return super().news(said, *authors, at=at, **fields)

    def mailed(self, at=SINCE, kind=AlertKind.BREAKING, ref='st_1', **fields) -> None:
        fields = {'status': 'sent', 'channels': ['email'], 'mailed_to': ['me'], **fields}
        sent_at = at if fields['status'] == 'sent' else None
        insert_new(self.db, [Alert(**{'alert_id': alert_id(kind, ref), 'kind': kind, 'ref_id': ref, 'created_at': at,
                                      'sent_at': sent_at, **fields})])

    def run_round(self, client=None, now=NOW):
        return run_digest_round(self.db, DEFAULTS, client or llm(), self.mailbox, now)

    def text(self) -> str:
        return self.mailbox.call_args.args[1]

    def sent_at(self, now: datetime, last_mail: datetime) -> bool:
        for name in ('intel_alert', 'intel_item', 'intel_story'):
            self.db[name].delete_many({})
        self.mailed(last_mail)
        self.news('降息', at=now - MINUTE)
        return self.run_round(now=now).saved == 1

    def test_a_digest_follows_an_hour_without_a_news_mail(self):
        self.assertEqual([self.sent_at(NOW, NOW - quiet) for quiet in (HOUR, HOUR - MINUTE / 60)], [True, False])

    def test_no_digest_at_night_or_near_a_report(self):
        for day, hhmm, expected in (
                (9, '05:59', False), (9, '06:00', True), (9, '22:59', True), (9, '23:00', False), (9, '00:30', False),
                (9, '07:59', True), (9, '08:00', False), (9, '09:00', False), (9, '09:01', True),
                (9, '20:14', True), (9, '20:15', False), (9, '21:15', False), (9, '21:16', True),
                (12, '08:30', True), (12, '20:45', True), (12, '23:00', False)):
            with self.subTest(day=day, at=hhmm):
                now = datetime.fromisoformat(f'2026-12-{day:02} {hhmm}') + 5 * HOUR
                self.assertEqual(self.sent_at(now, now - 9 * HOUR), expected)

    def test_a_report_that_is_out_holds_no_digest_back(self):
        for hhmm, ref, fields, expected in (
                ('20:45', 'close:2026-12-09', {}, 1), ('20:45', 'close:2026-12-08', {}, 0),
                ('20:45', 'close:2026-12-09', {'status': 'failed', 'mailed_to': []}, 0),
                ('09:00', 'premarket:2026-12-09', {}, 1), ('09:00', 'close:2026-12-09', {}, 0)):
            with self.subTest(at=hhmm, ref=ref, **fields):
                now = datetime.fromisoformat(f'2026-12-09 {hhmm}') + 5 * HOUR
                self.db.intel_alert.delete_many({})
                self.mailed(now - 2 * HOUR, kind=AlertKind.BRIEF, ref=ref, **fields)
                self.news('降息', at=now - MINUTE)
                self.assertEqual(self.run_round(now=now).saved, expected)

    def test_which_mails_restart_the_hour(self):
        for restarts, fields in (
                (True, {'kind': AlertKind.BREAKING}), (True, {'kind': AlertKind.BRIEF}),
                (True, {'kind': AlertKind.BRIEF, 'ref': 'premarket:2026-12-09'}),
                (True, {'kind': AlertKind.DIGEST, 'channels': ['log'], 'mailed_to': []}),
                (True, {'kind': AlertKind.BREAKING, 'status': 'failed', 'channels': []}),
                (True, {'at': SINCE - 5 * MINUTE, 'sent_at': NOW - 50 * MINUTE}),
                (False, {'kind': AlertKind.HEALTH}),
                (False, {'kind': AlertKind.BRIEF, 'channels': ['discord'], 'mailed_to': []}),
                (False, {'kind': AlertKind.BREAKING, 'status': 'failed', 'mailed_to': []})):
            with self.subTest(**fields):
                self.db.intel_alert.delete_many({})
                self.mailed()
                self.mailed(**{'at': NOW - 5 * MINUTE, 'ref': 'later', **fields})
                self.news('降息')
                self.assertEqual(self.run_round().saved, 0 if restarts else 1)

    def test_the_mail(self):
        self.mailed()
        self.news('布油涨4%', at=NOW - 5 * MINUTE)
        self.assertEqual(self.run_round().saved, 1)
        self.assertEqual(self.text().splitlines()[:10], [
            '新闻速递 · 12月9日 周三 14:00', '今天 13:00 至今天 14:00（美东时间）', '',
            '【这段时间的新闻】', '- 原油：13:55 布油涨4%。', '- 英伟达：13:40 下跌3%。', '',
            '【今日总结】12月9日 00:00–14:00（美东时间）', '- 宏观：美联储紧急降息50基点。', '- 芯片：英伟达下跌。'])
        alert = get(self.db, Alert, alert_id='digest:2026-12-09T19:00:00')
        self.assertEqual((alert.status, alert.sent_at, alert.body),
                         ('sent', NOW, '原油：13:55 布油涨4%。\n英伟达：13:40 下跌3%。'))

    def read(self, client=None) -> tuple[str, list[str]]:
        client = client or llm()
        self.run_round(client)
        told, news = client.requests[0][1].split(LIST)
        return told, news.strip().splitlines()

    def test_it_tells_what_was_learnt_since_the_last_mail(self):
        self.mailed()
        story = self.news('已经知道', at=SINCE - MINUTE)
        late = {'ann': {'annotated_at': NOW - MINUTE}}
        self.news('有了进展', 'b', at=NOW - 9 * MINUTE, story_id=story)
        self.news('刚读到', at=SINCE - 2 * MINUTE, **late)
        self.news('旧帖', at=SINCE - HOUR - MINUTE, **late)
        self.assertEqual(self.read()[1], ['1 位作者：13:51 有了进展', '1 位作者：12:58 刚读到'])

    def test_news_before_a_brief_without_a_summary_of_the_day_is_told_after_it(self):
        self.mailed(NOW - 3 * HOUR, AlertKind.DIGEST, 'd')
        self.news('驱逐舰被击中', at=NOW - 2 * HOUR, ann={'annotated_at': NOW - 2 * HOUR})
        self.news('降息')
        early, late = '1 位作者：12:00 驱逐舰被击中', '1 位作者：13:55 降息'
        for kind, news, since in (('close', [late], '13:00'), ('premarket', [late, early], '11:00')):
            with self.subTest(kind):
                self.db.intel_alert.delete_many({'kind': {'$ne': 'digest'}})
                self.db.intel_alert.delete_many({'created_at': NOW})
                self.mailed(kind=AlertKind.BRIEF, ref=f'{kind}:2026-12-09')
                self.assertCountEqual(self.read()[1], news)
                self.assertIn(f'今天 {since} 至今天 14:00', self.text())

    def test_after_the_night_a_time_of_yesterday_has_its_date(self):
        now = datetime(2026, 12, 9, 11)
        self.mailed(now - 12 * HOUR)
        for at in (now - 11 * HOUR, now - HOUR):
            self.news('降息', at=at)
        client = llm()
        self.run_round(client, now)
        self.assertEqual(client.requests[0][1].split(LIST)[1].strip().splitlines(),
                         ['1 位作者：05:00 降息', '1 位作者：12-08 19:00 降息'])

    def test_the_model_knows_what_was_mailed_within_a_day(self):
        self.mailed()
        for n, at in enumerate((NOW - 24 * HOUR + MINUTE, NOW - 24 * HOUR - MINUTE, NOW - 3 * HOUR)):
            insert_new(self.db, [Story(story_id=f'st_{n:0>12}', first_seen=at, last_seen=at, item_count=1,
                                       author_count=1, source_kinds=['x_account'], title_zh=f'突发{n}',
                                       breaking_what=f'经过{n}')])
            self.mailed(at, ref=f'st_{n:0>12}', **({'status': 'failed', 'mailed_to': []} if n == 2 else {}))
            self.mailed(at, AlertKind.DIGEST, f'd{n}', body=f'速递{n}')
            day = f'2026-12-0{8 - n}'
            insert_new(self.db, [Brief(kind='close', day=day, created_at=at, subject='s', text=f'日报{n}' + '长' * 9000)])
            self.mailed(at, AlertKind.BRIEF, f'close:{day}', **({'status': 'failed', 'mailed_to': []} if n == 2 else {}))
        self.mailed(NOW - 2 * HOUR, AlertKind.DIGEST, 'failed', status='failed', mailed_to=[], body='没发出去')
        self.news('降息')
        told = self.read()[0]
        for part in ('突发0：经过0', '速递0', '日报0'):
            self.assertIn(part, told)
        for part in ('突发1', '速递1', '日报1', '没发出去', '突发2', '日报2'):
            self.assertNotIn(part, told)
        self.assertLess(len(told), 9000)

    def test_without_news_nothing_is_asked_or_sent(self):
        self.mailed()
        client = llm()
        self.assertEqual((self.run_round(client).ok, client.requests, self.mailbox.call_count), (True, [], 0))

    def test_a_digest_that_could_not_go_out_is_tried_again_after_a_while(self):
        for name, client, mailbox, note, error, stored in (
                ('refused', llm(refuse=['digest']), [], [NO_TEXT_NOTE], [], NO_TEXT_NOTE),
                ('over budget', llm(over_budget=['digest']), [], [NO_TEXT_NOTE], [], NO_TEXT_NOTE),
                ('all was told before', llm(news={'topics': []}), [], [], [], NOTHING),
                ('mail server down', llm(), [False], [], [SEND_FAILED], 'send failed')):
            with self.subTest(name):
                self.db.intel_alert.delete_many({})
                self.mailed()
                self.news('降息')
                self.mailbox.side_effect = [*mailbox, True]
                result = self.run_round(client)
                self.assertEqual((result.skipped, result.errors, result.saved), (note, error, 0))
                digest = get(self.db, Alert, kind=AlertKind.DIGEST.value)
                self.assertEqual((digest.status, digest.last_error), ('failed', stored))
                asked = len(client.requests)
                self.assertEqual([self.run_round(client, NOW + n * MINUTE).saved for n in (3, 14)], [0, 0])
                self.assertEqual(len(client.requests), asked)
                self.assertEqual(self.run_round(now=NOW + 15 * MINUTE).saved, 1)
                self.assertIn('今天 13:00 至', self.text())

    def test_a_round_that_was_killed_is_not_repeated_at_once(self):
        self.mailed()
        self.news('降息')
        killed = mock.Mock(generate=mock.Mock(side_effect=KeyboardInterrupt))
        with self.assertRaises(KeyboardInterrupt):
            self.run_round(killed)
        self.assertEqual([self.run_round(now=NOW + n * MINUTE).saved for n in (14, 15)], [0, 1])

    @mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ''})
    def test_without_receivers_a_digest_goes_to_the_log_once_an_hour(self):
        self.mailed()
        for minutes, saved in ((0, 1), (30, 0), (60, 1)):
            now = NOW + minutes * MINUTE
            self.news('降息', at=now - MINUTE)
            self.assertEqual(self.run_round(now=now).saved, saved)
        self.mailbox.assert_not_called()

    def test_a_digest_goes_out_without_the_summary_of_the_day(self):
        self.mailed()
        self.news('降息')
        self.assertEqual(self.run_round(llm(summary={})).skipped, [NO_SUMMARY_NOTE])
        self.assertIn('【这段时间的新闻】', self.text())
        self.assertNotIn('今日总结', self.text())

    def test_only_the_first_events_are_told(self):
        self.mailed()
        self.news('降息')
        topics = [{'topic_zh': f'事{n}', 'text_zh': '发生'} for n in range(MAX_NEWS + 1)]
        self.run_round(llm(news={'topics': topics}))
        self.assertIn(f'事{MAX_NEWS - 1}：', self.text())
        self.assertNotIn(f'事{MAX_NEWS}：', self.text())

    @mock.patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': f'{ME},{OTHER}'})
    def test_a_refused_receiver_does_not_hold_back_the_others(self):
        self.mailed()
        self.mailbox.side_effect = lambda _subject, _text, _html, to: to == [ME]
        for hour in range(3):
            now = NOW + hour * HOUR
            self.news('降息', at=now - MINUTE)
            self.assertEqual(self.run_round(now=now).errors, [SEND_FAILED])
            self.assertEqual(self.run_round(now=now + 20 * MINUTE).errors, [])
        self.assertEqual([call.args[3] for call in self.mailbox.call_args_list], [[ME], [OTHER]] * 3)

    def test_the_first_digest_ever_covers_a_day(self):
        self.news('降息')
        self.assertEqual(self.run_round().saved, 1)
        self.assertIn('12月8日 周二 14:00 至今天 14:00', self.text())


if __name__ == '__main__':
    unittest.main()
