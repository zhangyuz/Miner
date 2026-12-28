from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx2
from anthropic import transform_schema
from anthropic.types.beta import BetaMessage
from anthropic.types.messages import MessageBatch, MessageBatchIndividualResponse
from pydantic import BaseModel

from intel.config import DEFAULTS
from intel.contracts import Item, LlmBatch, LlmUsage, utcnow
from intel.llm import claude, prompts
from intel.llm.base import Outcome, encode_custom_id
from intel.llm.claude import BATCH_CLOCK_SKEW, BATCH_GIVE_UP_HOURS, REQUEST_TIMEOUT_S, RESULTS_GIVE_UP_HOURS
from intel.llm.schemas import AnnotationOut
from intel.store import find, get, insert_new

from _intel_testdb import IntelDbTestCase

OPUS, HAIKU, FALLBACK = 'claude-opus-5-5', 'claude-haiku-5-5', 'claude-opus-4-8'
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)
CREATION_WINDOW = timedelta(seconds=REQUEST_TIMEOUT_S) + BATCH_CLOCK_SKEW
OK, FAILED, RATE_LIMITED = Outcome.OK, Outcome.FAILED, Outcome.RATE_LIMITED


class Verdict(BaseModel):
    new_event: bool
    reason: str


VERDICT = '{"new_event": true, "reason": "first report"}'
ANNOTATION = json.dumps({'lang': 'en', 'market_relevant': True, 'event_type': 'guidance', 'stance': 'bullish',
                         'is_fact': True, 'breaking_candidate': False, 'summary_zh': '英伟达上调指引。',
                         'entities': ['Nvidia'], 'tickers': [{'symbol': 'NVDA', 'stance': 'bullish'}]})


def tokens(given=100, written=50, read=0) -> dict:
    return {'input_tokens': given, 'output_tokens': written, 'cache_read_input_tokens': read,
            'cache_creation_input_tokens': 0}


def message(content, stop='end_turn', model=OPUS, usage=None) -> dict:
    return {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': model, 'stop_reason': stop,
            'content': [{'type': 'text', 'text': content}] if isinstance(content, str) else content,
            'stop_details': {'type': 'refusal', 'category': 'cyber'} if stop == 'refusal' else None,
            'usage': usage or tokens()}


def reply(*args, **kwargs) -> BetaMessage:
    return BetaMessage.model_validate(message(*args, **kwargs))


def result(item_id: str, content=ANNOTATION, stop='end_turn') -> MessageBatchIndividualResponse:
    return MessageBatchIndividualResponse.model_validate({'custom_id': encode_custom_id(item_id), 'result': {
        'type': 'succeeded', 'message': message(content, stop, HAIKU)}})


def unsuccessful(item_id: str, kind: str, error: str = '') -> MessageBatchIndividualResponse:
    detail = {'error': {'type': 'error', 'error': {'type': error, 'message': 'x'}}} if error else {}
    return MessageBatchIndividualResponse.model_validate(
        {'custom_id': encode_custom_id(item_id), 'result': {'type': kind, **detail}})


def batch(batch_id: str, status='in_progress', created_at=None, size=0) -> MessageBatch:
    at = f'{(created_at or utcnow()).isoformat()}Z'
    return MessageBatch.model_validate({
        'id': batch_id, 'type': 'message_batch', 'processing_status': status, 'created_at': at,
        'expires_at': '2099-01-01T00:00:00Z', 'ended_at': at if status == 'ended' else None,
        'request_counts': {'canceled': 0, 'errored': 0, 'expired': 0, 'processing': size, 'succeeded': 0}})


