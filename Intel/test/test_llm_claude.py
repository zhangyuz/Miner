from __future__ import annotations

import base64
import json
import os
import unittest
from unittest import mock

import anthropic
import httpx2
from anthropic import transform_schema
from anthropic.types.beta import BetaMessage
from pydantic import BaseModel

from intel.config import DEFAULTS
from intel.contracts import LlmUsage
from intel.llm import claude
from intel.llm.base import Outcome, Picture
from intel.llm.patient import PatientClient
from intel.store import find

from _clock import Clock
from _intel_testdb import IntelDbTestCase

OPUS, HAIKU, FALLBACK = 'claude-opus-5-6', 'claude-haiku-5-5', 'claude-opus-4-8'
OK, FAILED, RATE_LIMITED, NO_ANSWER = Outcome.OK, Outcome.FAILED, Outcome.RATE_LIMITED, Outcome.NO_ANSWER


class Verdict(BaseModel):
    new_event: bool
    reason: str


VERDICT = '{"new_event": true, "reason": "first report"}'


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


def http_error(cls, status: int, kind: str, text='x', headers=None):
    response = httpx2.Response(status, headers=headers,
                               request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x'))
    return cls('error', response=response, body={'type': 'error', 'error': {'type': kind, 'message': text}})


TIMEOUT = anthropic.APITimeoutError(request=httpx2.Request('POST', 'https://api.anthropic.com/v1/x'))
TOO_MANY = http_error(anthropic.RateLimitError, 429, 'rate_limit_error', headers={'retry-after': '120'})
OVERLOADED = http_error(anthropic.OverloadedError, 529, 'overloaded_error')


class ClaudeTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.new_client()

    def new_client(self, monthly=100, **caps):
        limits = DEFAULTS.llm.daily_usd_caps.model_copy(update=caps)
        settings = DEFAULTS.model_copy(update={'llm': DEFAULTS.llm.model_copy(
            update={'daily_usd_caps': limits, 'monthly_usd_cap': monthly})})
        with mock.patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'test-not-a-key'}, clear=True), \
                mock.patch.object(claude.anthropic, 'Anthropic') as built:
            self.client = claude.ClaudeClient(self.db, settings)
        self.assertEqual(built.call_args.kwargs, {'max_retries': 0})
        self.create = built.return_value.beta.messages.create

    def generate(self, purpose='brief', prompt='p'):
        return self.client.generate(purpose, Verdict, prompt, system='SYS')

    def booked(self) -> list[LlmUsage]:
        return find(self.db, LlmUsage, {})


