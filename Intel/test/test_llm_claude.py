"""Claude adapter against a stub SDK that returns real SDK types. No network, no key."""
import json
import os
import random
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx2
from anthropic import transform_schema
from anthropic.types import Message
from anthropic.types.beta import BetaMessage
from anthropic.types.messages import MessageBatch, MessageBatchIndividualResponse
from pydantic import BaseModel

from intel.config import DEFAULTS, save_overrides
from intel.contracts import Item, LlmBatch, LlmUsage, utcnow
from intel.llm import LLMClient, claude, make_client, prompts
from intel.llm.base import Outcome, decode_custom_id, encode_custom_id
from intel.llm.schemas import AnnotationOut
from intel.store import find, get, insert_new

from _intel_testdb import IntelDbTestCase

OPUS, HAIKU = 'claude-opus-5-5', 'claude-haiku-5-5'


class Verdict(BaseModel):
    new_event: bool
    reason: str


ANN = {'lang': 'en', 'market_relevant': True, 'event_type': 'guidance', 'stance': 'bullish',
       'is_fact': True, 'breaking_candidate': False, 'summary_zh': '英伟达上调指引。',
       'entities': ['Nvidia'], 'tickers': [{'symbol': 'NVDA', 'stance': 'bullish'}]}


def _usage(inp=100, out=50, read=0, write=0):
    return {'input_tokens': inp, 'output_tokens': out, 'cache_read_input_tokens': read,
            'cache_creation_input_tokens': write}


def _beta_msg(content, stop='end_turn', model=OPUS, category=None, usage=None):
    if isinstance(content, str):
        content = [{'type': 'text', 'text': content}]
    details = {'type': 'refusal', 'category': category} if stop == 'refusal' else None
    return BetaMessage.model_validate({
        'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': model, 'content': content,
        'stop_reason': stop, 'stop_details': details, 'usage': usage or _usage()})


THINKING = {'type': 'thinking', 'thinking': '', 'signature': 'sig'}   # 5.5 default: omitted


def _msg(content, stop='end_turn', model=HAIKU, usage=None):
    if isinstance(content, str):
        content = [{'type': 'text', 'text': content}]
    return {'id': 'msg_b', 'type': 'message', 'role': 'assistant', 'model': model,
            'content': content, 'stop_reason': stop,
            'stop_details': {'type': 'refusal', 'category': 'cyber'} if stop == 'refusal' else None,
            'usage': usage or _usage()}


def _entry(item_id, result):
    return MessageBatchIndividualResponse.model_validate(
        {'custom_id': encode_custom_id(item_id), 'result': result})


def _batch(status, batch_id='msgbatch_1', ended_at=datetime(2026, 12, 13, 15, 0)):
    now = f'{ended_at.isoformat()}Z'
    return MessageBatch.model_validate({
        'id': batch_id, 'type': 'message_batch', 'processing_status': status, 'created_at': now,
        'expires_at': '2026-12-14T15:00:00Z', 'ended_at': now if status == 'ended' else None,
        'request_counts': {'canceled': 0, 'errored': 0, 'expired': 0, 'processing': 0,
                           'succeeded': 0}})


def _http_error(cls, status, kind, retry_after=None, message='x'):
    headers = {'retry-after': str(retry_after)} if retry_after else {}
    response = httpx2.Response(status, headers=headers,
                               request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x'))
    return cls('error', response=response, body={'type': 'error', 'error': {'type': kind,
                                                                             'message': message}})


class StubSdk:
    """Records every call; replies from queues (an exception in a queue is raised)."""

    def __init__(self):
        self.calls = []
        self.replies = []            # beta.messages.create
        self.batch_replies = []      # messages.batches.create
        self.retrieve_replies = []
        self.results_replies = []
        self.list_replies = []       # messages.batches.list (one page each)
        self.options = []            # with_options kwargs
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._call('create', self.replies)))
        self.messages = SimpleNamespace(batches=SimpleNamespace(
            create=self._call('batch_create', self.batch_replies),
            retrieve=self._call('retrieve', self.retrieve_replies),
            results=self._call('results', self.results_replies),
            list=self._call('list', self.list_replies)))

    def with_options(self, **kwargs):
        self.options.append(kwargs)
        return self

    def _call(self, name, queue):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return call

    def named(self, name):
        return [c for c in self.calls if c[0] == name]


def _item(item_id, text='$NVDA guidance raised'):
    return Item(item_id=item_id, kind={'x': 'tweet', 'rss': 'news', 'yt': 'video'}[
        item_id.split(':')[0]], source_key='x:someone', author='someone',
        published_at=datetime(2026, 12, 13, 14, 30), fetched_at=datetime(2026, 12, 13, 14, 31),
        text=text)


class ClaudeTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.sdk = StubSdk()
        self.client = claude.ClaudeClient(self.db, DEFAULTS, sdk=self.sdk)

    def usage_rows(self):
        return find(self.db, LlmUsage, {})