def http_error(cls, status: int, kind: str, text='x', headers=None):
    response = httpx2.Response(status, headers=headers,
                               request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x'))
    return cls('error', response=response, body={'type': 'error', 'error': {'type': kind, 'message': text}})


TIMEOUT = anthropic.APITimeoutError(request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x'))
TOO_MANY = http_error(anthropic.RateLimitError, 429, 'rate_limit_error', headers={'retry-after': '120'})
DOWN = http_error(anthropic.InternalServerError, 500, 'api_error')
UNKNOWN = http_error(anthropic.NotFoundError, 404, 'not_found_error')


def item(item_id: str) -> Item:
    return Item(item_id=item_id, kind='tweet', source_key='x:someone', author='someone', text='$NVDA guidance raised',
                published_at=datetime(2026, 12, 13, 14, 30), fetched_at=datetime(2026, 12, 13, 14, 31))


class ClaudeTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.new_client()

    def new_client(self, **caps):
        limits = DEFAULTS.llm.daily_usd_caps.model_copy(update=caps)
        settings = DEFAULTS.model_copy(update={'llm': DEFAULTS.llm.model_copy(update={'daily_usd_caps': limits})})
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'test-not-a-key'}, clear=True), \
                mock.patch.object(claude.anthropic, 'Anthropic') as built:
            self.client = claude.ClaudeClient(self.db, settings)
        self.assertLessEqual(built.call_args.kwargs['timeout'], 90)
        self.sdk = built.return_value
        self.create = self.sdk.with_options.return_value.beta.messages.create
        self.send_batch = self.sdk.with_options.return_value.messages.batches.create
        self.batches = self.sdk.messages.batches
        self.batches.list.return_value = []
        self.batches.results.return_value = []

    def generate(self, purpose='brief', prompt='p'):
        return self.client.generate(purpose, Verdict, prompt, system='SYS')

    def booked(self) -> list[LlmUsage]:
        return find(self.db, LlmUsage, {})

    def record(self, batch_id: str, *item_ids: str, age=10 * MINUTE, status='in_progress', ended_age=None):
        now = utcnow()
        insert_new(self.db, [LlmBatch(batch_id=batch_id, purpose='annotate', model=HAIKU, status=status,
                                      custom_ids=[encode_custom_id(i) for i in item_ids], submitted_at=now - age,
                                      ended_at=None if ended_age is None else now - ended_age)])

    def recorded(self) -> dict[str, str]:
        return {rec.batch_id.split(':')[0]: rec.status for rec in find(self.db, LlmBatch, {})}


