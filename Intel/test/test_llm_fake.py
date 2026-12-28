import unittest
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from intel.contracts import Item
from intel.llm.base import Outcome
from intel.llm.fake import FakeLLM

FIXTURE = Path(__file__).parent / 'fixtures' / 'wp0.2' / 'fake_llm.json'
RSS = 'rss:' + '0' * 39 + '1'


class Verdict(BaseModel):
    new_event: bool
    reason: str


def _item(item_id, text='Example Corp raises guidance', tickers=()):
    kind = {'x': 'tweet', 'rss': 'news'}[item_id.split(':')[0]]
    return Item(item_id=item_id, kind=kind, source_key='x:someone', author='someone',
                published_at=datetime(2026, 12, 13, 14), fetched_at=datetime(2026, 12, 13, 14),
                text=text, tickers=list(tickers))


def _collect_all(fake):
    return {r.item_id: r for batch in fake.collect_annotations() for r in batch.results}


class FakeLLMTest(unittest.TestCase):
    def test_fake_annotates_from_fixture(self):
        fake = FakeLLM.from_file(FIXTURE)
        sub = fake.submit_annotations([_item('x:1001'), _item(RSS), _item('x:404')])
        self.assertEqual(sub.outcome, Outcome.OK)
        self.assertEqual(fake.in_flight(), {'x:1001', RSS, 'x:404'})
        res = _collect_all(fake)
        self.assertEqual(res['x:1001'].annotation.tickers[0].symbol, 'EXMP')
        self.assertTrue(res['x:1001'].annotation.breaking_candidate)
        self.assertEqual(res[RSS].annotation.event_type, 'macro_data')
        self.assertEqual(res['x:404'].outcome, Outcome.FAILED)
        self.assertEqual(fake.in_flight(), {'x:1001', RSS, 'x:404'})
        again, = fake.collect_annotations()
        self.assertEqual((again.batch_id, again.status), (sub.batch_id, 'ended'))
        self.assertTrue(fake.ack(sub.batch_id))
        self.assertFalse(fake.ack(sub.batch_id))
        self.assertEqual(fake.in_flight(), set())
        self.assertEqual(fake.collect_annotations(), [])

    def test_fake_synthesizes_missing(self):
        fake = FakeLLM(synthesize_missing=True)
        fake.submit_annotations([_item('x:9', text='Plain text', tickers=['NVDA'])])
        ann = _collect_all(fake)['x:9'].annotation
        self.assertEqual((ann.summary_zh, ann.stance, [t.symbol for t in ann.tickers]),
                         ('Plain text', 'neutral', ['NVDA']))

    def test_fake_refuse_and_truncate(self):
        fake = FakeLLM.from_file(FIXTURE, refuse={'x:1001', 'theme_name'}, truncate={RSS, 'brief'})
        fake.submit_annotations([_item('x:1001'), _item(RSS)])
        res = _collect_all(fake)
        self.assertEqual((res['x:1001'].outcome, res[RSS].outcome),
                         (Outcome.REFUSED, Outcome.TRUNCATED))
        self.assertEqual(fake.generate('theme_name', Verdict, 'p', system='s').outcome,
                         Outcome.REFUSED)
        self.assertEqual(fake.summarize('brief', Verdict, 'text').outcome, Outcome.TRUNCATED)

    def test_what_the_model_answered_has_a_usage_like_a_real_answer(self):
        good, bad = {'new_event': True, 'reason': 'x'}, {'reason': 'x'}
        fake = FakeLLM({'generate': {'brief': [{'output': good}], 'video_summary': [{'output': bad}]}},
                       refuse=['theme_judge'], truncate=['theme_name'], over_budget=['breaking_confirm'])
        got = {purpose: fake.generate(purpose, Verdict, 'x', system='')
               for purpose in ('brief', 'video_summary', 'theme_judge', 'theme_name', 'breaking_confirm')}
        self.assertEqual([result.outcome for result in got.values()],
                         [Outcome.OK, Outcome.FAILED, Outcome.REFUSED, Outcome.TRUNCATED, Outcome.OVER_BUDGET])
        self.assertEqual([result.usage is not None for result in got.values()], [True, True, True, True, False])

    def test_fake_collect_delay_and_in_flight(self):
        fake = FakeLLM.from_file(FIXTURE, collect_delay=1)
        fake.submit_annotations([_item('x:1001')])
        self.assertEqual(fake.collect_annotations(), [])
        again = fake.submit_annotations([_item('x:1001')])
        self.assertEqual((again.batch_id, again.in_flight), (None, ('x:1001',)))
        self.assertEqual(len(fake.collect_annotations()), 1)

    def test_unknown_purpose_raises(self):
        with self.assertRaises(ValueError):
            FakeLLM().generate('gossip', Verdict, 'p', system='s')


if __name__ == '__main__':
    unittest.main()