class AvailabilityTest(ClaudeTestCase):
    def test_unavailable_without_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            client = claude.ClaudeClient(self.db, DEFAULTS)
        self.assertFalse(client.available)
        res = client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.UNAVAILABLE)
        self.assertEqual(client.submit_annotations([_item('x:1')]).outcome, Outcome.UNAVAILABLE)
        self.assertEqual(client.collect_annotations(), [])

    def test_available_with_key_builds_sdk_client(self):
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'test-not-a-key'}, clear=True):
            client = claude.ClaudeClient(self.db, DEFAULTS)
        self.assertTrue(client.available)

    def test_sdk_client_has_a_short_timeout_and_few_retries(self):
        # synchronous judgments run on the single-writer enrich path: a hung API must not stall it
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'test-not-a-key'}, clear=True), \
                mock.patch.object(claude.anthropic, 'Anthropic') as built:
            claude.ClaudeClient(self.db, DEFAULTS)
        built.assert_called_once_with(timeout=DEFAULTS.llm_runtime.request_timeout_s,
                                      max_retries=DEFAULTS.llm_runtime.sdk_max_retries)
        self.assertLessEqual(DEFAULTS.llm_runtime.request_timeout_s, 90)

    def test_unknown_purpose_raises(self):
        with self.assertRaises(ValueError):
            self.client.generate('gossip', Verdict, 'p', system='s')

    def test_make_client_claude(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            client = make_client(self.db, DEFAULTS)
        self.assertIsInstance(client, claude.ClaudeClient)
        self.assertIsInstance(client, LLMClient)
        self.assertFalse(client.available)

    def test_unknown_provider(self):
        settings = save_overrides(self.db, {'llm': {'provider': 'gemini'}})
        with self.assertRaises(ValueError):
            make_client(self.db, settings)


class GenerateTest(ClaudeTestCase):
    def test_generate_ok_request_shape(self):
        self.sdk.replies.append(_beta_msg('{"new_event": true, "reason": "first report"}',
                                          usage=_usage(1000, 200, read=3000, write=0)))
        res = self.client.generate('breaking_confirm', Verdict, 'is this new?', system='SYS')
        self.assertEqual(res.outcome, Outcome.OK)
        self.assertEqual(res.value, Verdict(new_event=True, reason='first report'))
        (_, _, kw), = self.sdk.named('create')
        self.assertEqual(kw['model'], OPUS)
        self.assertEqual(kw['max_tokens'], DEFAULTS.llm_runtime.max_tokens['breaking_confirm'])
        self.assertEqual(kw['system'], [{'type': 'text', 'text': 'SYS',
                                         'cache_control': {'type': 'ephemeral'}}])
        self.assertEqual(kw['messages'], [{'role': 'user', 'content': 'is this new?'}])
        self.assertEqual(kw['output_config'], {
            'effort': 'medium', 'format': {'type': 'json_schema',
                                           'schema': transform_schema(Verdict)}})
        self.assertEqual(kw['betas'], ['server-side-fallback-2026-07-01'])
        self.assertEqual(kw['fallbacks'], 'default')
        self.assertNotIn('thinking', kw)
        self.assertNotIn('temperature', kw)
        row, = self.usage_rows()
        self.assertEqual((row.purpose, row.model, row.calls, row.input_tokens, row.cache_read_tokens),
                         ('breaking_confirm', OPUS, 1, 1000, 3000))
        self.assertAlmostEqual(row.usd, (1000 * 4 + 200 * 20 + 3000 * 4 * 0.05) / 1e6)
        self.assertAlmostEqual(res.usd, row.usd)

    def test_refusal(self):
        self.sdk.replies.append(_beta_msg('I cannot', stop='refusal', category='cyber'))
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.REFUSED)
        self.assertEqual(res.refusal_category, 'cyber')
        self.assertIsNone(res.value)
        self.assertEqual(len(self.usage_rows()), 1)         # refused calls are still billed

    def test_truncated(self):
        self.sdk.replies.append(_beta_msg('{"new_event": tr', stop='max_tokens'))
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.TRUNCATED)
        self.assertIsNone(res.value)

    def test_refusal_and_truncation_win_over_valid_json(self):
        valid = '{"new_event": true, "reason": "r"}'
        self.sdk.replies.extend([_beta_msg(valid, stop='refusal', category='bio'),
                                 _beta_msg(valid, stop='max_tokens')])
        refused = self.client.generate('brief', Verdict, 'p', system='s')
        cut = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual((refused.outcome, refused.value), (Outcome.REFUSED, None))
        self.assertEqual((cut.outcome, cut.value), (Outcome.TRUNCATED, None))

    def test_leading_empty_thinking_block(self):
        content = [THINKING, {'type': 'text', 'text': '{"new_event": true, "reason": "r"}'}]
        self.sdk.replies.append(_beta_msg(content))
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual((res.outcome, res.value.reason), (Outcome.OK, 'r'))

    def test_invalid_json_failed(self):
        self.sdk.replies.append(_beta_msg('{"new_event": "maybe"}'))
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.FAILED)
        self.assertIn('invalid output', res.error)

    def test_fallback_text_after_fallback_block(self):
        content = [{'type': 'text', 'text': '{"new_ev'},
                   {'type': 'fallback', 'from': {'model': OPUS}, 'to': {'model': 'claude-opus-4-8'},
                    'trigger': {'type': 'refusal', 'category': None}},
                   {'type': 'text', 'text': '{"new_event": false, "reason": "old news"}'}]
        self.sdk.replies.append(_beta_msg(content, model='claude-opus-4-8'))
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.OK)
        self.assertEqual(res.value.reason, 'old news')
        self.assertEqual(res.model, 'claude-opus-4-8')
        self.assertEqual(self.usage_rows()[0].model, OPUS)  # priced at the requested model

    def test_fallback_iterations_booked_per_model(self):
        content = [{'type': 'fallback', 'from': {'model': OPUS}, 'to': {'model': 'claude-opus-4-8'},
                    'trigger': {'type': 'refusal', 'category': None}},
                   {'type': 'text', 'text': '{"new_event": false, "reason": "r"}'}]
        usage = {**_usage(2200, 400), 'iterations': [
            {'type': 'message', 'model': OPUS, 'input_tokens': 1000, 'output_tokens': 100,
             'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0},
            {'type': 'fallback_message', 'model': 'claude-opus-4-8', 'input_tokens': 1200,
             'output_tokens': 300, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}]}
        self.sdk.replies.append(_beta_msg(content, model='claude-opus-4-8', usage=usage))
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertTrue(res.ok)
        rows = {r.model: r for r in self.usage_rows()}
        self.assertEqual({m: (r.input_tokens, r.output_tokens) for m, r in rows.items()},
                         {OPUS: (1000, 100), 'claude-opus-4-8': (1200, 300)})
        self.assertAlmostEqual(rows['claude-opus-4-8'].usd, (1200 * 4 + 300 * 20) / 1e6)
        self.assertEqual((res.usage.input_tokens, res.usage.output_tokens), (2200, 400))
        self.assertAlmostEqual(res.usd, sum(r.usd for r in rows.values()))

    def test_summarize_wraps_document(self):
        self.sdk.replies.append(_beta_msg('{"new_event": false, "reason": "r"}'))
        res = self.client.summarize('video_summary', Verdict, 'long transcript')
        self.assertTrue(res.ok)
        (_, _, kw), = self.sdk.named('create')
        self.assertEqual(kw['system'][0]['text'], prompts.SUMMARY_SYSTEM)
        self.assertEqual(kw['messages'][0]['content'], prompts.summarize_user('long transcript'))

    def test_over_budget_no_call(self):
        settings = save_overrides(self.db, {'llm': {'daily_usd_caps': {'brief': 0}}})
        client = claude.ClaudeClient(self.db, settings, sdk=self.sdk)
        res = client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.OVER_BUDGET)
        self.assertEqual(self.sdk.calls, [])

    def test_rate_limited_backs_off(self):
        self.sdk.replies.append(_http_error(anthropic.RateLimitError, 429, 'rate_limit_error', 120))
        first = self.client.generate('brief', Verdict, 'p', system='s')
        second = self.client.generate('theme_name', Verdict, 'p', system='s')   # same model
        self.assertEqual(first.outcome, Outcome.RATE_LIMITED)
        self.assertEqual(second.outcome, Outcome.RATE_LIMITED)
        self.assertIn('backing off', second.error)
        self.assertEqual(len(self.sdk.calls), 1)
        self.assertEqual(self.usage_rows(), [])

    def test_overloaded_529_rate_limited(self):
        self.sdk.replies.append(_http_error(anthropic.OverloadedError, 529, 'overloaded_error'))
        self.assertEqual(self.client.generate('brief', Verdict, 'p', system='s').outcome,
                         Outcome.RATE_LIMITED)

    def test_other_api_error_failed(self):
        self.sdk.replies.append(_http_error(anthropic.BadRequestError, 400, 'invalid_request_error'))
        self.sdk.replies.append(anthropic.APIConnectionError(
            request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x')))
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.FAILED)
        self.assertIn('400 invalid_request_error', res.error)
        res = self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(res.outcome, Outcome.FAILED)          # no back-off after a 400
        self.assertIn('connection', res.error)


def _timeout():
    return anthropic.APITimeoutError(request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x'))


class _Listing(list):
    """A ``batches.list`` reply: iterating walks every page, ``data`` is the first one."""

    @property
    def data(self):
        return self[:20]


def _listed(batch_id, *, created_at, processing):
    return MessageBatch.model_validate({
        'id': batch_id, 'type': 'message_batch', 'processing_status': 'in_progress',
        'created_at': created_at.isoformat() + 'Z', 'expires_at': '2099-01-01T00:00:00Z',
        'request_counts': {'canceled': 0, 'errored': 0, 'expired': 0, 'processing': processing,
                           'succeeded': 0}})


class CostSafetyTest(ClaudeTestCase):
    """Requests that cost money are sent once (no SDK resend), and a lost reply is booked."""

    def _built_client(self):
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'test-not-a-key'}, clear=True), \
                mock.patch.object(claude.anthropic, 'Anthropic') as built:
            client = claude.ClaudeClient(self.db, DEFAULTS)
        return client, built.return_value

    def test_generate_is_sent_without_sdk_retries(self):
        client, sdk = self._built_client()
        sdk.with_options.assert_called_once_with(max_retries=0)
        posting = sdk.with_options.return_value
        posting.beta.messages.create.return_value = _beta_msg('{"new_event": true, "reason": "r"}')
        self.assertTrue(client.generate('brief', Verdict, 'p', system='s').ok)
        posting.beta.messages.create.assert_called_once()
        sdk.beta.messages.create.assert_not_called()

    def test_batch_create_is_sent_without_sdk_retries(self):
        client, sdk = self._built_client()
        posting = sdk.with_options.return_value
        posting.messages.batches.create.return_value = SimpleNamespace(id='msgbatch_1')
        self.assertEqual(client.submit_annotations([_item('x:1')]).batch_id, 'msgbatch_1')
        posting.messages.batches.create.assert_called_once()
        sdk.messages.batches.create.assert_not_called()

    def test_long_purposes_get_a_longer_timeout(self):
        timeouts = DEFAULTS.llm_runtime.timeout_s
        for purpose in ('brief', 'theme_name', 'video_summary'):
            self.assertGreater(timeouts[purpose], timeouts['breaking_confirm'])
        self.sdk.replies.append(_beta_msg('{"new_event": true, "reason": "r"}'))
        self.client.generate('brief', Verdict, 'p', system='s')
        (_, _, kw), = self.sdk.named('create')
        self.assertEqual(kw['timeout'], timeouts['brief'])

    def test_timeout_books_a_conservative_estimate(self):
        prompt = '英伟达' * 500
        self.sdk.replies.append(_timeout())
        res = self.client.generate('brief', Verdict, prompt, system='SYS')
        self.assertEqual(res.outcome, Outcome.FAILED)
        self.assertIn('APITimeoutError', res.error)
        row, = self.usage_rows()
        self.assertEqual((row.purpose, row.model, row.calls, row.estimated_calls),
                         ('brief', OPUS, 0, 1))
        floor = (len(prompt.encode()) * 4 + DEFAULTS.llm_runtime.max_tokens['brief'] * 20) / 1e6
        self.assertGreaterEqual(row.usd, floor)
        self.assertAlmostEqual(res.usd, row.usd)

    def test_connection_error_books_an_estimate(self):
        self.sdk.replies.append(anthropic.APIConnectionError(
            request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x')))
        self.client.generate('breaking_confirm', Verdict, 'p', system='s')
        row, = self.usage_rows()
        self.assertEqual(row.estimated_calls, 1)
        self.assertGreater(row.usd, 0)

    def test_estimates_keep_the_cap_binding(self):
        settings = save_overrides(self.db, {'llm': {'daily_usd_caps': {'brief': 0.5}}})
        client = claude.ClaudeClient(self.db, settings, sdk=self.sdk)
        self.sdk.replies.extend([_timeout(), _timeout()])
        client.generate('brief', Verdict, 'p', system='s')
        client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(client.generate('brief', Verdict, 'p', system='s').outcome,
                         Outcome.OVER_BUDGET)
        self.assertEqual(len(self.sdk.named('create')), 2)

    def test_an_account_without_credits_is_named(self):
        too_low = 'Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing.'
        for error in (_http_error(anthropic.BadRequestError, 400, 'invalid_request_error', message=too_low),
                      _http_error(anthropic.APIStatusError, 402, 'billing_error')):
            with self.subTest(error.status_code):
                self.sdk.replies.append(error)
                res = self.client.generate('brief', Verdict, 'p', system='s')
                self.assertEqual(res.outcome, Outcome.FAILED)
                self.assertIn('no API credits', res.error)

    def test_status_errors_book_nothing(self):
        self.sdk.replies.append(_http_error(anthropic.BadRequestError, 400, 'invalid_request_error'))
        self.client.generate('brief', Verdict, 'p', system='s')
        self.assertEqual(self.usage_rows(), [])

    def test_batch_create_timeout_adopts_the_batch_the_server_made(self):
        now = utcnow()
        insert_new(self.db, [LlmBatch(batch_id='known', purpose='annotate', model=HAIKU,
                                      custom_ids=[encode_custom_id('x:0')], submitted_at=now)])
        self.sdk.batch_replies.append(_timeout())
        self.sdk.list_replies.append(_Listing([
            _listed('known', created_at=now, processing=2),
            _listed('other_size', created_at=now, processing=5),
            _listed('msgbatch_9', created_at=now, processing=2),
            _listed('too_old', created_at=now - timedelta(hours=2), processing=2)]))
        sub = self.client.submit_annotations([_item('x:1'), _item('x:2')])
        self.assertEqual((sub.outcome, sub.batch_id, sub.item_ids), (Outcome.OK, 'msgbatch_9',
                                                                     ('x:1', 'x:2')))
        rec = get(self.db, LlmBatch, batch_id='msgbatch_9')
        self.assertEqual([decode_custom_id(c) for c in rec.custom_ids], ['x:1', 'x:2'])
        self.assertIsNotNone(rec.usage_booked_at)
        row, = self.usage_rows()
        self.assertEqual((row.purpose, row.estimated_calls), ('annotate', 2))
        self.assertEqual(self.client.in_flight(), {'x:0', 'x:1', 'x:2'})

    def test_batch_create_timeout_keeps_the_items_while_the_server_may_still_make_the_batch(self):
        self.sdk.batch_replies.append(_timeout())
        self.sdk.list_replies.append(_Listing([]))
        with mock.patch.object(claude.quota, 'record_estimate', wraps=claude.quota.record_estimate) as booked:
            sub = self.client.submit_annotations([_item('x:1')])
        self.assertTrue(booked.call_args.kwargs['batch'])
        self.assertEqual((sub.outcome, sub.batch_id, sub.in_flight), (Outcome.FAILED, None, ('x:1',)))
        self.assertEqual(self.usage_rows()[0].estimated_calls, 1)
        self.sdk.list_replies.append(_Listing([
            _listed('seconds_later', created_at=utcnow() + timedelta(seconds=5), processing=1)]))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual([r.batch_id for r in find(self.db, LlmBatch, {})], ['seconds_later'])
        self.assertEqual(self.client.in_flight(), {'x:1'})

    def test_a_batch_that_appears_late_is_not_taken_for_the_next_lost_submission(self):
        self.sdk.batch_replies.append(_timeout())
        self.sdk.list_replies.append(_Listing([]))
        self.client.submit_annotations([_item('x:1'), _item('x:2')])
        self.sdk.batch_replies.append(_timeout())
        self.sdk.list_replies.append(_Listing([
            _listed('of_the_first', created_at=utcnow() + timedelta(seconds=1), processing=2)]))
        sub = self.client.submit_annotations([_item('x:3'), _item('x:4')])
        self.assertEqual((sub.outcome, sub.batch_id), (Outcome.FAILED, None))
        self.assertEqual(self.client.in_flight(), {'x:1', 'x:2', 'x:3', 'x:4'})

    def test_a_server_error_on_a_batch_create_keeps_the_items_and_books_what_the_batch_used(self):
        for error, text in ((_http_error(anthropic.InternalServerError, 500, 'api_error'), '500 api_error'),
                            (_http_error(anthropic.GatewayTimeoutError, 504, 'timeout_error'), '504 timeout_error')):
            with self.subTest(text):
                self.db.intel_llm_batch.delete_many({})
                self.sdk.batch_replies.append(error)
                self.sdk.list_replies.append(_timeout())
                sub = self.client.submit_annotations([_item('x:1')])
                self.assertEqual((sub.outcome, sub.in_flight, sub.error, self.usage_rows()),
                                 (Outcome.FAILED, ('x:1',), text, []))
                self.sdk.list_replies.append(_Listing([_listed('msgbatch_9', created_at=utcnow(), processing=1)]))
                self.client.collect_annotations()
                rec, = find(self.db, LlmBatch, {})
                self.assertEqual((rec.batch_id, rec.usage_booked_at), ('msgbatch_9', None))

    def test_batch_create_timeout_with_an_unreadable_list_keeps_the_items_until_it_is_readable(self):
        self.sdk.batch_replies.append(_timeout())
        self.sdk.list_replies.append(_timeout())
        sub = self.client.submit_annotations([_item('x:1')])
        self.assertEqual((sub.outcome, sub.batch_id, sub.in_flight), (Outcome.FAILED, None, ('x:1',)))
        self.assertEqual(self.usage_rows()[0].estimated_calls, 1)
        self.assertEqual(self.client.in_flight(), {'x:1'})
        self.sdk.list_replies.append(_timeout())
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual(self.client.in_flight(), {'x:1'})
        self.sdk.list_replies.append(_Listing([_listed('msgbatch_9', created_at=utcnow(), processing=1)]))
        self.assertEqual(self.client.collect_annotations(), [])
        rec, = find(self.db, LlmBatch, {})
        self.assertEqual((rec.batch_id, rec.status, rec.custom_ids),
                         ('msgbatch_9', 'in_progress', [encode_custom_id('x:1')]))
        self.assertIsNotNone(rec.usage_booked_at)

    def test_a_batch_whose_record_was_lost_is_not_taken_for_a_later_one(self):
        self.sdk.batch_replies.append(SimpleNamespace(id='msgbatch_first'))
        with mock.patch.object(claude, 'insert_new', side_effect=self.insert_only_submissions), \
                self.assertRaises(RuntimeError):
            self.client.submit_annotations([_item('x:1'), _item('x:2')])
        self.assertEqual(self.client.in_flight(), {'x:1', 'x:2'})
        self.sdk.batch_replies.append(_timeout())
        self.sdk.list_replies.append(_Listing([_listed('msgbatch_first', created_at=utcnow(),
                                                                   processing=2)]))
        sub = self.client.submit_annotations([_item('x:3'), _item('x:4')])
        self.assertEqual((sub.outcome, sub.batch_id), (Outcome.FAILED, None))
        self.assertEqual(self.client.in_flight(), {'x:1', 'x:2', 'x:3', 'x:4'})
        self.assertEqual({r.status for r in find(self.db, LlmBatch, {})}, {'submitting'})

    @staticmethod
    def insert_only_submissions(db, objs):
        if objs[0].status != 'submitting':
            raise RuntimeError('mongo down')
        return insert_new(db, objs)

    def test_a_batch_whose_record_was_lost_is_found_again(self):
        self.sdk.batch_replies.append(SimpleNamespace(id='msgbatch_first'))
        with mock.patch.object(claude, 'insert_new', side_effect=self.insert_only_submissions), \
                self.assertRaises(RuntimeError):
            self.client.submit_annotations([_item('x:1'), _item('x:2')])
        self.sdk.list_replies.append(_Listing([
            _listed('much_later', created_at=utcnow() + timedelta(hours=1), processing=2),
            _listed('msgbatch_first', created_at=utcnow(), processing=2)]))
        self.assertEqual(self.client.collect_annotations(), [])
        rec, = find(self.db, LlmBatch, {})
        self.assertEqual((rec.batch_id, rec.usage_booked_at), ('msgbatch_first', None))
        self.assertEqual(self.client.in_flight(), {'x:1', 'x:2'})

    def lost(self, *ids, age=timedelta(0), booked=None):
        insert_new(self.db, [LlmBatch(batch_id=f'submit:{ids[0]}', purpose='annotate', model=HAIKU,
                                      custom_ids=[encode_custom_id(i) for i in ids], status='submitting',
                                      submitted_at=utcnow() - age, usage_booked_at=booked)])

    def test_a_lost_submission_is_found_behind_many_newer_batches(self):
        self.lost('x:1', age=timedelta(hours=5))
        now = utcnow()
        newer = [_listed(f'newer_{i}', created_at=now - timedelta(minutes=10 * i), processing=1) for i in range(25)]
        self.sdk.list_replies.append(_Listing([
            *newer, _listed('msgbatch_9', created_at=now - timedelta(hours=5), processing=1)]))
        self.sdk.retrieve_replies.append(_batch('in_progress', 'msgbatch_9'))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual([r.batch_id for r in find(self.db, LlmBatch, {})], ['msgbatch_9'])

    def test_two_batches_that_fit_a_lost_submission_leave_it_unresolved(self):
        self.lost('x:1')
        self.sdk.list_replies.append(_Listing([_listed('a', created_at=utcnow(), processing=1),
                                                           _listed('b', created_at=utcnow(), processing=1)]))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual([r.status for r in find(self.db, LlmBatch, {})], ['submitting'])

    def test_a_lost_submission_no_batch_fits_releases_its_items_once_none_can_appear(self):
        last_moment = timedelta(seconds=DEFAULTS.llm_runtime.request_timeout_s) + claude.BATCH_CLOCK_SKEW
        self.lost('x:1', age=last_moment - timedelta(seconds=30))
        self.lost('x:2', age=last_moment + timedelta(seconds=1))
        self.sdk.list_replies.append(_Listing([_listed('other', created_at=utcnow(), processing=3)]))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual(self.client.in_flight(), {'x:1'})

    def test_an_unexpected_error_on_lost_submissions_does_not_stop_the_collect_run(self):
        self.lost('x:1')
        insert_new(self.db, [LlmBatch(batch_id='msgbatch_1', purpose='annotate', model=HAIKU,
                                      custom_ids=[encode_custom_id('x:2')], submitted_at=utcnow() - timedelta(hours=1))])
        self.sdk.list_replies.append(RuntimeError('boom'))
        self.sdk.retrieve_replies.append(_batch('ended', 'msgbatch_1'))
        self.sdk.results_replies.append([_entry('x:2', {'type': 'succeeded', 'message': _msg(json.dumps(ANN))})])
        with self.assertLogs(claude.log, 'ERROR'):
            got, = self.client.collect_annotations()
        self.assertEqual((got.batch_id, [r.item_id for r in got.results]), ('msgbatch_1', ['x:2']))
        self.assertEqual(self.client.in_flight(), {'x:1', 'x:2'})

    def test_a_submission_whose_fate_cannot_be_learned_in_time_is_reported(self):
        last_moment = timedelta(seconds=DEFAULTS.llm_runtime.request_timeout_s) + claude.BATCH_CLOCK_SKEW
        self.lost('x:1', age=last_moment + timedelta(seconds=1))
        self.lost('x:2', age=last_moment - timedelta(seconds=30))
        for failure, text in ((_timeout(), 'APITimeoutError'), (RuntimeError('boom'), 'boom')):
            with self.subTest(text), self.assertLogs(claude.log, 'WARNING'):
                self.sdk.list_replies.append(failure)
                got, = self.client.collect_annotations()
                self.assertEqual((got.batch_id, got.status, got.results), ('submit:x:1', 'unsettled', ()))
                self.assertIn(text, got.error)
                self.assertEqual(self.client.in_flight(), {'x:1', 'x:2'})

    def test_an_unsettled_submission_is_reported_when_the_api_is_overloaded_for_every_call(self):
        two_hours_ago = utcnow() - timedelta(hours=2)
        insert_new(self.db, [LlmBatch(batch_id='msgbatch_1', purpose='annotate', model=HAIKU,
                                      custom_ids=[encode_custom_id('x:2')], submitted_at=two_hours_ago)])
        self.lost('x:1', age=timedelta(hours=1))
        overloaded = _http_error(anthropic.OverloadedError, 529, 'overloaded_error')
        self.sdk.list_replies.append(overloaded)
        self.sdk.retrieve_replies.append(overloaded)
        got, = self.client.collect_annotations()
        self.assertEqual((got.batch_id, got.status), ('submit:x:1', 'unsettled'))

    def test_a_submission_unresolved_for_too_long_is_given_up(self):
        self.lost('x:1', age=timedelta(hours=DEFAULTS.llm_runtime.batch_give_up_hours, minutes=1))
        self.sdk.list_replies.append(_timeout())
        got, = self.client.collect_annotations()
        self.assertEqual((got.status, [r.item_id for r in got.results]), ('failed', ['x:1']))
        self.assertEqual(self.client.in_flight(), set())

    def test_a_refused_batch_create_leaves_no_record(self):
        for refusal, outcome in ((_http_error(anthropic.BadRequestError, 400, 'invalid_request_error'), Outcome.FAILED),
                                 (_http_error(anthropic.OverloadedError, 529, 'overloaded_error'),
                                  Outcome.RATE_LIMITED)):
            with self.subTest(refusal.status_code):
                self.sdk.batch_replies.append(refusal)
                sub = self.client.submit_annotations([_item('x:1')])
                self.assertEqual((sub.outcome, sub.in_flight, find(self.db, LlmBatch, {})), (outcome, (), []))


class SubmitTest(ClaudeTestCase):
    def test_submit_request_shape(self):
        self.sdk.batch_replies.append(SimpleNamespace(id='msgbatch_1'))
        items = [_item('x:1'), _item('rss:' + 'a' * 40), _item('x:1')]
        sub = self.client.submit_annotations(items)
        self.assertEqual(sub.outcome, Outcome.OK)
        self.assertEqual(sub.batch_id, 'msgbatch_1')
        self.assertEqual(sub.item_ids, ('x:1', 'rss:' + 'a' * 40))
        (_, _, kw), = self.sdk.named('batch_create')
        requests = kw['requests']
        self.assertEqual([decode_custom_id(r['custom_id']) for r in requests], list(sub.item_ids))
        params = requests[0]['params']
        self.assertEqual(params['model'], HAIKU)
        self.assertEqual(params['max_tokens'], 2048)
        self.assertEqual(params['output_config']['effort'], 'low')
        self.assertEqual(params['output_config']['format']['schema'], transform_schema(AnnotationOut))
        self.assertEqual(params['system'], [{'type': 'text', 'text': prompts.ANNOTATE_SYSTEM,
                                             'cache_control': {'type': 'ephemeral'}}])
        self.assertEqual(params['messages'][0]['content'], prompts.annotate_user(items[0]))
        for forbidden in ('fallbacks', 'betas', 'thinking', 'stream'):
            self.assertNotIn(forbidden, params)
        # the cached prefix is byte-identical across requests
        self.assertEqual(json.dumps(requests[0]['params']['system']),
                         json.dumps(requests[1]['params']['system']))
        rec = get(self.db, LlmBatch, batch_id='msgbatch_1')
        self.assertEqual((rec.purpose, rec.model, rec.status), ('annotate', HAIKU, 'in_progress'))
        self.assertEqual(rec.custom_ids, [r['custom_id'] for r in requests])
        self.assertEqual(self.client.in_flight(), set(sub.item_ids))

    def test_submit_skips_in_flight(self):
        self.sdk.batch_replies.extend([SimpleNamespace(id='b1'), SimpleNamespace(id='b2')])
        self.client.submit_annotations([_item('x:1')])
        sub = self.client.submit_annotations([_item('x:1'), _item('x:2')])
        self.assertEqual(sub.in_flight, ('x:1',))
        self.assertEqual(sub.item_ids, ('x:2',))
        again = self.client.submit_annotations([_item('x:2')])
        self.assertEqual((again.outcome, again.batch_id, again.in_flight), (Outcome.OK, None, ('x:2',)))
        self.assertEqual(len(self.sdk.named('batch_create')), 2)

    def test_in_flight_since_the_oldest_open_batch(self):
        self.assertIsNone(self.client.in_flight_since())
        now = utcnow().replace(microsecond=0)
        for batch_id, hours, status in (('new', 1, 'in_progress'), ('old', 5, 'in_progress'), ('done', 9, 'collected')):
            insert_new(self.db, [LlmBatch(batch_id=batch_id, purpose='annotate', model=HAIKU, status=status,
                                          custom_ids=[encode_custom_id(f'x:{hours}')],
                                          submitted_at=now - timedelta(hours=hours))])
        self.assertEqual(self.client.in_flight_since(), now - timedelta(hours=5))

    def test_submit_long_id_failed(self):
        long_id = 'x:' + '9' * 60
        sub = self.client.submit_annotations([_item(long_id)])
        self.assertEqual(sub.outcome, Outcome.OK)
        self.assertIsNone(sub.batch_id)
        self.assertEqual([(f.item_id, f.outcome) for f in sub.failed], [(long_id, Outcome.FAILED)])
        self.assertEqual(self.sdk.calls, [])

    def test_submit_over_budget(self):
        settings = save_overrides(self.db, {'llm': {'daily_usd_caps': {'annotate': 0}}})
        client = claude.ClaudeClient(self.db, settings, sdk=self.sdk)
        sub = client.submit_annotations([_item('x:1')])
        self.assertEqual(sub.outcome, Outcome.OVER_BUDGET)
        self.assertEqual(sub.error, 'daily cap 0.0 USD reached')
        self.assertEqual(self.sdk.calls, [])

    def test_all_in_flight_while_over_budget_is_ok(self):
        insert_new(self.db, [LlmBatch(batch_id='open', purpose='annotate', model=HAIKU,
                                      custom_ids=[encode_custom_id('x:1')], submitted_at=utcnow())])
        settings = save_overrides(self.db, {'llm': {'daily_usd_caps': {'annotate': 0}}})
        client = claude.ClaudeClient(self.db, settings, sdk=self.sdk)
        sub = client.submit_annotations([_item('x:1'), _item('x:' + '9' * 60)])
        self.assertEqual((sub.outcome, sub.batch_id, sub.in_flight), (Outcome.OK, None, ('x:1',)))
        self.assertEqual([f.outcome for f in sub.failed], [Outcome.FAILED])
        self.assertEqual(client.submit_annotations([_item('x:2')]).outcome, Outcome.OVER_BUDGET)
        self.assertEqual(self.sdk.calls, [])

    def test_submit_rate_limited(self):
        self.sdk.batch_replies.append(_http_error(anthropic.RateLimitError, 429, 'rate_limit_error'))
        sub = self.client.submit_annotations([_item('x:1')])
        self.assertEqual(sub.outcome, Outcome.RATE_LIMITED)
        self.assertEqual(find(self.db, LlmBatch, {}), [])
        self.assertEqual(self.client.submit_annotations([_item('x:1')]).outcome, Outcome.RATE_LIMITED)
        self.assertEqual(len(self.sdk.calls), 1)


class SubmitLogTest(ClaudeTestCase):
    def test_nothing_is_sent_when_the_submission_cannot_be_recorded(self):
        with mock.patch.object(claude, 'insert_new', side_effect=RuntimeError('mongo down')), \
                self.assertRaises(RuntimeError):
            self.client.submit_annotations([_item('x:1')])
        self.assertEqual(self.sdk.named('batch_create'), [])


class CollectTest(ClaudeTestCase):
    def _open(self, ids, age=timedelta(minutes=10), batch_id='msgbatch_1', status='in_progress',
              ended_age=None):
        now = utcnow()
        insert_new(self.db, [LlmBatch(batch_id=batch_id, purpose='annotate', model=HAIKU,
                                      custom_ids=[encode_custom_id(i) for i in ids],
                                      submitted_at=now - age, status=status,
                                      ended_at=None if ended_age is None else now - ended_age)])

    def test_collect_maps_by_custom_id(self):
        ids = ['x:ok', 'x:refused', 'x:cut', 'x:err', 'x:busy', 'x:exp', 'x:cancel', 'x:missing',
               'x:badjson']
        self._open(ids)
        self.sdk.retrieve_replies.append(_batch('ended'))
        entries = [
            _entry('x:ok', {'type': 'succeeded', 'message': _msg(json.dumps(ANN))}),
            _entry('x:refused', {'type': 'succeeded', 'message': _msg('no', stop='refusal')}),
            _entry('x:cut', {'type': 'succeeded', 'message': _msg('{"lang"', stop='max_tokens')}),
            _entry('x:err', {'type': 'errored', 'error': {'type': 'error', 'error': {
                'type': 'invalid_request_error', 'message': 'bad'}}}),
            _entry('x:busy', {'type': 'errored', 'error': {'type': 'error', 'error': {
                'type': 'overloaded_error', 'message': 'busy'}}}),
            _entry('x:exp', {'type': 'expired'}),
            _entry('x:cancel', {'type': 'canceled'}),
            _entry('x:badjson', {'type': 'succeeded', 'message': _msg('{"lang": "en"}')}),
        ]
        random.Random(7).shuffle(entries)
        self.sdk.results_replies.append(iter(entries))
        collected, = self.client.collect_annotations()
        self.assertEqual(collected.status, 'ended')
        by_id = {r.item_id: r for r in collected.results}
        self.assertEqual(list(by_id), ids)
        self.assertEqual({k: v.outcome for k, v in by_id.items()}, {
            'x:ok': Outcome.OK, 'x:refused': Outcome.REFUSED, 'x:cut': Outcome.TRUNCATED,
            'x:err': Outcome.FAILED, 'x:busy': Outcome.RATE_LIMITED, 'x:exp': Outcome.FAILED,
            'x:cancel': Outcome.FAILED, 'x:missing': Outcome.FAILED, 'x:badjson': Outcome.FAILED})
        ann = by_id['x:ok'].annotation
        self.assertEqual((ann.summary_zh, ann.model, ann.tickers[0].symbol),
                         ('英伟达上调指引。', HAIKU, 'NVDA'))
        self.assertIsNone(by_id['x:refused'].annotation)
        self.assertEqual(by_id['x:exp'].error, 'expired')
        rec = get(self.db, LlmBatch, batch_id='msgbatch_1')
        self.assertEqual(rec.status, 'ended')                   # delivered, not yet acked
        self.assertIsNotNone(rec.usage_booked_at)
        self.assertEqual(rec.ended_at, datetime(2026, 12, 13, 15, 0))
        row, = self.usage_rows()
        self.assertEqual((row.purpose, row.calls, row.input_tokens), ('annotate', 4, 400))
        self.assertAlmostEqual(row.usd, 4 * (100 * 0.1 + 50 * 0.5) / 1e6 * 0.5)
        self.assertEqual(self.client.in_flight(), set(ids))      # until the caller acks

        # Caller crashed before saving: the next run re-reads the same results, books nothing.
        self.sdk.results_replies.append(iter(entries))
        again, = self.client.collect_annotations()
        self.assertEqual({r.item_id: r.outcome for r in again.results},
                         {k: v.outcome for k, v in by_id.items()})
        self.assertEqual(self.usage_rows()[0].calls, 4)

        self.assertTrue(self.client.ack('msgbatch_1'))
        rec = get(self.db, LlmBatch, batch_id='msgbatch_1')
        self.assertEqual(rec.status, 'collected')
        self.assertIsNotNone(rec.collected_at)
        self.assertEqual(self.client.in_flight(), set())
        self.assertEqual(self.client.collect_annotations(), [])     # nothing left
        self.assertFalse(self.client.ack('msgbatch_1'))             # already acked
        self.assertFalse(self.client.ack('no_such_batch'))

    def test_batch_stop_reason_wins_and_thinking_block_skipped(self):
        self._open(['x:ref', 'x:cut', 'x:think'], status='ended')
        valid = json.dumps(ANN)
        self.sdk.results_replies.append(iter([
            _entry('x:ref', {'type': 'succeeded', 'message': _msg(valid, stop='refusal')}),
            _entry('x:cut', {'type': 'succeeded', 'message': _msg(valid, stop='max_tokens')}),
            _entry('x:think', {'type': 'succeeded', 'message': _msg(
                [THINKING, {'type': 'text', 'text': valid}])})]))
        collected, = self.client.collect_annotations()
        by_id = {r.item_id: r for r in collected.results}
        self.assertEqual((by_id['x:ref'].outcome, by_id['x:ref'].annotation),
                         (Outcome.REFUSED, None))
        self.assertEqual((by_id['x:cut'].outcome, by_id['x:cut'].annotation),
                         (Outcome.TRUNCATED, None))
        self.assertEqual(by_id['x:think'].outcome, Outcome.OK)
        self.assertEqual(by_id['x:think'].annotation.tickers[0].symbol, 'NVDA')

    def test_collect_skips_young_and_running(self):
        self._open(['x:1'], age=timedelta(minutes=1), batch_id='young')
        self._open(['x:2'], age=timedelta(minutes=10), batch_id='running')
        self.sdk.retrieve_replies.append(_batch('in_progress', 'running'))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual([c[1] for c in self.sdk.named('retrieve')], [('running',)])
        self.assertEqual(self.client.in_flight(), {'x:1', 'x:2'})

    def test_collect_gives_up_after_hours(self):
        self._open(['x:1', 'x:2'], age=timedelta(hours=31))
        self.sdk.retrieve_replies.append(_batch('canceling'))
        failed, = self.client.collect_annotations()
        self.assertEqual(failed.status, 'failed')
        self.assertEqual([(r.item_id, r.outcome) for r in failed.results],
                         [('x:1', Outcome.FAILED), ('x:2', Outcome.FAILED)])
        self.assertEqual(get(self.db, LlmBatch, batch_id='msgbatch_1').status, 'failed')
        self.assertEqual(self.client.in_flight(), set())

    def test_collect_not_found_gives_up(self):
        self._open(['x:1'])
        self.sdk.retrieve_replies.append(_http_error(anthropic.NotFoundError, 404, 'not_found_error'))
        failed, = self.client.collect_annotations()
        self.assertEqual(failed.status, 'failed')

    def test_a_batch_that_is_not_ready_or_is_given_up_does_not_hold_up_the_later_ones(self):
        limit = timedelta(hours=DEFAULTS.llm_runtime.batch_give_up_hours)
        minute = timedelta(minutes=1)
        down = _http_error(anthropic.InternalServerError, 500, 'api_error')
        unknown = _http_error(anthropic.NotFoundError, 404, 'not_found_error')
        results_limit = timedelta(hours=DEFAULTS.llm_runtime.batch_results_give_up_hours)
        running = _batch('in_progress', 'first')
        cases = {'lost': ({'status': 'submitting', 'age': limit - minute}, 'list', _timeout(), 'unsettled'),
                 'lost for too long': ({'status': 'submitting', 'age': limit + minute}, 'list', _timeout(), 'failed'),
                 'young': ({'age': minute}, None, None, None),
                 'running': ({'age': limit - minute}, 'retrieve', running, None),
                 'running for too long': ({'age': limit + minute}, 'retrieve', running, 'failed'),
                 'unreadable': ({'age': limit - minute}, 'retrieve', down, None),
                 'unreadable for too long': ({'age': limit + minute}, 'retrieve', down, 'failed'),
                 'not found': ({'age': limit - minute}, 'retrieve', unknown, 'failed'),
                 'unreadable results': ({'status': 'ended', 'ended_age': minute}, 'results', down, None),
                 'unreadable results for too long': ({'status': 'ended', 'ended_age': results_limit + minute},
                                                     'results', down, 'failed')}
        for name, (batch, call, reply, first) in cases.items():
            with self.subTest(name):
                self.db.intel_llm_batch.delete_many({})
                self.sdk = StubSdk()
                self.client = claude.ClaudeClient(self.db, DEFAULTS, sdk=self.sdk)
                self._open(['x:1'], batch_id='first', **batch)
                self._open(['x:2'], batch_id='last', status='ended', age=timedelta(seconds=30))
                if call:
                    getattr(self.sdk, f'{call}_replies').append(reply)
                self.sdk.results_replies.append([])
                got = self.client.collect_annotations()
                self.assertEqual([(b.batch_id, b.status) for b in got],
                                 [*([('first', first)] if first else []), ('last', 'ended')])

    def test_collect_rate_limited_stops_run(self):
        self._open(['x:1'], batch_id='b1', age=timedelta(minutes=20))
        self._open(['x:2'], batch_id='b2')
        self.sdk.retrieve_replies.append(_http_error(anthropic.RateLimitError, 429, 'rate_limit_error'))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual(len(self.sdk.calls), 1)
        self.assertIn('429', get(self.db, LlmBatch, batch_id='b1').last_error)

    def test_collect_resumes_from_ended(self):
        self._open(['x:ok'], status='ended', age=timedelta(minutes=1))
        self.sdk.results_replies.append(_http_error(anthropic.InternalServerError, 500, 'api_error'))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual(get(self.db, LlmBatch, batch_id='msgbatch_1').status, 'ended')
        self.sdk.results_replies.append(iter([
            _entry('x:ok', {'type': 'succeeded', 'message': _msg(json.dumps(ANN))})]))
        collected, = self.client.collect_annotations()
        self.assertEqual(collected.results[0].outcome, Outcome.OK)
        self.assertEqual(self.sdk.named('retrieve'), [])                # already known ended


    def test_failing_results_do_not_block_newer_batches(self):
        self._open(['x:a'], batch_id='old', status='ended', age=timedelta(minutes=30))
        self._open(['x:b'], batch_id='mid', status='ended', age=timedelta(minutes=20))
        self._open(['x:ok'], batch_id='new', status='ended', age=timedelta(minutes=10))
        self.sdk.results_replies.extend([
            _http_error(anthropic.NotFoundError, 404, 'not_found_error'),
            _http_error(anthropic.InternalServerError, 500, 'api_error'),
            iter([_entry('x:ok', {'type': 'succeeded', 'message': _msg(json.dumps(ANN))})])])
        collected = self.client.collect_annotations()
        self.assertEqual([c.batch_id for c in collected], ['new'])
        self.assertIn('404', get(self.db, LlmBatch, batch_id='old').last_error)
        self.assertEqual(get(self.db, LlmBatch, batch_id='mid').status, 'ended')

    def test_rate_limited_results_stop_run(self):
        self._open(['x:a'], batch_id='old', status='ended', age=timedelta(minutes=30))
        self._open(['x:ok'], batch_id='new', status='ended', age=timedelta(minutes=10))
        self.sdk.results_replies.append(
            _http_error(anthropic.RateLimitError, 429, 'rate_limit_error'))
        self.assertEqual(self.client.collect_annotations(), [])
        self.assertEqual(len(self.sdk.calls), 1)


    def test_results_give_up_counts_from_ended_at(self):
        self._open(['x:a'], batch_id='late', status='ended', age=timedelta(hours=40),
                   ended_age=timedelta(hours=1))
        self._open(['x:b'], batch_id='stale', status='ended', age=timedelta(hours=80),
                   ended_age=timedelta(hours=73))
        self.sdk.results_replies.extend([
            _http_error(anthropic.InternalServerError, 500, 'api_error'),
            _http_error(anthropic.InternalServerError, 500, 'api_error')])
        failed, = self.client.collect_annotations()
        self.assertEqual((failed.batch_id, failed.status), ('stale', 'failed'))
        self.assertEqual(get(self.db, LlmBatch, batch_id='late').status, 'ended')


    def test_just_ended_but_results_fail_stays_ended(self):
        self._open(['x:a'], age=timedelta(hours=40))          # long queue, ended just now
        just_now = utcnow().replace(microsecond=0)
        self.sdk.retrieve_replies.append(_batch('ended', ended_at=just_now))
        self.sdk.results_replies.append(_http_error(anthropic.InternalServerError, 500, 'api_error'))
        self.assertEqual(self.client.collect_annotations(), [])
        rec = get(self.db, LlmBatch, batch_id='msgbatch_1')
        self.assertEqual((rec.status, rec.ended_at), ('ended', just_now))


    def test_transient_item_errors_are_retryable(self):
        self._open(['x:5xx', 'x:504', 'x:bad'], status='ended')
        err = lambda kind: {'type': 'errored', 'error': {'type': 'error', 'error': {
            'type': kind, 'message': 'x'}}}
        self.sdk.results_replies.append(iter([
            _entry('x:5xx', err('api_error')), _entry('x:504', err('timeout_error')),
            _entry('x:bad', err('invalid_request_error'))]))
        collected, = self.client.collect_annotations()
        self.assertEqual([r.outcome for r in collected.results],
                         [Outcome.RATE_LIMITED, Outcome.RATE_LIMITED, Outcome.FAILED])


    def test_one_batch_crashing_does_not_drop_others(self):
        self._open(['x:a'], batch_id='first', status='ended', age=timedelta(minutes=30))
        self._open(['x:ok'], batch_id='second', status='ended', age=timedelta(minutes=10))
        ok = lambda item_id: iter([
            _entry(item_id, {'type': 'succeeded', 'message': _msg(json.dumps(ANN))})])
        self.sdk.results_replies.extend([ok('x:a'), ok('x:ok')])
        real_record, calls = claude.quota.record, []

        def flaky_record(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError('mongo hiccup')
            return real_record(*args, **kwargs)

        with mock.patch.object(claude.quota, 'record', side_effect=flaky_record):
            collected = self.client.collect_annotations()
        self.assertEqual([c.batch_id for c in collected], ['second'])
        first = get(self.db, LlmBatch, batch_id='first')
        self.assertEqual((first.status, first.usage_booked_at), ('ended', None))
        self.assertIn('mongo hiccup', first.last_error)
        # next run delivers the first batch and books it once
        self.sdk.results_replies.extend([ok('x:a'), ok('x:ok')])
        self.assertEqual(len(self.client.collect_annotations()), 2)
        self.assertEqual(sum(r.calls for r in self.usage_rows()), 2)


class MessageTypeTest(unittest.TestCase):
    def test_batch_messages_are_plain_messages(self):
        entry = _entry('x:1', {'type': 'succeeded', 'message': _msg('{}')})
        self.assertIsInstance(entry.result.message, Message)


if __name__ == '__main__':
    unittest.main()
