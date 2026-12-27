"""WP2.3 LLM annotator: collect/save/ack, submit queue, ticker validation, backlog."""
import json
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from intel.config import DEFAULTS, IntelSettings, save_overrides
from intel.contracts import Annotation, Item, utcnow
from intel.llm.base import BatchCollect, BatchSubmit, ItemAnnotation, Outcome
from intel.llm.fake import FakeLLM
from intel.process import annotate
from intel.process.annotate import (annotation_backlog, annotation_input, run_annotate_round,
                                    validate_tickers)
from intel.process.tickers import build_dictionary
from intel.contracts import LlmBatch, LlmUsage, Story
from intel.llm import claude
from intel.store import find
from types import SimpleNamespace
from intel.store import get, save_items, set_fields, upsert

from _intel_testdb import IntelDbTestCase
from test_llm_claude import ANN, StubSdk, _batch, _entry, _msg

UNIVERSE = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2' / 'universe.json'
SMALL_UNIVERSE = {'tickers': {'min_universe': 100}}     # the 164-row fixture universe


def _linker():
    return build_dictionary(json.loads(UNIVERSE.read_text())['rows'], DEFAULTS.tickers)


def _snapshot_linker():
    """The 2026-12-13 ticker collection (public symbol/name pairs, 3,497 rows)."""
    rows = json.loads((UNIVERSE.parent / 'universe_snapshot.json').read_text())['rows']
    return build_dictionary([{'ticker': t, 'name': n} for t, n in rows], DEFAULTS.tickers)


def _out(**kw):
    """One AnnotationOut fixture (synthetic)."""
    base = {'lang': 'en', 'market_relevant': True, 'event_type': 'product', 'stance': 'bullish',
            'is_fact': True, 'breaking_candidate': False, 'summary_zh': '合成：示例摘要。',
            'entities': [], 'tickers': []}
    base.update(kw)
    return base


def _item(item_id, minutes_ago=0, text='Synthetic post about chips', title='', tickers=(),
          days_ago=0, linked=True):
    kind = {'x': 'tweet', 'rss': 'news', 'yt': 'video'}[item_id.split(':')[0]]
    now = utcnow()
    return Item(item_id=item_id, kind=kind, source_key='x:someone', author='someone',
                published_at=now - timedelta(minutes=minutes_ago, days=days_ago), fetched_at=now,
                linked_at=now if linked else None,
                title=title, text=text, tickers=list(tickers))


class FailingFake(FakeLLM):
    """FakeLLM that can give up every open batch on the next collect (expired / not found)."""
    fail_next = False

    def collect_annotations(self):
        if not self.fail_next:
            return super().collect_annotations()
        self.fail_next = False
        out = []
        for batch_id, batch in list(self._batches.items()):
            out.append(BatchCollect(batch_id, 'failed', tuple(
                ItemAnnotation(i.item_id, Outcome.FAILED, error='batch failed: expired')
                for i in batch['items']), 'expired'))
            del self._batches[batch_id]
        return out


class ConfigTest(IntelDbTestCase):
    def test_defaults_and_override(self):
        self.assertIn('annotate', IntelSettings.model_fields)
        cfg = DEFAULTS.annotate
        self.assertEqual((cfg.max_text_chars, cfg.max_age_days, cfg.batches_per_round,
                          cfg.error_chars, cfg.max_in_flight_items), (6000, 14, 1, 300, 300))
        settings = save_overrides(self.db, {'annotate': {'max_age_days': 3}})
        self.assertEqual(settings.annotate.max_age_days, 3)


class HelpersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.linker = _linker()

    def test_annotation_input_cuts_long_text(self):
        item = _item('yt:v1', text='字' * 10_000, title='Video')
        got = annotation_input(item, DEFAULTS.annotate)
        self.assertTrue(got.text.startswith('字' * 6000))
        self.assertNotIn('字' * 6001, got.text)
        self.assertIn('[cut: first 6000 of 10000 characters]', got.text)
        self.assertEqual((got.item_id, got.title), ('yt:v1', 'Video'))
        self.assertEqual(len(item.text), 10_000)                  # stored item untouched

    def test_annotation_input_keeps_short_text(self):
        item = _item('x:1', text='short')
        self.assertIs(annotation_input(item, DEFAULTS.annotate), item)

    def _ann(self, **kw):
        return Annotation.model_validate({**_out(**kw), 'model': 'm', 'annotated_at': utcnow(),
                                          'tickers': kw.get('tickers', [])})

    def test_validate_hints(self):
        ann = self._ann(tickers=[{'symbol': 'brk-b', 'source': 'llm', 'stance': 'bullish'},
                                 {'symbol': 'GOOGLE', 'source': 'llm', 'stance': None},
                                 {'symbol': 'XYZQ', 'source': 'llm', 'stance': 'bearish'},
                                 {'symbol': 'BRK.B', 'source': 'llm', 'stance': 'bearish'}])
        got = validate_tickers(ann, self.linker)
        self.assertEqual([(m.symbol, m.stance, m.source) for m in got],
                         [('BRK.B', 'bullish', 'llm'), ('GOOGL', None, 'llm')])

    def test_validate_entities_chinese_and_stoplist(self):
        ann = self._ann(entities=['英伟达', '苹果', 'Trump', 'Powell', 'Nasdaq', 'Dow', 'Jensen Huang',
                                  'Tesla, Inc.'],
                        tickers=[{'symbol': 'NVDA', 'source': 'llm', 'stance': 'bullish'}])
        got = validate_tickers(ann, self.linker)
        self.assertEqual([(m.symbol, m.stance) for m in got],
                         [('NVDA', 'bullish'), ('AAPL', None), ('TSLA', None)])

    def test_entities_ignored_when_not_market_relevant(self):
        ann = self._ann(market_relevant=False, entities=['苹果'],
                        tickers=[{'symbol': 'TSLA', 'source': 'llm', 'stance': None}])
        self.assertEqual([m.symbol for m in validate_tickers(ann, self.linker)], ['TSLA'])


class HintStoplistTest(unittest.TestCase):
    """Ticker hints on the real universe: names written as symbols obey the stoplist, and stoplisted
    or crypto-colliding symbols need the rule linker to have found them on the item too."""

    @classmethod
    def setUpClass(cls):
        cls.linker = _snapshot_linker()

    def _hints(self, *symbols, rule_tickers=(), entities=()):
        ann = Annotation.model_validate({
            **_out(entities=list(entities)), 'model': 'm', 'annotated_at': utcnow(),
            'tickers': [{'symbol': s, 'source': 'llm', 'stance': None} for s in symbols]})
        return [m.symbol for m in validate_tickers(ann, self.linker, rule_tickers)]

    def test_index_and_people_hints_dropped(self):
        # WILLIAMS (8 letters) never gets here: the Symbol type drops it in to_annotation
        self.assertEqual(self._hints('SPX', 'NASDAQ', 'TRUMP', 'POWELL'), [])

    def test_name_hints_resolve(self):
        self.assertEqual(self._hints('GOOGLE', 'TESLA', 'NVDA'), ['GOOGL', 'TSLA', 'NVDA'])

    def test_crypto_collision_needs_rule_linker(self):
        self.assertEqual(self._hints('SUI'), [])                       # "$SUI" on a crypto post
        self.assertEqual(self._hints('SUI', rule_tickers=['SUI']), ['SUI'])

    def test_symbol_stoplist_needs_rule_linker(self):
        self.assertEqual(self._hints('NOW'), [])
        self.assertEqual(self._hints('NOW', rule_tickers=['NOW']), ['NOW'])


