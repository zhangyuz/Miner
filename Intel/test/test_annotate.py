from __future__ import annotations

import json
import unittest
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest import mock

import requests
from celery.exceptions import SoftTimeLimitExceeded
from urllib3.exceptions import ReadTimeoutError

from intel.contracts import NOT_FINISHED, Annotation, Download, DownloadKind, Item, Listing, Story, utcnow
from intel.llm.base import LlmResult, Outcome, Picture, TokenUsage
from intel.originals import Original, OriginalPart, page_id
from intel.process import annotate, charts
from intel.process.annotate import (LONGEST_S, MAX_ATTEMPTS, MAX_TEXT_CHARS, SLOW_NOTE, annotation_input,
                                    run_annotate_round, validate_tickers)
from intel.process.tickers import Linker, build_dictionary
from intel.store import find, get, save_items, save_originals, upsert

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase
from _mail_kit import add_lists

UNIVERSE = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2' / 'universe_snapshot.json'


def linker() -> Linker:
    return build_dictionary([{'ticker': t, 'name': n} for t, n in json.loads(UNIVERSE.read_text())['rows']],
                            [Listing(symbol='TSM', name='Taiwan Semiconductor', etf=False),
                             Listing(symbol='GLD', name='SPDR Gold Shares', etf=True)])


def out(**changes) -> dict:
    return {'lang': 'en', 'market_relevant': True, 'event_type': 'product', 'stance': 'bullish', 'is_fact': True,
            'breaking_candidate': False, 'summary_zh': '合成：示例摘要。', 'entities': [], 'tickers': [],
            'wrong_tickers': [], **changes}


def annotation(*symbols, **changes) -> Annotation:
    fields = {k: v for k, v in out(**changes).items() if k != 'wrong_tickers'}
    return Annotation.model_validate({**fields, 'model': 'm', 'annotated_at': utcnow(), 'tickers': [
        {'symbol': s, 'source': 'llm', 'stance': None} for s in symbols]})


def item(item_id, minutes_ago=0, text='Synthetic post about chips', **fields) -> Item:
    now = utcnow()
    return Item(**{'item_id': item_id, 'kind': {'x': 'tweet', 'rss': 'news'}[item_id.split(':')[0]],
                   'source_key': 'x:someone',
                   'author': 'someone', 'published_at': now - timedelta(minutes=minutes_ago), 'fetched_at': now,
                   'linked_at': now, 'text': text, **fields})


def llm(output=None, match='', **options) -> FakeLLM:
    return FakeLLM({'generate': {'annotate': [{'match': match, 'output': output or out()}]}}, **options)


class TickerHintTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.linker = linker()

    def test_which_hints_of_the_model_become_tickers(self):
        for ann, by_rule, expected in (
                (annotation('TSM', 'GLD'), (), ['TSM']), (annotation('GLD'), ['GLD'], ['GLD']),
                (annotation('NVDA', 'FAKEX', entities=['英伟达', '苹果', 'Trump']), (), ['NVDA', 'AAPL']),
                (annotation('TSLA', market_relevant=False, entities=['苹果']), (), ['TSLA']),
                (annotation('SUI'), (), []), (annotation('SUI'), ['SUI'], ['SUI']), (annotation('CL'), (), []),
                (annotation('CL', entities=['Colgate']), (), ['CL'])):
            self.assertEqual([m.symbol for m in validate_tickers(ann, self.linker, by_rule)], expected)

    def test_long_text_is_cut(self):
        long = item('x:1', text='字' * (MAX_TEXT_CHARS + 1))
        got = annotation_input(long).text
        self.assertEqual(got.count('字'), MAX_TEXT_CHARS)
        self.assertIn(f'[cut: first {MAX_TEXT_CHARS} of {MAX_TEXT_CHARS + 1} characters]', got)