class GenerateTest(ClaudeTestCase):
    def test_an_answer_and_what_it_cost(self):
        self.create.return_value = reply(VERDICT, usage=tokens(1000, 200, read=3000))
        got = self.generate('theme_name', 'is this new?')
        self.assertEqual((got.outcome, got.value), (OK, Verdict(new_event=True, reason='first report')))
        sent = self.create.call_args.kwargs
        self.assertEqual((sent['model'], sent['fallbacks'], sent['betas'], sent['messages']),
                         (OPUS, 'default', [claude.FALLBACK_BETA], [{'role': 'user', 'content': [{'type': 'text', 'text': 'is this new?'}]}]))
        self.assertEqual(sent['system'], [{'type': 'text', 'text': 'SYS', 'cache_control': {'type': 'ephemeral'}}])
        self.assertEqual(sent['output_config'], {'effort': 'medium', 'format': {'type': 'json_schema',
                                                                                'schema': transform_schema(Verdict)}})
        row, = self.booked()
        self.assertEqual((row.purpose, row.model, row.calls, row.input_tokens, row.cache_read_tokens),
                         ('theme_name', OPUS, 1, 1000, 3000))
        self.assertAlmostEqual(row.usd, (1000 * 4 + 200 * 20 + 3000 * 0.2) / 1e6)
        self.assertAlmostEqual(got.usd, row.usd)

    def test_pictures_come_before_the_text_and_are_estimated_by_their_number(self):
        self.create.side_effect = [reply(VERDICT), TIMEOUT]
        pictures = (Picture('image/png', b'one' * 100_000), Picture('image/jpeg', b'two'))
        got = [self.client.generate('annotate', Verdict, 'p', system='SYS', pictures=pictures) for _ in range(2)]
        *shown, text = self.create.call_args.kwargs['messages'][0]['content']
        self.assertEqual(text, {'type': 'text', 'text': 'p'})
        self.assertEqual([(p['type'], p['source']['type'], p['source']['media_type'], base64.b64decode(p['source']['data']))
                          for p in shown], [('image', 'base64', p.media_type, p.body) for p in pictures])
        least = 2 * claude.PICTURE_TOKENS * 0.1 / 1e6 + claude.MAX_TOKENS['annotate'] * 0.5 / 1e6
        self.assertTrue(least < got[1].usd < least + 5000 * 0.1 / 1e6, got[1].usd)

    def test_haiku_is_asked_without_a_fallback(self):
        self.create.return_value = reply(VERDICT)
        self.assertEqual(self.generate('day_summary', 'news').outcome, OK)
        sent = self.create.call_args.kwargs
        self.assertEqual((sent['model'], {'fallbacks', 'betas'} & set(sent)), (HAIKU, set()))

    def test_an_unusable_answer_is_paid_for_too(self):
        for n, (content, stop, outcome) in enumerate((('I cannot', 'refusal', Outcome.REFUSED),
                                                      ('{"new', 'max_tokens', Outcome.TRUNCATED),
                                                      ('{"reason": 1}', 'end_turn', FAILED)), 1):
            self.create.return_value = reply(content, stop)
            got = self.generate()
            self.assertEqual((got.outcome, got.value, self.booked()[0].calls), (outcome, None, n))

    def test_an_answer_that_did_not_end_by_itself_is_not_used(self):
        self.create.return_value = reply(VERDICT)
        self.create.return_value.stop_reason = 'schema_enforcement_failed'
        got = self.generate()
        self.assertEqual((got.outcome, got.value, got.error), (FAILED, None, 'stop_reason schema_enforcement_failed'))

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
        self.assertEqual((got.outcome, got.error), (NO_ANSWER, 'connection error: APITimeoutError'))
        self.assertGreaterEqual(got.usd, (len(prompt.encode()) * 4 + claude.MAX_TOKENS['brief'] * 20) / 1e6)
        self.assertEqual([(r.calls, r.estimated_calls, r.usd) for r in self.booked()], [(0, 1, got.usd)])
        self.generate()
        self.assertEqual((self.generate().outcome, self.create.call_count), (Outcome.OVER_BUDGET, 2))

    def test_a_reply_that_is_no_message_is_a_lost_answer(self):
        for reply_or_error, name in (('<html>gateway</html>', 'AttributeError'), (None, 'AttributeError'),
                                     (BetaMessage.model_construct(usage=None), 'AttributeError'),
                                     (json.JSONDecodeError('cut', '{', 1), 'JSONDecodeError')):
            self.create.side_effect = [reply_or_error]
            with self.assertLogs(claude.log, 'WARNING') as logged:
                got = self.generate()
            self.assertIn('Traceback', logged.output[0])
            self.assertEqual((got.outcome, got.error, got.answered), (NO_ANSWER, f'client error: {name}', False))
            self.assertGreater(got.usd, 0)
        self.assertEqual([(r.calls, r.estimated_calls) for r in self.booked()], [(0, 4)])

    def test_the_month_has_a_cap_for_all_purposes_together(self):
        self.new_client(monthly=0.002)
        self.create.side_effect = lambda **_: reply(VERDICT)
        got = [self.generate(purpose) for purpose in ('brief', 'theme_name', 'brief')]
        self.assertEqual([g.outcome for g in got], [OK, OK, Outcome.OVER_BUDGET])
        self.assertEqual(got[-1].error, 'monthly cap 0.002 USD reached')

    def test_a_refused_request_costs_nothing(self):
        credit = 'Your credit balance is too low to access the Anthropic API.'
        limit = 'You have reached your specified API usage limits. You will regain access on 2027-01-01 at 00:00 UTC.'
        for error, outcome, part in (
                (http_error(anthropic.BadRequestError, 400, 'invalid_request_error'), FAILED,
                 '400 invalid_request_error'),
                (http_error(anthropic.RequestTooLargeError, 413, 'request_too_large'), FAILED, '413'),
                (http_error(anthropic.UnprocessableEntityError, 422, 'invalid_request_error'), FAILED, '422'),
                (http_error(anthropic.BadRequestError, 400, 'invalid_request_error', credit), NO_ANSWER,
                 'no API credits'),
                (http_error(anthropic.BadRequestError, 400, 'invalid_request_error', limit), NO_ANSWER, 'Limits'),
                (http_error(anthropic.APIStatusError, 402, 'billing_error'), NO_ANSWER, 'no API credits'),
                (http_error(anthropic.AuthenticationError, 401, 'authentication_error'), NO_ANSWER, '401'),
                (http_error(anthropic.InternalServerError, 500, 'api_error'), NO_ANSWER, '500 api_error')):
            self.create.side_effect = error
            got = self.generate()
            self.assertEqual((got.outcome, self.booked()), (outcome, []))
            self.assertIn(part, got.error)

    def test_a_rate_limit_holds_back_every_request_to_the_model(self):
        self.create.side_effect = TOO_MANY
        got = [self.generate(), self.generate('theme_name')]
        self.assertEqual([g.outcome for g in got], [RATE_LIMITED] * 2)
        self.assertRegex(got[1].error, '^429 rate_limit_error; asked again after ')
        self.create.assert_called_once()

    def test_the_api_says_how_long_a_model_is_held_back(self):
        self.create.side_effect = TOO_MANY
        clock = Clock()
        with mock.patch.object(claude, 'utcnow', clock.now):
            for wait, calls in ((0, 1), (119, 1), (1, 2)):
                clock.sleep(wait)
                self.generate()
                self.assertEqual(self.create.call_count, calls, clock.passed)

    def test_a_mail_gets_its_answer_when_the_model_is_free_again(self):
        clock = Clock()
        with mock.patch.object(claude, 'utcnow', clock.now), mock.patch('intel.llm.patient.time', clock):
            self.client = PatientClient(self.client)
            self.create.side_effect = [OVERLOADED, OVERLOADED, reply(VERDICT)]
            self.assertEqual((self.generate().outcome, self.create.call_count), (OK, 3))
        self.assertLess(clock.passed, 150)

    def test_nothing_is_sent_without_a_key_or_a_budget_or_a_known_purpose(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.client = claude.ClaudeClient(self.db, DEFAULTS)
        self.assertEqual((self.client.available, self.generate().outcome), (False, Outcome.UNAVAILABLE))
        for caps in ({'brief': 0}, {'monthly': 0}):
            self.new_client(**caps)
            self.assertEqual(self.generate().outcome, Outcome.OVER_BUDGET)
        with self.assertRaises(ValueError):
            self.generate('gossip')
        self.create.assert_not_called()


if __name__ == '__main__':
    unittest.main()