class RoundTest(IntelDbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.linker = _linker()

    def setUp(self):
        super().setUp()
        self.settings = save_overrides(self.db, SMALL_UNIVERSE)

    def _settings(self, **sections):
        return save_overrides(self.db, {**SMALL_UNIVERSE, **sections})

    def _run(self, fake, settings=None):
        return run_annotate_round(self.db, settings or self.settings, fake, self.linker)

    def _get(self, item_id):
        return get(self.db, Item, item_id=item_id)

    # ---------------------------------------------------------------- collect

    def test_llm_tickers_reach_the_items_story(self):
        save_items(self.db, [_item('x:1', text='chip names', tickers=['TSLA']).model_copy(
            update={'story_id': 'st_aaaaaaaaaaaa', 'clustered_at': utcnow()})])
        upsert(self.db, Story(story_id='st_aaaaaaaaaaaa', first_seen=utcnow(), last_seen=utcnow(),
                              item_count=1, author_count=1, source_kinds=['x_account'],
                              tickers=['TSLA']))
        fake = FakeLLM({'annotate': {'x:1': _out(tickers=[{'symbol': 'NVDA', 'stance': None}])}})
        self._run(fake)
        self._run(fake)
        self.assertEqual(set(get(self.db, Story, story_id='st_aaaaaaaaaaaa').tickers),
                         {'TSLA', 'NVDA'})

    def test_collect_saves_annotation_and_tickers(self):
        save_items(self.db, [_item('x:1', text='$TSLA and the chip names', tickers=['TSLA'])])
        fake = FakeLLM({'annotate': {'x:1': _out(
            entities=['苹果', 'Trump'],
            tickers=[{'symbol': 'NVDA', 'stance': 'bullish'}, {'symbol': 'FAKEX', 'stance': None},
                     {'symbol': '英伟达', 'stance': None}])}})
        first = self._run(fake)
        self.assertTrue(first.ok, first.errors)
        self.assertEqual((first.submitted, first.saved), (1, 0))
        self.assertEqual(fake.in_flight(), {'x:1'})
        second = self._run(fake)
        self.assertTrue(second.ok, second.errors)
        self.assertEqual(second.saved, 1)
        item = self._get('x:1')
        self.assertEqual(item.ann.summary_zh, '合成：示例摘要。')
        self.assertEqual([(t.symbol, t.source, t.stance) for t in item.ann.tickers],
                         [('NVDA', 'llm', 'bullish'), ('AAPL', 'llm', None)])
        self.assertEqual(set(item.tickers), {'TSLA', 'NVDA', 'AAPL'})
        self.assertEqual(item.ann_error, '')
        self.assertEqual(fake.in_flight(), set())                  # acked
        self.assertEqual(fake.collect_annotations(), [])

    def test_replay_after_crash_before_ack(self):
        save_items(self.db, [_item('x:1', tickers=['TSLA']), _item('x:2', minutes_ago=1)])
        fake = FakeLLM({'annotate': {'x:1': _out(tickers=[{'symbol': 'NVDA', 'stance': None}])}},
                       refuse={'x:2'})
        self._run(fake)                                            # submit
        with mock.patch.object(fake, 'ack', side_effect=RuntimeError('worker killed')):
            crashed = self._run(fake)
        self.assertFalse(crashed.ok)
        self.assertEqual(crashed.saved, 1)
        self.assertEqual(fake.in_flight(), {'x:1', 'x:2'})         # not acked
        first = self._get('x:1')
        self.assertEqual(self._get('x:2').ann_attempts, 1)
        replay = self._run(fake)
        self.assertTrue(replay.ok, replay.errors)
        self.assertEqual(fake.in_flight(), {'x:2'})               # acked; the refused one retried
        again = self._get('x:1')
        self.assertEqual(again.ann.model_dump(), first.ann.model_dump())
        self.assertEqual(again.tickers, ['TSLA', 'NVDA'])          # union, no duplicates
        self.assertEqual(self._get('x:2').ann_attempts, 1)         # replay does not count again
        self.assertEqual((replay.failed_items, replay.saved), (0, 0))    # replays are not new saves

    def test_write_error_leaves_batch_unacked(self):
        save_items(self.db, [_item('x:1')])
        fake = FakeLLM({'annotate': {'x:1': _out()}})
        self._run(fake)
        with mock.patch.object(annotate, 'set_fields', side_effect=RuntimeError('mongo down')):
            res = self._run(fake)
        self.assertFalse(res.ok)
        self.assertIn('mongo down', ' '.join(res.errors))
        self.assertEqual(fake.in_flight(), {'x:1'})
        self.assertIsNone(self._get('x:1').ann)
        res = self._run(fake)
        self.assertTrue(res.ok, res.errors)
        self.assertIsNotNone(self._get('x:1').ann)
        self.assertEqual(fake.in_flight(), set())

    def test_a_round_fails_while_a_submission_cannot_be_settled(self):
        fake = FakeLLM()
        unsettled = BatchCollect('submit:1', 'unsettled', error='request timed out')
        with mock.patch.object(fake, 'collect_annotations', return_value=[unsettled]):
            res = self._run(fake)
        self.assertEqual((res.ok, res.errors), (False, ['batch submit:1: unsettled: request timed out']))

    def test_refusal_counts_attempt_and_retries(self):
        save_items(self.db, [_item('x:1')])
        fake = FakeLLM(refuse={'x:1'})
        self._run(fake)
        res = self._run(fake)                       # collect refusal, then resubmit the item
        item = self._get('x:1')
        self.assertEqual((item.ann_attempts, item.ann), (1, None))
        self.assertIn('refused', item.ann_error)
        self.assertEqual((res.failed_items, res.submitted), (1, 1))

    def test_gives_up_after_max_attempts(self):
        save_items(self.db, [_item('x:1')])
        fake = FakeLLM(truncate={'x:1'})
        results = [self._run(fake) for _ in range(5)]
        item = self._get('x:1')
        self.assertEqual(item.ann_attempts, 3)
        self.assertIn('truncated', item.ann_error)
        self.assertEqual(sum(r.gave_up for r in results), 1)
        self.assertEqual(fake.in_flight(), set())
        self.assertEqual(results[-1].submitted, 0)
        self.assertEqual(annotation_backlog(self.db, self.settings), 0)

    def test_invalid_output_counts_attempt(self):
        save_items(self.db, [_item('x:1')])
        fake = FakeLLM({'annotate': {'x:1': _out(summary_zh='   ')}})   # unusable: empty summary
        self._run(fake)
        self._run(fake)
        item = self._get('x:1')
        self.assertEqual((item.ann_attempts, item.ann), (1, None))
        self.assertIn('failed', item.ann_error)

    def test_rate_limited_result_costs_no_attempt(self):
        save_items(self.db, [_item('x:1')])
        fake = FakeLLM()
        self._run(fake)
        batch_id = next(iter(fake._batches))
        transient = BatchCollect(batch_id, 'ended', (
            ItemAnnotation('x:1', Outcome.RATE_LIMITED, error='errored: overloaded_error'),))
        with mock.patch.object(fake, 'collect_annotations', return_value=[transient]):
            self._run(fake)
        item = self._get('x:1')
        self.assertEqual(item.ann_attempts, 0)
        self.assertIn('rate_limited', item.ann_error)

    def test_expired_or_canceled_result_costs_no_attempt(self):
        save_items(self.db, [_item('x:exp'), _item('x:can', minutes_ago=1),
                             _item('x:bad', minutes_ago=2)])
        fake = FakeLLM()
        self._run(fake)
        batch_id = next(iter(fake._batches))
        ended = BatchCollect(batch_id, 'ended', (
            ItemAnnotation('x:exp', Outcome.FAILED, error='expired'),
            ItemAnnotation('x:can', Outcome.FAILED, error='canceled'),
            ItemAnnotation('x:bad', Outcome.FAILED, error='errored: invalid_request_error')))
        with mock.patch.object(fake, 'collect_annotations', return_value=[ended]):
            res = self._run(fake)
        self.assertEqual({i: self._get(i).ann_attempts for i in ('x:exp', 'x:can', 'x:bad')},
                         {'x:exp': 0, 'x:can': 0, 'x:bad': 1})
        self.assertIn('expired', self._get('x:exp').ann_error)
        self.assertEqual(res.failed_items, 1)

    def test_failed_batch_returns_items_to_queue(self):
        save_items(self.db, [_item('x:1'), _item('x:2', minutes_ago=1)])
        fake = FailingFake({'annotate': {'x:1': _out(), 'x:2': _out()}})
        self._run(fake)
        fake.fail_next = True
        res = self._run(fake)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.submitted, 2)                         # back in a new batch
        for item_id in ('x:1', 'x:2'):
            item = self._get(item_id)
            self.assertEqual(item.ann_attempts, 0)
            self.assertIn('expired', item.ann_error)
        self._run(fake)
        self.assertIsNotNone(self._get('x:1').ann)
        self.assertEqual(self._get('x:1').ann_error, '')

    def test_failure_never_clears_existing_annotation(self):
        save_items(self.db, [_item('x:1')])
        fake = FakeLLM({'annotate': {'x:1': _out()}})
        self._run(fake)
        self._run(fake)
        saved = self._get('x:1').ann
        late = BatchCollect('other_batch', 'ended', (
            ItemAnnotation('x:1', Outcome.REFUSED, error='refusal'),))
        with mock.patch.object(fake, 'collect_annotations', return_value=[late]), \
                mock.patch.object(fake, 'ack', return_value=True) as ack:
            self._run(fake)
        ack.assert_called_once_with('other_batch')
        item = self._get('x:1')
        self.assertEqual((item.ann, item.ann_attempts, item.ann_error), (saved, 0, ''))

    def test_small_universe_fails_before_collect(self):
        save_items(self.db, [_item('x:1')])
        fake = FakeLLM({'annotate': {'x:1': _out()}})
        self._run(fake)
        settings = self._settings(tickers={'min_universe': 500})
        res = self._run(fake, settings)
        self.assertFalse(res.ok)
        self.assertIn('universe', res.errors[0])
        self.assertEqual(fake.in_flight(), {'x:1'})                # nothing consumed

    def test_unavailable_client_skips(self):
        save_items(self.db, [_item('x:1')])
        with self.assertLogs('intel.process.annotate', level='WARNING') as logs:
            res = self._run(FakeLLM(available=False))
        self.assertTrue(any('unavailable' in line for line in logs.output))
        self.assertTrue(res.ok)
        self.assertTrue(res.skipped)
        self.assertEqual(annotation_backlog(self.db, self.settings), 1)

    # ---------------------------------------------------------------- submit

    def test_submit_newest_first_and_batch_size(self):
        save_items(self.db, [_item(f'x:{i}', minutes_ago=i) for i in range(5)])
        fake = FakeLLM(synthesize_missing=True)
        res = self._run(fake, self._settings(llm={'batch_size': 2}))
        self.assertEqual((res.submitted, len(res.batches)), (2, 1))
        self.assertEqual(fake.in_flight(), {'x:0', 'x:1'})

    def test_batches_per_round(self):
        save_items(self.db, [_item(f'x:{i}', minutes_ago=i) for i in range(5)])
        fake = FakeLLM(synthesize_missing=True)
        res = self._run(fake, self._settings(llm={'batch_size': 2},
                                             annotate={'batches_per_round': 2}))
        self.assertEqual((res.submitted, len(res.batches)), (4, 2))
        self.assertEqual(fake.in_flight(), {'x:0', 'x:1', 'x:2', 'x:3'})

    def test_skips_blank_old_annotated_maxed_and_in_flight(self):
        save_items(self.db, [
            _item('x:ok'), _item('x:blank', text=' \n\t '), _item('x:old', days_ago=15),
            _item('rss:titled', text=' ', title='Headline only'),
            _item('x:done'), _item('x:maxed'), _item('x:flying')])
        set_fields(self.db, Item, {'item_id': 'x:done'}, ann=Annotation.model_validate(
            {**_out(), 'model': 'm', 'annotated_at': utcnow()}))
        set_fields(self.db, Item, {'item_id': 'x:maxed'}, ann_attempts=3)
        fake = FakeLLM(synthesize_missing=True)
        fake.submit_annotations([self._get('x:flying')])
        self.assertEqual(annotation_backlog(self.db, self.settings), 3)    # ok, titled, flying
        self.assertEqual(annotation_backlog(self.db, self.settings, fake), 2)
        fake.collect_delay = 10                                     # keep it flying this round
        res = self._run(fake)
        self.assertEqual(res.submitted, 2)
        self.assertEqual(fake.in_flight(), {'x:ok', 'rss:titled', 'x:flying'})

    def test_in_flight_cap_stops_submitting(self):
        # Spend is booked only at collection: cap what may be outstanding so the daily USD cap
        # cannot be overshot by many submits before the first batch is collected.
        save_items(self.db, [_item(f'x:{i}', minutes_ago=i) for i in range(6)])
        fake = FakeLLM(synthesize_missing=True, collect_delay=10)
        settings = self._settings(llm={'batch_size': 2},
                                  annotate={'batches_per_round': 5, 'max_in_flight_items': 3})
        with self.assertLogs('intel.process.annotate', level='INFO') as logs:
            res = self._run(fake, settings)
        self.assertEqual(res.submitted, 4)                  # 0 -> 2 -> 4 in flight, then stop
        self.assertTrue(any('in flight' in line for line in logs.output))
        res = self._run(fake, settings)
        self.assertEqual((res.submitted, res.ok, res.skipped), (0, True, []))
        self.assertEqual(len(fake.in_flight()), 4)

    def test_only_a_slow_batch_that_blocks_new_ones_is_noted(self):
        save_items(self.db, [_item(f'x:{i}', minutes_ago=i) for i in range(4)])
        fake = FakeLLM(synthesize_missing=True, collect_delay=10)
        blocked = self._settings(llm={'batch_size': 2}, annotate={'max_in_flight_items': 2})
        limit = timedelta(hours=blocked.annotate.slow_batch_hours)
        self._run(fake, blocked)
        for age, notes in ((limit - timedelta(minutes=1), 0), (limit + timedelta(minutes=1), 1)):
            with self.subTest(age=age), \
                    mock.patch.object(fake, 'in_flight_since', return_value=utcnow() - age):
                res = self._run(fake, blocked)
                self.assertEqual((res.submitted, len(res.skipped)), (0, notes))
        with mock.patch.object(fake, 'in_flight_since', return_value=utcnow() - 2 * limit):
            self.assertEqual(self._run(fake, self._settings(llm={'batch_size': 1})).skipped, [])

    def test_unlinked_items_wait_for_the_linker(self):
        save_items(self.db, [_item('x:unlinked', linked=False), _item('x:linked', minutes_ago=1)])
        self.assertEqual(annotation_backlog(self.db, self.settings), 1)
        fake = FakeLLM(synthesize_missing=True)
        self._run(fake)
        self.assertEqual(fake.in_flight(), {'x:linked'})

    def test_submits_cut_text(self):
        save_items(self.db, [_item('yt:v1', text='word ' * 5000, title='Video')])
        fake = FakeLLM(synthesize_missing=True)
        with mock.patch.object(fake, 'submit_annotations',
                               wraps=fake.submit_annotations) as submit:
            self._run(fake)
        sent, = submit.call_args.args[0]
        self.assertLessEqual(len(sent.text), 6000 + 60)
        self.assertIn('[cut: first 6000 of 25000 characters]', sent.text)
        self.assertEqual(len(self._get('yt:v1').text), 25000)

    def test_quota_exhaustion_mid_round(self):
        save_items(self.db, [_item(f'x:{i}', minutes_ago=i) for i in range(4)])
        fake = FakeLLM(synthesize_missing=True, rate_limit_after=1)
        settings = self._settings(llm={'batch_size': 2}, annotate={'batches_per_round': 3})
        res = self._run(fake, settings)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.submitted, 2)
        self.assertIn('rate_limited', ' '.join(res.skipped))
        self.assertEqual(annotation_backlog(self.db, settings), 4)
        res = self._run(fake, settings)                 # still limited: collects, submits nothing
        self.assertTrue(res.ok, res.errors)
        self.assertEqual((res.saved, res.submitted), (2, 0))
        for i in (2, 3):
            self.assertEqual(self._get(f'x:{i}').ann_attempts, 0)
        fake.rate_limit_after = None                    # quota back
        self._run(fake, settings)
        self._run(fake, settings)
        self.assertEqual(annotation_backlog(self.db, settings), 0)
        self.assertTrue(all(self._get(f'x:{i}').ann for i in range(4)))

    def test_over_budget_and_failed_submit(self):
        save_items(self.db, [_item('x:1')])
        with self.assertLogs('intel.process.annotate', level='WARNING') as logs:
            res = self._run(FakeLLM(over_budget={'annotate'}))
        self.assertTrue(res.ok)
        self.assertEqual(res.skipped, ['annotate submit: over_budget; backlog kept'])   # stable
        self.assertTrue(any('over_budget' in line for line in logs.output))
        fake = FakeLLM()
        with mock.patch.object(fake, 'submit_annotations', return_value=BatchSubmit(
                Outcome.FAILED, error='400 invalid_request_error')):
            res = self._run(fake)
        self.assertFalse(res.ok)
        self.assertIn('400', res.errors[0])
        self.assertEqual(self._get('x:1').ann_attempts, 0)

    def test_unsubmittable_item_counts_attempts_then_gives_up(self):
        long_id = 'x:' + '9' * 60                     # base64 custom_id would exceed 64 chars
        save_items(self.db, [_item(long_id), _item('x:1', minutes_ago=1)])
        fake = FakeLLM(synthesize_missing=True)
        settings = self._settings(annotate={'batches_per_round': 3})
        results = [self._run(fake, settings) for _ in range(4)]
        item = self._get(long_id)
        self.assertEqual(item.ann_attempts, 3)
        self.assertIn('custom_id', item.ann_error)
        self.assertEqual([r.gave_up for r in results], [0, 0, 1, 0])
        self.assertIsNotNone(self._get('x:1').ann)