class RoundTest(IntelDbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.linker = linker()

    def run_round(self, client):
        return run_annotate_round(self.db, client, self.linker)

    def item(self, item_id) -> Item:
        return get(self.db, Item, item_id=item_id)

    def attempts(self) -> dict[str, int]:
        return {i.item_id: i.ann_attempts for i in find(self.db, Item, {})}

    def test_an_annotation_and_its_tickers_are_saved_at_once(self):
        save_items(self.db, [item('x:1', tickers=['TSLA'])])
        client = llm(out(tickers=[{'symbol': 'NVDA', 'stance': 'bullish'}]))
        self.assertEqual([self.run_round(client).saved for _ in range(2)], [1, 0])
        got = self.item('x:1')
        self.assertEqual((got.ann.summary_zh, got.ann.model, got.tickers),
                         ('合成：示例摘要。', 'fake-llm', ['TSLA', 'NVDA']))
        self.assertEqual([(t.symbol, t.source, t.stance) for t in got.ann.tickers], [('NVDA', 'llm', 'bullish')])
        self.assertEqual(len(client.requests), 1)

    def test_a_code_that_belongs_to_another_company_is_taken_back(self):
        upsert(self.db, Story(story_id='st_000000000001', title_zh='', first_seen=utcnow(), last_seen=utcnow(), item_count=1,
                              author_count=1, source_kinds=['x_account'], tickers=['SMBC', 'TSLA']))
        save_items(self.db, [item('x:1', text='SMBC and TSLA', tickers=['SMBC', 'TSLA'], story_id='st_000000000001')])
        client = llm(out(tickers=[{'symbol': 'SMBC', 'stance': None}, {'symbol': 'NVDA', 'stance': None}],
                         entities=['Southern Missouri Bancorp'], wrong_tickers=['$SMBC', 'NVDA', 'MADEUP']))
        self.run_round(client)
        self.assertIn('detected_tickers: SMBC (Southern Missouri Bancorp, Inc.), TSLA (Tesla, Inc.)\n', client.requests[0][1])
        got = self.item('x:1')
        self.assertEqual((got.tickers, [t.symbol for t in got.ann.tickers]), (['TSLA', 'NVDA'], ['NVDA']))
        self.assertEqual(get(self.db, Story, story_id='st_000000000001').tickers, ['NVDA', 'TSLA'])

    def test_only_a_code_guessed_from_a_bare_word_is_taken_back(self):
        for n, (title, text, kept) in enumerate((
                ('', 'SMBC buys a bank', []), ('', '$SMBC buys a bank', ['SMBC']), ('$SMBC', 'SMBC buys a bank', ['SMBC']),
                ('', 'Southern Missouri Bancorp buys a bank', ['SMBC']),
                ('', 'SMBC, or Southern Missouri Bancorp, buys', ['SMBC']))):
            save_items(self.db, [item(f'x:{n}', title=title, text=text, tickers=['SMBC'])])
            self.run_round(llm(out(wrong_tickers=['SMBC'])))
            self.assertEqual(self.item(f'x:{n}').tickers, kept, text)

    def test_a_text_that_breaks_the_linker_costs_only_its_post(self):
        save_items(self.db, [item('x:odd', tickers=['SMBC']), item('x:good', 1)])
        with mock.patch.object(Linker, 'find', side_effect=RuntimeError('odd text')):
            self.assertEqual(self.run_round(llm(out(wrong_tickers=['SMBC']))).saved, 1)
        self.assertEqual((self.item('x:odd').ann_error, self.attempts()), ('unusable output: odd text', {'x:odd': 1, 'x:good': 0}))

    def test_the_end_of_the_time_of_a_task_is_no_fault_of_the_post(self):
        save_items(self.db, [item('x:1', tickers=['SMBC'])])
        with mock.patch.object(Linker, 'find', side_effect=SoftTimeLimitExceeded()):
            with self.assertRaises(SoftTimeLimitExceeded):
                self.run_round(llm(out(wrong_tickers=['SMBC'])))
        self.assertEqual(self.attempts(), {'x:1': 0})

    def test_a_story_left_with_a_code_taken_back_is_brought_up_to_date(self):
        upsert(self.db, Story(story_id='st_000000000001', title_zh='', first_seen=utcnow(), last_seen=utcnow(), item_count=1,
                              author_count=1, source_kinds=['x_account'], tickers=['SMBC', 'TSLA']))
        save_items(self.db, [item('x:1', tickers=['TSLA'], story_id='st_000000000001')])
        self.run_round(llm(out(wrong_tickers=['SMBC'])))
        self.assertEqual(get(self.db, Story, story_id='st_000000000001').tickers, ['TSLA'])

    def test_a_post_whose_only_code_is_wrong_has_none(self):
        save_items(self.db, [item('x:1', text='BYD sells cars', tickers=['BYD'])])
        self.run_round(llm(out(entities=['BYD'], wrong_tickers=['BYD'])))
        self.assertEqual((self.item('x:1').tickers, self.item('x:1').ann.tickers), ([], []))

    def test_an_item_the_model_cannot_annotate_is_given_up(self):
        for name, client in (('refused', llm(refuse=['annotate'])), ('truncated', llm(truncate=['annotate'])),
                             ('failed', llm(out(lang=None))), ('empty summary_zh', llm(out(summary_zh='  ')))):
            with self.subTest(name):
                self.db.intel_item.delete_many({})
                save_items(self.db, [item('x:1')])
                rounds = [self.run_round(client) for _ in range(MAX_ATTEMPTS + 2)]
                self.assertEqual({(r.ok, r.saved) for r in rounds}, {(True, 0)})
                self.assertEqual((self.item('x:1').ann_attempts, len(client.requests)), (MAX_ATTEMPTS, MAX_ATTEMPTS))
                self.assertIn(name, self.item('x:1').ann_error)

    def test_a_post_that_is_only_a_link_is_read_with_its_page(self):
        def link(name):
            return f'https://news.example/{name}'

        def post(name, *others, minutes_ago=0, text='Read this https://t.co/1'):
            return item(f'x:{name}', text=text, links=[link(name), *others],
                        fetched_at=utcnow() - timedelta(minutes=minutes_ago))
        save_items(self.db, [
            post('read'), post('asked'), post('waits'), post('loading'), post('late', minutes_ago=11),
            post('partly', link('waits')),
            post('own', text='The Fed leaves its target range where it was https://t.co/1'),
            item('x:quote', text='https://t.co/1', links=['https://x.com/a/status/1']),
            item('rss:1', text='Read this')])
        upsert(self.db, Download(url=link('read'), kind=DownloadKind.PAGE, attempts=1, asked_at=utcnow()))
        for name, error in (('asked', '403 Client Error'), ('loading', NOT_FINISHED), ('partly', 'no article text')):
            upsert(self.db, Download(url=link(name), kind=DownloadKind.PAGE, attempts=1, asked_at=utcnow(),
                                     error=error))
        save_originals(self.db, [Original(item_id=page_id(link('read')), part=OriginalPart.PAGE, source_key='web:a',
                                          fetched_at=utcnow(), title='<Fed>', text='字' * MAX_TEXT_CHARS,
                                          raw={'stated_date': '2026-11-02'})])
        client = llm()
        self.run_round(client)
        self.assertEqual({i.item_id for i in find(self.db, Item, {'ann': None})}, {'x:waits', 'x:loading', 'x:partly'})
        read, = [prompt for _, prompt in client.requests if '字' in prompt]
        self.assertIn('Read this https://t.co/1\n\nThe page behind the link, dated 2026-11-02: &lt;Fed&gt;\n字字', read)
        self.assertLess(read.count('字'), MAX_TEXT_CHARS)
        self.assertEqual(self.item('x:read').text, 'Read this https://t.co/1')

    def test_the_pictures_of_a_post_of_views_are_read_with_it(self):
        add_lists(self.db, _1='news', _2='traders')
        jpg, png = b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n'
        bodies = {f'https://pbs.twimg.com/media/{name}?name=medium': body
                  for name, body in (('a.jpg', jpg), ('b.png', png), ('c.jpg', b'<html>'))}

        def load(url, _max_bytes):
            if url not in bodies:
                raise requests.HTTPError('404')
            return bodies[url]

        media = [f'https://pbs.twimg.com/media/{name}' for name in ('a.jpg', 'gone.jpg', 'b.png', 'c.jpg')]
        save_items(self.db, [item('x:view', 1, media=[*media, 'https://other.example/d.jpg'], list_ids=['2']),
                             item('x:news', 2, media=media, list_ids=['1']),
                             item('x:broken', 3, media=media[1:2], list_ids=['2'])])
        client = llm(out(chart_zh='NVDA 日线回到 200 日线 171'))
        plain = llm()
        client.generate = lambda *args, pictures=(), **kwargs: FakeLLM.generate(
            client if pictures else plain, *args, pictures=pictures, **kwargs)
        with mock.patch.object(charts, 'fetch', load):
            self.assertEqual(self.run_round(client).saved, 3)
        self.assertEqual(client.pictures, [(Picture('image/jpeg', jpg), Picture('image/png', png))])
        self.assertEqual({i.item_id: i.chart_zh for i in find(self.db, Item, {})},
                         {'x:view': 'NVDA 日线回到 200 日线 171', 'x:news': '', 'x:broken': ''})

    def test_a_post_whose_picture_is_rejected_is_judged_by_its_text(self):
        add_lists(self.db, _2='traders')
        save_items(self.db, [item('x:view', media=['https://pbs.twimg.com/media/a.jpg'], list_ids=['2']), item('x:good', 1)])
        fine, rejected = llm(), llm(match='no post')
        fine.generate = lambda *args, pictures=(), **kwargs: FakeLLM.generate(rejected if pictures else fine, *args, **kwargs)
        with mock.patch.object(charts, 'fetch', return_value=b'\xff\xd8\xff'):
            self.assertEqual(self.run_round(fine).saved, 2)
        self.assertEqual(self.attempts()['x:view'], 0)

    def test_after_a_picture_that_does_not_come_in_time_no_other_is_waited_for(self):
        load = mock.Mock(side_effect=ReadTimeoutError(None, '', 'slow'))
        post = item('x:1', media=['https://pbs.twimg.com/media/a.jpg', 'https://pbs.twimg.com/media/b.jpg'])
        with mock.patch.object(charts, 'fetch', load):
            self.assertEqual((charts.pictures_of(post), load.call_count), ((), 1))

    def test_a_lost_answer_costs_no_attempt(self):
        save_items(self.db, [item('x:lost', text='lost'), item('x:good', 1, text='good')])
        for _ in range(MAX_ATTEMPTS + 1):
            self.assertTrue(self.run_round(llm(lost=['lost'])).ok)
            save_items(self.db, [item(f'x:{self.db.intel_item.count_documents({})}', text='good')])
        self.assertEqual(self.attempts()['x:lost'], 0)
        self.assertEqual((self.run_round(llm()).ok, self.item('x:lost').ann is None), (True, False))

    def test_a_rejected_request_costs_an_attempt_only_when_others_are_answered(self):
        save_items(self.db, [item('x:bad', text='bad'), item('x:good', 1, text='good')])
        client = llm(match='good')
        self.assertEqual((self.run_round(client).ok, self.attempts()), (True, {'x:bad': 1, 'x:good': 0}))
        result = self.run_round(client)
        self.assertEqual((result.errors, self.attempts()['x:bad']), (['fake: no fixture for annotate'], 1))

    def test_a_post_that_is_always_rejected_is_given_up_behind_answered_ones(self):
        save_items(self.db, [item('x:bad', 1, text='bad')])
        with mock.patch.object(annotate, 'AT_ONCE', 1):
            for n in range(MAX_ATTEMPTS):
                save_items(self.db, [item(f'x:{n}', text='good')])
                self.assertEqual(self.run_round(llm(match='good')).errors, [])
        self.assertEqual((self.attempts()['x:bad'], self.run_round(llm(match='good')).errors), (MAX_ATTEMPTS, []))

    def test_slow_answers_leave_the_rest_for_the_next_round(self):
        save_items(self.db, [item(f'x:{n}', n) for n in range(3)])
        for clock, saved, note in (([0, 0, LONGEST_S], 1, [SLOW_NOTE]), ([0, 0, LONGEST_S - 1], 2, [])):
            with mock.patch.object(annotate, 'AT_ONCE', 1), \
                    mock.patch.object(annotate, 'time', mock.Mock(monotonic=mock.Mock(side_effect=clock))):
                result = self.run_round(llm())
            self.assertEqual((result.ok, result.saved, result.skipped), (True, saved, note))

    def test_an_outage_that_begins_during_a_round_ends_it(self):
        save_items(self.db, [item(f'x:{n}', n, text='good' if n == 0 else 'lost') for n in range(5)])
        client = llm(lost=['lost'])
        with mock.patch.object(annotate, 'AT_ONCE', 1):
            result = self.run_round(client)
        self.assertEqual((result.ok, result.saved, len(client.requests)), (True, 1, 2))

    def test_an_outage_ends_the_round(self):
        save_items(self.db, [item(f'x:{n}', n) for n in range(5)])
        client = llm(match='never')
        with mock.patch.object(annotate, 'AT_ONCE', 2):
            self.assertFalse(self.run_round(client).ok)
        self.assertEqual((len(client.requests), set(self.attempts().values())), (2, {0}))

    def test_a_limit_keeps_the_rest_for_the_next_round(self):
        save_items(self.db, [item(f'x:{n}', n) for n in range(4)])
        for client, note, saved in ((llm(over_budget=['annotate']), 'over_budget', 0),
                                    (llm(available=False), 'unavailable', 0),
                                    (llm(rate_limit_after=1), 'rate_limited', 1), (llm(), None, 3)):
            with mock.patch.object(annotate, 'AT_ONCE', 2):
                result = self.run_round(client)
            self.assertEqual((result.ok, result.skipped, result.saved),
                             (True, [f'{note}; the rest waits for the next round'] if note else [], saved))
        self.assertEqual(set(self.attempts().values()), {0})

    def test_what_is_annotated_and_the_newest_first(self):
        save_items(self.db, [
            item('x:ok', 1), item('x:blank', text=' \n\t '), item('x:old', 60 * 24 * 15),
            item('x:unlinked', linked_at=None), item('rss:titled', text=' ', title='Headline only'),
            item('x:done', ann=annotation()), item('x:maxed', ann_attempts=MAX_ATTEMPTS), item('x:late', 9)])
        for expected in ({'rss:titled', 'x:ok'}, {'x:late'}, set()):
            before = {i.item_id for i in find(self.db, Item, {'ann': None})}
            with mock.patch.object(annotate, 'ITEMS_PER_ROUND', 2):
                self.run_round(llm())
            self.assertEqual(before - {i.item_id for i in find(self.db, Item, {'ann': None})}, expected)

    def test_items_are_annotated_side_by_side(self):
        save_items(self.db, [item(f'x:{n}', n) for n in range(4)])
        together = Barrier(4)

        def generate(purpose, schema, prompt, **_):
            together.wait(timeout=30)
            return LlmResult(Outcome.OK, schema.model_validate(out()), 'm', usage=TokenUsage())
        self.assertEqual(self.run_round(mock.Mock(generate=generate)).saved, 4)

    def test_without_the_ticker_universe_nothing_is_asked(self):
        save_items(self.db, [item('x:1')])
        client = llm()
        result = run_annotate_round(self.db, client, Linker([('AAPL', 'Apple Inc.')]))
        self.assertIn('universe', result.errors[0])
        self.assertEqual(client.requests, [])


if __name__ == '__main__':
    unittest.main()
