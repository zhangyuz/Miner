"""Chinese summaries of videos with a transcript (``intel.process.videos``)."""
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx

from intel import sources
from intel.config import DEFAULTS, IntelSettings
from intel.contracts import Stance, YoutubeStatus, YoutubeVideo
from intel.llm import Outcome
from intel.llm.base import LlmResult, TokenUsage
from intel.llm.claude import ClaudeClient
from intel.process import videos
from intel.store import get, insert_new

from _intel_testdb import IntelDbTestCase
from test_llm_claude import StubSdk
from test_youtube import CHANNEL, NOW

CFG = DEFAULTS.videos
ANSWER = {'summary_zh': '作者认为核电会受益于数据中心缺电。', 'points_zh': ['Oklo 签下 1.2GW 协议', '估值偏高'],
          'views': [{'name': 'Oklo', 'symbol': 'OKLO', 'stance': 'bullish', 'reason_zh': '订单确定'},
                    {'name': '铀矿股', 'symbol': None, 'stance': 'mixed', 'reason_zh': '涨幅已大'}]}


class Client:
    """Answers ``summarize`` with the given results in turn, the last one again and again."""
    available = True

    def __init__(self, *results):
        self.results, self.asked = list(results), []

    def summarize(self, purpose, schema, text):
        self.asked.append((purpose, text))
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        return result(schema) if callable(result) else result


def answer(**changes):
    return lambda schema: LlmResult(Outcome.OK, value=schema.model_validate(ANSWER | changes), usage=TokenUsage(),
                                    usd=0.05)


ANSWERED_BADLY = LlmResult(Outcome.FAILED, error='invalid output', usage=TokenUsage(), usd=0.05)
NOT_ANSWERED = LlmResult(Outcome.FAILED, error='400 invalid_request_error: no API credits left')


class SummaryTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        sources.add_source(self.db, 'youtube', CHANNEL, name='美股频道')

    def add(self, video_id, *, hours=1, transcript='核电是新的 AI 交易吗。' * 40, **fields):
        fields = {'status': YoutubeStatus.TRANSCRIBED, 'channel_id': CHANNEL} | fields
        insert_new(self.db, [YoutubeVideo(video_id=video_id, title=f'视频 {video_id}', transcript=transcript,
                                          url=f'https://www.youtube.com/watch?v={video_id}',
                                          published_at=NOW - timedelta(hours=hours), **fields)])

    def run_round(self, client, settings=DEFAULTS):
        with mock.patch.object(videos, 'utcnow', return_value=NOW):
            return videos.summarize_videos(self.db, settings, client)

    def video(self, video_id):
        return get(self.db, YoutubeVideo, video_id=video_id)

    def test_a_summary_is_stored_once(self):
        self.add('one')
        client = Client(answer())
        self.assertEqual((self.run_round(client).saved, self.run_round(client).saved), (1, 0))
        got = self.video('one')
        self.assertEqual((got.summary_zh, got.summary_points), (ANSWER['summary_zh'], ANSWER['points_zh']))
        self.assertEqual([(v.name, v.symbol, v.stance, v.reason_zh) for v in got.summary_views],
                         [('Oklo', 'OKLO', Stance.BULLISH, '订单确定'), ('铀矿股', '', Stance.MIXED, '涨幅已大')])
        self.assertEqual((got.summarized_at, got.summary_attempts), (NOW, 1))
        self.assertEqual(len(client.asked), 1)

    def test_the_model_reads_title_channel_and_transcript(self):
        self.add('one', transcript='开头' + '很长的字幕' * CFG.max_transcript_chars)
        client = Client(answer())
        self.run_round(client)
        [(purpose, text)] = client.asked
        self.assertEqual(purpose, 'video_summary')
        for part in ('视频 one', '美股频道', '2026-12-', '开头'):
            self.assertIn(part, text)
        self.assertLess(len(text), CFG.max_transcript_chars + 500)
        self.assertIn('cut off', text)

    def test_a_transcript_that_fits_is_read_whole(self):
        self.add('one', transcript='字' * CFG.max_transcript_chars)
        client = Client(answer())
        self.run_round(client)
        self.assertTrue(client.asked[0][1].endswith('字' * CFG.max_transcript_chars))

    def test_only_recent_videos_with_a_transcript_of_enabled_channels(self):
        self.add('old', hours=24 * CFG.max_age_days + 1)
        self.add('pending', status=YoutubeStatus.PENDING, transcript='')
        self.add('short', transcript='没什么内容')
        other = 'UC' + 'z' * 22
        sources.add_source(self.db, 'youtube', other)
        sources.set_enabled(self.db, f'yt:{other}', False)
        self.add('switched_off', channel_id=other)
        client = Client(answer())
        self.assertEqual((self.run_round(client).saved, client.asked), (0, []))

    def test_a_video_stored_before_summaries_existed_is_summarized(self):
        self.add('one')
        self.db.intel_youtube.update_one({}, {'$unset': dict.fromkeys(
            ('summary_points', 'summary_views', 'summarized_at', 'summary_attempts'), '')})
        self.assertEqual(self.run_round(Client(answer())).saved, 1)

    def test_newest_first_and_a_few_per_round(self):
        for n in range(CFG.summaries_per_round + 1):
            self.add(f'v{n}', hours=n + 1)
        client = Client(answer())
        self.assertEqual(self.run_round(client).saved, CFG.summaries_per_round)
        self.assertIn('视频 v0', client.asked[0][1])
        self.assertIsNone(self.video(f'v{CFG.summaries_per_round}').summarized_at)

    def test_a_video_the_model_cannot_summarize_is_given_up(self):
        self.add('bad')
        self.add('good', hours=2)
        client = Client(ANSWERED_BADLY, answer())
        first = self.run_round(client)
        self.assertEqual((first.ok, first.saved, first.skipped), (True, 1, []))
        client = Client(ANSWERED_BADLY)
        for _ in range(CFG.max_attempts - 2):
            self.assertEqual(self.run_round(client).skipped, [])
        self.assertEqual(self.run_round(client).skipped, [videos.GIVEN_UP_NOTE])
        self.run_round(client)
        self.assertEqual(len(client.asked), CFG.max_attempts - 1)
        self.assertEqual(self.video('bad').summary_attempts, CFG.max_attempts)

    def test_an_empty_summary_is_no_summary(self):
        self.add('one')
        self.assertEqual(self.run_round(Client(answer(summary_zh='  '))).saved, 0)
        self.assertEqual((self.video('one').summarized_at, self.video('one').summary_attempts), (None, 1))

    def test_a_request_the_model_never_saw_costs_no_attempt(self):
        self.add('one')
        self.add('two', hours=2)
        client = Client(NOT_ANSWERED)
        result = self.run_round(client)
        self.assertEqual((result.ok, len(client.asked)), (False, 1))
        self.assertIn('no API credits', result.errors[0])
        self.assertEqual(self.video('one').summary_attempts, 0)

    def test_a_lost_connection_costs_no_attempt_though_its_estimate_is_booked(self):
        self.add('one')
        request = httpx.Request('POST', 'https://api.anthropic.com/v1/messages')
        for failure in (anthropic.APIConnectionError(request=request), anthropic.APITimeoutError(request=request)):
            with self.subTest(failure):
                sdk = StubSdk()
                sdk.replies.append(failure)
                result = self.run_round(ClaudeClient(self.db, DEFAULTS, sdk=sdk))
                self.assertEqual((result.ok, self.video('one').summary_attempts), (False, 0))
                self.assertIn('connection error', result.errors[0])

    def test_the_budget_and_rate_limit_wait_for_a_later_round(self):
        for outcome in (Outcome.OVER_BUDGET, Outcome.RATE_LIMITED):
            with self.subTest(outcome):
                self.add(f'v{outcome.value}')
                client = Client(LlmResult(outcome, error='wait'))
                result = self.run_round(client)
                self.assertEqual((result.ok, result.saved, len(client.asked)), (True, 0, 1))
                self.assertEqual(result.skipped, [f'videos: summaries wait: {outcome}'])
                self.assertEqual(self.video(f'v{outcome.value}').summary_attempts, 0)

    def test_without_credentials_nothing_is_read(self):
        self.add('one')
        result = self.run_round(SimpleNamespace(available=False))
        self.assertEqual((result.ok, result.skipped), (True, ['videos: summaries wait: unavailable']))

    def test_too_many_and_too_long_parts_are_cut(self):
        self.add('one')
        views = [{'name': 'x' * 500, 'symbol': 'not a symbol', 'stance': 'neutral', 'reason_zh': '理' * 999}] * 50
        self.run_round(Client(answer(summary_zh='长' * 9999, points_zh=['', *['点' * 999] * 50], views=views)))
        got = self.video('one')
        self.assertEqual(len(got.summary_zh), CFG.summary_chars)
        self.assertEqual([len(p) for p in got.summary_points], [CFG.point_chars] * CFG.max_points)
        self.assertEqual(len(got.summary_views), CFG.max_views)
        self.assertEqual((got.summary_views[0].symbol, len(got.summary_views[0].reason_zh)), ('', CFG.point_chars))


class SettingsTest(unittest.TestCase):
    def test_a_summary_stays_within_its_price(self):
        worst_tokens_per_char = 1.3
        usd_per_mtok, _ = DEFAULTS.llm.prices_per_mtok[DEFAULTS.llm.models.video_summary]
        self.assertLess(CFG.max_transcript_chars * worst_tokens_per_char * usd_per_mtok / 1e6, 0.35)
        self.assertEqual(IntelSettings.model_validate({'videos': {'max_age_days': 3}}).videos.max_age_days, 3)
