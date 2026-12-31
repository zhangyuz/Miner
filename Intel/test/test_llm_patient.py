from __future__ import annotations

import unittest
from unittest import mock

from intel.llm.base import Answer, LlmResult, Outcome
from intel.llm.patient import PATIENCE_S, PatientClient

from _clock import Clock


class Asked:
    available = True

    def __init__(self, *outcomes: Outcome):
        self.outcomes, self.requests = list(outcomes), []

    def generate(self, *args, **kwargs) -> LlmResult:
        self.requests.append((args, kwargs))
        return LlmResult(self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0], error='busy')


class PatientClientTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        patched = mock.patch('intel.llm.patient.time', self.clock)
        patched.start()
        self.addCleanup(patched.stop)

    def test_the_same_request_is_sent_until_the_model_has_time(self):
        model = Asked(Outcome.RATE_LIMITED, Outcome.RATE_LIMITED, Outcome.OK)
        got = PatientClient(model).generate('views', Answer, 'p', system='s', pictures=())
        self.assertEqual((got.outcome, model.requests), (Outcome.OK, [(('views', Answer, 'p'), {'system': 's', 'pictures': ()})] * 3))

    def test_all_requests_of_a_mail_share_the_time_to_wait(self):
        model = Asked(Outcome.RATE_LIMITED)
        client = PatientClient(model)
        got = client.generate('digest', Answer, 'p', system='s')
        self.assertEqual((got.outcome, got.error), (Outcome.RATE_LIMITED, 'busy'))
        self.assertEqual(self.clock.passed, PATIENCE_S)
        asked, waited = len(model.requests), self.clock.passed
        client.generate('views', Answer, 'p', system='s')
        self.assertEqual((len(model.requests), self.clock.passed), (asked + 1, waited))

    def test_waiting_helps_only_against_a_busy_model(self):
        for outcome in set(Outcome) - {Outcome.RATE_LIMITED}:
            model = Asked(outcome)
            self.assertEqual(PatientClient(model).generate('views', Answer, 'p', system='s').outcome, outcome)
            self.assertEqual((len(model.requests), self.clock.passed), (1, 0), outcome)

    def test_it_is_available_when_the_model_is(self):
        for available in (True, False):
            self.assertIs(PatientClient(mock.Mock(available=available)).available, available)


if __name__ == '__main__':
    unittest.main()