class ClaudeClientRoundTest(IntelDbTestCase):
    """The round on the real ``ClaudeClient`` (stub SDK): its batch states ended -> collected and
    in_progress -> failed, at-least-once delivery and usage booked once."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.linker = _linker()

    def setUp(self):
        super().setUp()
        self.settings = save_overrides(self.db, SMALL_UNIVERSE)
        self.sdk = StubSdk()
        self.client = claude.ClaudeClient(self.db, self.settings, sdk=self.sdk)

    def _run(self):
        return run_annotate_round(self.db, self.settings, self.client, self.linker)

    def _age(self, batch_id, age):
        set_fields(self.db, LlmBatch, {'batch_id': batch_id}, submitted_at=utcnow() - age)

    def _batch_rec(self, batch_id):
        return get(self.db, LlmBatch, batch_id=batch_id)

    def test_crash_before_ack_replays_on_real_client(self):
        save_items(self.db, [_item('x:ok'), _item('x:ref', minutes_ago=1),
                             _item('x:exp', minutes_ago=2)])
        self.sdk.batch_replies.append(SimpleNamespace(id='msgbatch_1'))
        res = self._run()
        self.assertEqual((res.submitted, self._batch_rec('msgbatch_1').status), (3, 'in_progress'))
        self._age('msgbatch_1', timedelta(minutes=10))
        entries = [_entry('x:ok', {'type': 'succeeded', 'message': _msg(json.dumps(ANN))}),
                   _entry('x:ref', {'type': 'succeeded', 'message': _msg('no', stop='refusal')}),
                   _entry('x:exp', {'type': 'expired'})]
        self.sdk.retrieve_replies.append(_batch('ended'))
        self.sdk.results_replies.append(iter(entries))
        with mock.patch.object(self.client, 'ack', side_effect=RuntimeError('worker killed')):
            crashed = self._run()
        self.assertFalse(crashed.ok)
        self.assertEqual(crashed.saved, 1)
        self.assertEqual(self._batch_rec('msgbatch_1').status, 'ended')      # not collected
        self.assertEqual(self._get_ids(), {'x:ok': (True, 0), 'x:ref': (False, 1),
                                           'x:exp': (False, 0)})
        self.assertEqual(len(self.sdk.named('batch_create')), 1)            # all still in flight

        self.sdk.results_replies.append(iter(entries))                     # delivered again
        self.sdk.batch_replies.append(SimpleNamespace(id='msgbatch_2'))
        replay = self._run()
        self.assertTrue(replay.ok, replay.errors)
        self.assertEqual((replay.saved, replay.failed_items, replay.submitted), (0, 0, 2))
        self.assertEqual(self._batch_rec('msgbatch_1').status, 'collected')
        self.assertEqual(self._get_ids(), {'x:ok': (True, 0), 'x:ref': (False, 1),
                                           'x:exp': (False, 0)})
        item = get(self.db, Item, item_id='x:ok')
        self.assertEqual((item.ann.summary_zh, item.tickers), ('英伟达上调指引。', ['NVDA']))
        self.assertEqual(self.client.in_flight(), {'x:ref', 'x:exp'})
        row, = find(self.db, LlmUsage, {})
        self.assertEqual(row.calls, 2)                                     # booked once

    def test_given_up_batch_requeues_without_attempt(self):
        save_items(self.db, [_item('x:a')])
        self.sdk.batch_replies.append(SimpleNamespace(id='msgbatch_1'))
        self._run()
        self._age('msgbatch_1', timedelta(hours=31))                       # past batch_give_up_hours
        self.sdk.retrieve_replies.append(_batch('in_progress'))
        self.sdk.batch_replies.append(SimpleNamespace(id='msgbatch_2'))
        res = self._run()
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(self._batch_rec('msgbatch_1').status, 'failed')
        item = get(self.db, Item, item_id='x:a')
        self.assertEqual(item.ann_attempts, 0)
        self.assertIn('batch failed', item.ann_error)
        self.assertEqual((res.submitted, self.client.in_flight()), (1, {'x:a'}))
        self.assertEqual(self._batch_rec('msgbatch_2').status, 'in_progress')

    def _get_ids(self):
        return {i.item_id: (i.ann is not None, i.ann_attempts) for i in find(self.db, Item, {})}


if __name__ == '__main__':
    unittest.main()