class GenerateTest(ClaudeTestCase):
    def test_an_answer_and_what_it_cost(self):
        self.create.return_value = reply(VERDICT, usage=tokens(1000, 200, read=3000))
        got = self.generate('breaking_confirm', 'is this new?')
        self.assertEqual((got.outcome, got.value), (OK, Verdict(new_event=True, reason='first report')))
        sent = self.create.call_args.kwargs
        self.assertEqual((sent['model'], sent['fallbacks'], sent['betas'], sent['messages']),
                         (OPUS, 'default', [claude.FALLBACK_BETA], [{'role': 'user', 'content': 'is this new?'}]))
        self.assertEqual(sent['system'], [{'type': 'text', 'text': 'SYS', 'cache_control': {'type': 'ephemeral'}}])
        self.assertEqual(sent['output_config'], {'effort': 'medium', 'format': {'type': 'json_schema',
                                                                                'schema': transform_schema(Verdict)}})
        row, = self.booked()
        self.assertEqual((row.purpose, row.model, row.calls, row.input_tokens, row.cache_read_tokens),
                         ('breaking_confirm', OPUS, 1, 1000, 3000))
        self.assertAlmostEqual(row.usd, (1000 * 4 + 200 * 20 + 3000 * 0.2) / 1e6)
        self.assertAlmostEqual(got.usd, row.usd)

    def test_haiku_is_asked_without_a_fallback(self):
        self.create.return_value = reply(VERDICT)
        self.assertEqual(self.generate('day_summary', 'news').outcome, OK)
        sent = self.create.call_args.kwargs
        self.assertEqual((sent['model'], {'fallbacks', 'betas'} & set(sent)), (HAIKU, set()))

    def test_a_request_that_costs_money_is_never_repeated_by_the_sdk(self):
        self.sdk.with_options.assert_called_once_with(max_retries=0)

    def test_an_unusable_answer_is_paid_for_too(self):
        for n, (content, stop, outcome) in enumerate((('I cannot', 'refusal', Outcome.REFUSED),
                                                      ('{"new', 'max_tokens', Outcome.TRUNCATED),
                                                      ('{"reason": 1}', 'end_turn', FAILED)), 1):
            self.create.return_value = reply(content, stop)
            got = self.generate()
            self.assertEqual((got.outcome, got.value, self.booked()[0].calls), (outcome, None, n))

    def test_a_fallback_is_booked_for_each_model(self):
        parts = [{'type': 'message', 'model': OPUS, **tokens(1000, 100)},
                 {'type': 'fallback_message', 'model': FALLBACK, **tokens(1200, 300)}]
        content = [{'type': 'text', 'text': 'I cannot'},
                   {'type': 'fallback', 'from': {'model': OPUS}, 'to': {'model': FALLBACK},
                    'trigger': {'type': 'refusal', 'category': None}}, {'type': 'text', 'text': VERDICT}]
        self.create.return_value = reply(content, model=FALLBACK, usage={**tokens(2200, 400), 'iterations': parts})
        got = self.generate()
        self.assertEqual((got.outcome, got.model, got.usage.input_tokens), (OK, FALLBACK, 2200))
        self.assertEqual({r.model: (r.input_tokens, r.output_tokens, r.calls) for r in self.booked()},
                         {OPUS: (1000, 100, 1), FALLBACK: (1200, 300, 0)})
        self.assertAlmostEqual(got.usd, sum(r.usd for r in self.booked()))

    def test_a_lost_answer_is_booked_at_the_most_it_can_cost(self):
        self.new_client(brief=0.5)
        self.create.side_effect = TIMEOUT
        prompt = '英伟达' * 500
        got = self.generate(prompt=prompt)
        self.assertEqual((got.outcome, got.error), (FAILED, 'connection error: APITimeoutError'))
        self.assertGreaterEqual(got.usd, (len(prompt.encode()) * 4 + claude.MAX_TOKENS['brief'] * 20) / 1e6)
        self.assertEqual([(r.calls, r.estimated_calls, r.usd) for r in self.booked()], [(0, 1, got.usd)])
        self.generate()
        self.assertEqual((self.generate().outcome, self.create.call_count), (Outcome.OVER_BUDGET, 2))

    def test_a_refused_request_costs_nothing(self):
        credit = 'Your credit balance is too low to access the Anthropic API.'
        for error, part in ((http_error(anthropic.BadRequestError, 400, 'invalid_request_error'),
                             '400 invalid_request_error'),
                            (http_error(anthropic.BadRequestError, 400, 'invalid_request_error', credit),
                             'no API credits'),
                            (http_error(anthropic.APIStatusError, 402, 'billing_error'), 'no API credits')):
            self.create.side_effect = error
            got = self.generate()
            self.assertEqual((got.outcome, self.booked()), (FAILED, []))
            self.assertIn(part, got.error)

    def test_a_rate_limit_holds_back_every_request_to_the_model(self):
        self.create.side_effect = TOO_MANY
        self.assertEqual([self.generate().outcome, self.generate('theme_name').outcome], [RATE_LIMITED] * 2)
        self.create.assert_called_once()

    def test_nothing_is_sent_without_a_key_or_a_budget_or_a_known_purpose(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.client = claude.ClaudeClient(self.db, DEFAULTS)
        self.assertEqual((self.client.available, self.generate().outcome, self.client.collect_annotations(),
                          self.client.submit_annotations([item('x:1')]).outcome),
                         (False, Outcome.UNAVAILABLE, [], Outcome.UNAVAILABLE))
        self.new_client(brief=0, annotate=0)
        self.assertEqual((self.generate().outcome, self.client.submit_annotations([item('x:1')]).outcome),
                         (Outcome.OVER_BUDGET, Outcome.OVER_BUDGET))
        with self.assertRaises(ValueError):
            self.generate('gossip')
        self.create.assert_not_called()
        self.send_batch.assert_not_called()


class SubmitTest(ClaudeTestCase):
    def submit(self, *item_ids: str):
        return self.client.submit_annotations([item(i) for i in item_ids])

    def test_items_are_sent_once(self):
        too_long = 'x:' + '9' * 60
        self.send_batch.side_effect = [SimpleNamespace(id='b1'), SimpleNamespace(id='b2')]
        first = self.submit('x:1', 'x:1', too_long)
        self.assertEqual((first.outcome, first.batch_id, first.item_ids, [f.item_id for f in first.failed]),
                         (OK, 'b1', ('x:1',), [too_long]))
        request, = self.send_batch.call_args.kwargs['requests']
        self.assertEqual(request, {'custom_id': encode_custom_id('x:1'), 'params': {
            'model': HAIKU, 'max_tokens': claude.MAX_TOKENS['annotate'],
            'system': [{'type': 'text', 'text': prompts.ANNOTATE_SYSTEM, 'cache_control': {'type': 'ephemeral'}}],
            'messages': [{'role': 'user', 'content': prompts.annotate_user(item('x:1'))}],
            'output_config': {'effort': 'low',
                              'format': {'type': 'json_schema', 'schema': transform_schema(AnnotationOut)}}}})
        second, third = self.submit('x:1', 'x:2'), self.submit('x:2')
        self.assertEqual((second.item_ids, second.in_flight, third.batch_id, third.in_flight),
                         (('x:2',), ('x:1',), None, ('x:2',)))
        self.assertEqual((self.recorded(), self.client.in_flight()),
                         ({'b1': 'in_progress', 'b2': 'in_progress'}, {'x:1', 'x:2'}))

    def test_the_oldest_open_batch_says_since_when_items_wait(self):
        self.assertIsNone(self.client.in_flight_since())
        for batch_id, age, status in (('new', HOUR, 'in_progress'), ('old', 5 * HOUR, 'ended'),
                                      ('done', 9 * HOUR, 'collected')):
            self.record(batch_id, f'x:{batch_id}', age=age, status=status)
        self.assertEqual(self.client.in_flight_since(), get(self.db, LlmBatch, batch_id='old').submitted_at)

    def test_a_refused_batch_leaves_the_items_free(self):
        self.send_batch.side_effect = TOO_MANY
        self.assertEqual([self.submit('x:1').outcome, self.submit('x:1').outcome], [RATE_LIMITED] * 2)
        self.assertEqual((self.recorded(), self.send_batch.call_count), ({}, 1))

    def test_nothing_is_sent_that_is_not_recorded_first(self):
        with mock.patch.object(claude, 'insert_new',
                               side_effect=RuntimeError('mongo down')), self.assertRaises(RuntimeError):
            self.submit('x:1')
        self.send_batch.assert_not_called()


class LostSubmissionTest(ClaudeTestCase):
    def submit(self, *item_ids: str):
        return self.client.submit_annotations([item(i) for i in item_ids])

    def test_the_batch_the_server_made_is_found_and_adopted(self):
        now = utcnow()
        self.record('known', 'x:0', age=0 * MINUTE)
        self.send_batch.side_effect = TIMEOUT
        self.batches.list.return_value = [
            batch('known', size=2), batch('other_size', size=5), batch('b9', size=2),
            batch('too_old', created_at=now - 2 * HOUR, size=2)]
        got = self.submit('x:1', 'x:2')
        self.assertEqual((got.outcome, got.batch_id, got.item_ids), (OK, 'b9', ('x:1', 'x:2')))
        self.assertEqual((self.recorded(), self.client.in_flight()),
                         ({'known': 'in_progress', 'b9': 'in_progress'}, {'x:0', 'x:1', 'x:2'}))
        self.assertEqual([(r.purpose, r.estimated_calls) for r in self.booked()], [('annotate', 2)])
        self.assertIsNotNone(get(self.db, LlmBatch, batch_id='b9').usage_booked_at)

    def test_a_batch_that_appears_later_is_adopted_then(self):
        for error, estimated in ((TIMEOUT, 1), (DOWN, 0)):
            with self.subTest(error):
                for name in ('intel_llm_batch', 'intel_llm_usage'):
                    self.db[name].delete_many({})
                self.send_batch.side_effect, self.batches.list.return_value = error, []
                got = self.submit('x:1')
                self.assertEqual((got.outcome, got.in_flight, len(self.booked())), (FAILED, ('x:1',), estimated))
                self.batches.list.return_value = [batch('late', created_at=utcnow() + timedelta(seconds=5), size=1)]
                self.client.collect_annotations()
                self.assertEqual(self.recorded(), {'late': 'in_progress'})
                self.assertEqual(get(self.db, LlmBatch, batch_id='late').usage_booked_at is not None, bool(estimated))

    def test_a_batch_that_fits_two_submissions_is_given_to_neither(self):
        self.record('submit:first', 'x:1', 'x:2', age=0 * MINUTE, status='submitting')
        self.send_batch.side_effect = TIMEOUT
        self.batches.list.return_value = [batch('b1', size=2)]
        self.assertEqual(self.submit('x:3', 'x:4').outcome, FAILED)
        self.assertEqual((self.recorded(), self.client.in_flight()),
                         ({'submit': 'submitting'}, {'x:1', 'x:2', 'x:3', 'x:4'}))

    def test_the_items_are_released_once_no_batch_can_appear_any_more(self):
        self.record('submit:young', 'x:1', age=CREATION_WINDOW - MINUTE / 2, status='submitting')
        self.record('submit:old', 'x:2', age=CREATION_WINDOW + MINUTE / 60, status='submitting')
        self.batches.list.return_value = [batch('other', size=3)]
        self.assertEqual((self.client.collect_annotations(), self.client.in_flight()), ([], {'x:1'}))


class CollectTest(ClaudeTestCase):
    def test_every_item_gets_its_own_result_until_the_batch_is_acknowledged(self):
        outcomes = {'x:ok': OK, 'x:refused': Outcome.REFUSED, 'x:cut': Outcome.TRUNCATED, 'x:incomplete': FAILED,
                    'x:bad': FAILED, 'x:busy': RATE_LIMITED, 'x:5xx': RATE_LIMITED, 'x:504': RATE_LIMITED,
                    'x:expired': FAILED, 'x:canceled': FAILED, 'x:missing': FAILED}
        self.record('b1', *outcomes)
        self.batches.retrieve.return_value = batch('b1', 'ended')
        self.batches.results.return_value = [
            unsuccessful('x:canceled', 'canceled'), unsuccessful('x:expired', 'expired'),
            unsuccessful('x:504', 'errored', 'timeout_error'), unsuccessful('x:5xx', 'errored', 'api_error'),
            unsuccessful('x:busy', 'errored', 'overloaded_error'),
            unsuccessful('x:bad', 'errored', 'invalid_request_error'),
            result('x:incomplete', '{"lang": "en"}'), result('x:cut', '{"lang"', 'max_tokens'),
            result('x:refused', 'no', 'refusal'), result('x:ok')]
        for _ in range(2):
            got, = self.client.collect_annotations()
            self.assertEqual({r.item_id: r.outcome for r in got.results}, outcomes)
            self.assertEqual((self.recorded(), self.client.in_flight()), ({'b1': 'ended'}, set(outcomes)))
        annotation = got.results[0].annotation
        self.assertEqual((annotation.summary_zh, annotation.model, annotation.tickers[0].symbol),
                         ('英伟达上调指引。', HAIKU, 'NVDA'))
        row, = self.booked()
        self.assertEqual((row.purpose, row.calls, row.input_tokens), ('annotate', 4, 400))
        self.assertAlmostEqual(row.usd, 4 * (100 * 0.1 + 50 * 0.5) / 1e6 / 2)
        self.assertEqual([self.client.ack('b1'), self.client.ack('b1'), self.client.ack('unknown')],
                         [True, False, False])
        self.assertEqual((self.client.collect_annotations(), self.client.in_flight()), ([], set()))

    def test_a_batch_that_is_not_ready_or_is_given_up_does_not_hold_up_the_later_ones(self):
        limit, results_limit = BATCH_GIVE_UP_HOURS * HOUR, RESULTS_GIVE_UP_HOURS * HOUR
        running = batch('first')
        for name, given, call, answer, status in (
                ('lost', {'status': 'submitting', 'age': limit - MINUTE}, 'list', TIMEOUT, 'unsettled'),
                ('lost for too long', {'status': 'submitting', 'age': limit + MINUTE}, 'list', TIMEOUT, 'failed'),
                ('lost, unexpected error', {'status': 'submitting', 'age': limit - MINUTE}, 'list', RuntimeError(),
                 'unsettled'),
                ('young', {'age': MINUTE}, None, None, None),
                ('running', {'age': limit - MINUTE}, 'retrieve', running, None),
                ('running for too long', {'age': limit + MINUTE}, 'retrieve', running, 'failed'),
                ('unreadable', {'age': limit - MINUTE}, 'retrieve', DOWN, None),
                ('unreadable for too long', {'age': limit + MINUTE}, 'retrieve', DOWN, 'failed'),
                ('not found', {'age': limit - MINUTE}, 'retrieve', UNKNOWN, 'failed'),
                ('unreadable results', {'status': 'ended', 'ended_age': MINUTE}, 'results', DOWN, None),
                ('unreadable results for too long', {'status': 'ended', 'ended_age': results_limit + MINUTE},
                 'results', DOWN, 'failed')):
            with self.subTest(name):
                self.db.intel_llm_batch.delete_many({})
                self.new_client()
                self.record('first', 'x:1', **given)
                self.record('last', 'x:2', status='ended', age=MINUTE / 2)
                if call:
                    getattr(self.batches, call).side_effect = [answer, []]
                got = self.client.collect_annotations()
                self.assertEqual([(b.batch_id, b.status) for b in got],
                                 [*([('first', status)] if status else []), ('last', 'ended')])
                if status == 'failed':
                    self.assertEqual(([(r.item_id, r.outcome) for r in got[0].results], self.recorded()['first']),
                                     ([('x:1', FAILED)], 'failed'))

    def test_a_rate_limit_ends_the_round(self):
        self.record('old', 'x:1', status='ended', age=30 * MINUTE)
        self.record('new', 'x:2', status='ended')
        self.batches.results.side_effect = TOO_MANY
        self.assertEqual((self.client.collect_annotations(), self.batches.results.call_count), ([], 1))

    def test_a_batch_that_could_not_be_booked_is_collected_again(self):
        self.record('first', 'x:1', status='ended', age=30 * MINUTE)
        self.record('second', 'x:2', status='ended')
        self.batches.results.side_effect = lambda batch_id: [result({'first': 'x:1', 'second': 'x:2'}[batch_id])]
        with mock.patch.object(claude.quota, 'record', side_effect=[RuntimeError('mongo hiccup'), 0.0]):
            self.assertEqual([b.batch_id for b in self.client.collect_annotations()], ['second'])
        self.assertIn('mongo hiccup', get(self.db, LlmBatch, batch_id='first').last_error)
        self.assertEqual((len(self.client.collect_annotations()), self.booked()[0].calls), (2, 1))


if __name__ == '__main__':
    unittest.main()
