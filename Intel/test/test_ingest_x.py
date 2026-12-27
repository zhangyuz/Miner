"""X list collector (WP1.1). No network: twscrape is faked, its account pool is a temp SQLite file.

All ids, handles and cookies below are synthetic.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from contextlib import aclosing
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError
from celery.exceptions import SoftTimeLimitExceeded
from twscrape.queue_client import AbortReqError
from twscrape import AccountsPool, Media, NoAccountError, MediaPhoto, MediaVideo, TextLink, Tweet, User

from intel.config import DEFAULTS
from intel.config.defaults import XCfg
from intel import store
from intel.ingest import x as x_module
from intel.contracts import Item, Source, StageState, XAuthor, utcnow
from intel.ingest.x import (DISABLED, collect_list, make_api, parse_accounts, pool_db_path,
                            run_x_round, sync_accounts, tweet_authors, tweet_to_items)

from intel.ingest import x_query
from intel.ingest.x_query import OPERATION, PINNED

import _x_graphql as gql
from _intel_testdb import IntelDbTestCase

def table(query_id: str) -> bytes:
    return json.dumps([{'n': '1', 'exports': {'queryId': query_id, 'operationName': OPERATION,
                                              'operationType': 'query'}}]).encode()


RETIRED = 'Failed to get XClIdGen. See: https://github.com/vladkens/twscrape/issues/248'
NEW_ID = 'NewSynthQueryId_0123ab'
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'wp1.1')

LIST_ID = '1000000000000000001'
LIST_KEY = f'xlist:{LIST_ID}'
T0 = datetime(2026, 12, 11, 14, 30, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 11, 15, 0)


def make_user(handle='Synth_Alpha', followers=1200, blue=False, verified=False,
              avatar='https://pbs.example/avatar.jpg'):
    return User(id=7, id_str='7', url=f'https://x.com/{handle}', username=handle,
                displayname=f'{handle} display', rawDescription='', created=T0,
                followersCount=followers, friendsCount=1, statusesCount=1, favouritesCount=0,
                listedCount=0, mediaCount=0, location='', profileImageUrl=avatar,
                verified=verified, blue=blue)


def make_tweet(tweet_id: int, handle='Synth_Alpha', text=None, *, links=(), photos=(),
               video=False, quoted=None, quoted_id=None, retweeted=None, reply_to=None,
               user=None, minutes=0):
    media = Media(photos=[MediaPhoto(url=u) for u in photos],
                  videos=[MediaVideo(thumbnailUrl='https://pbs.example/thumb.jpg', variants=[],
                                     duration=1000)] if video else [])
    qid = quoted.id_str if quoted else quoted_id
    return Tweet(
        id=tweet_id, id_str=str(tweet_id), url=f'https://x.com/{handle or "i"}/status/{tweet_id}',
        date=T0 + timedelta(minutes=minutes), user=user or make_user(handle), lang='en',
        rawContent=text if text is not None else f'tweet {tweet_id}', replyCount=0,
        retweetCount=0, likeCount=0, quoteCount=0, bookmarkedCount=0,
        conversationId=tweet_id, conversationIdStr=str(tweet_id), hashtags=[], cashtags=[],
        mentionedUsers=[],
        links=[TextLink(url=u, text=None, tcourl='https://t.co/x') for u in links], media=media,
        quotedTweet=quoted, quotedTweetId=int(qid) if qid else None, quotedTweetIdStr=qid,
        retweetedTweet=retweeted,
        retweetedTweetId=retweeted.id if retweeted else None,
        retweetedTweetIdStr=retweeted.id_str if retweeted else None,
        inReplyToTweetId=int(reply_to) if reply_to else None,
        inReplyToTweetIdStr=str(reply_to) if reply_to else None)

# Synthetic burner accounts; the cookie values are markers the tests search error texts for.
SECRET_A, SECRET_B = 'tok_secret_aaaa', 'tok_secret_bbbb'
ACCOUNTS = json.dumps([
    {'username': 'burner_one', 'cookies': f'auth_token={SECRET_A}; ct0=ct0_secret_aaaa'},
    {'username': 'burner_two', 'cookies': {'auth_token': SECRET_B, 'ct0': 'ct0_secret_bbbb'}},
])


class TempPoolMixin:
    """``self.pool_db``: a twscrape account pool file in a temp dir removed after the test."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.pool_db = os.path.join(self._tmp.name, 'pool.db')

    def tearDown(self):
        self._tmp.cleanup()
        super().tearDown()


class FakeApi:
    """``list_timeline_raw`` like twscrape's: an async generator of GraphQL pages, which the
    collector parses with twscrape's real ``parse_tweets``.

    ``timelines`` maps list id -> list of page dicts, a list of tweet ids (one page of plain
    tweets in that order), or an exception raised after yielding ``fail_after`` pages.
    ``pool`` is set by tests that need account syncing.
    ``refused`` holds query ids X answers 'not found' (twscrape's pin among them: ``PINNED``); ``ops`` records
    the operation of every read past the pin.
    """

    def __init__(self, timelines=None, pool=None, fail_after=0, refused=()):
        self.timelines = timelines or {}
        self.pool = pool
        self.fail_after = fail_after
        self.refused = set(refused)
        self.calls: list[int] = []
        self.ops: list[str] = []
        self.pages_yielded: dict[int, int] = {}
        self.closed: dict[int, bool] = {}

    def _pages(self, list_id: int) -> list[dict]:
        script = self.timelines.get(str(list_id), [])
        if script and all(isinstance(x, int) for x in script):
            return [gql.ids_page(script)]
        return script

    async def list_timeline_raw(self, list_id: int, limit=-1, kv=None):
        async with aclosing(self._read(list_id, PINNED)) as pages:
            async for page in pages:
                yield page

    async def _gql_items(self, op, kv, ft=None, limit=-1, cursor_type='Bottom', toggles=None):
        self.ops.append(op)
        async with aclosing(self._read(int(kv['listId']), op.split('/')[0])) as pages:
            async for page in pages:
                yield page

    async def _read(self, list_id: int, query_id: str):
        if query_id in self.refused:
            raise AbortReqError(RETIRED)
        self.calls.append(list_id)
        self.pages_yielded[list_id] = 0
        self.closed[list_id] = False
        script = self.timelines.get(str(list_id), [])
        try:
            if isinstance(script, BaseException):
                for n in range(self.fail_after):
                    self.pages_yielded[list_id] += 1
                    yield gql.ids_page([9_000_000 + n])
                raise script
            for page in self._pages(list_id):
                self.pages_yielded[list_id] += 1
                yield page
        finally:
            self.closed[list_id] = True


def load_fixture(name: str) -> list[dict]:
    with open(os.path.join(FIXTURES, name), encoding='utf-8') as fh:
        return json.load(fh)['pages']


class TelemetryTest(unittest.TestCase):
    def test_importing_the_collector_turns_twscrape_telemetry_off(self):
        """twscrape posts usage events to PostHog unless TWS_TELEMETRY=0; the compose env sets
        it, but a dev or spike run outside the container must not report either."""
        env = {k: v for k, v in os.environ.items() if k not in ('TWS_TELEMETRY', 'DO_NOT_TRACK')}
        code = ('import os, intel.ingest.x; from twscrape import telemetry; '
                'print(os.environ.get("TWS_TELEMETRY"), telemetry._is_disabled())')
        out = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True,
                             text=True, check=True)
        self.assertEqual(out.stdout.split(), ['0', 'True'])


class XCfgTest(unittest.TestCase):
    def test_defaults_and_bad_ranges(self):
        self.assertEqual(DEFAULTS.x.page_limit, 400)
        self.assertEqual(DEFAULTS.x.start_jitter_s, (0.0, 20.0))
        self.assertEqual(DEFAULTS.x.list_jitter_s, (2.0, 6.0))
        for bad in ({'list_jitter_s': (5, 1)}, {'start_jitter_s': (-1, 2)}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                XCfg(**bad)


class MappingTest(unittest.TestCase):
    def test_tweet_to_items_maps_fields_and_originals(self):
        original = make_tweet(100, 'Synth_Gamma')
        quoting = make_tweet(200, 'Synth_Beta', quoted=original,
                             links=['https://example.com/a', 'https://example.com/a'],
                             photos=['https://pbs.example/p1.jpg'], video=True)
        retweet = make_tweet(300, 'Synth_Alpha', 'RT @Synth_Beta: tweet 200', retweeted=quoting,
                             minutes=5)
        items = tweet_to_items(retweet, LIST_ID, LIST_KEY, NOW)
        self.assertEqual([i.item_id for i in items], ['x:300', 'x:200', 'x:100'])
        self.assertTrue(all(isinstance(i, Item) for i in items))
        rt, qt, orig = items
        self.assertEqual(rt.retweeted_id, 'x:200')
        self.assertIsNone(rt.quoted_id)
        self.assertEqual(qt.quoted_id, 'x:100')
        self.assertEqual(rt.author, 'synth_alpha')
        self.assertEqual(rt.source_key, 'x:synth_alpha')
        self.assertEqual(qt.source_key, 'x:synth_beta')
        self.assertEqual(rt.kind, 'tweet')
        self.assertEqual(rt.text, 'RT @Synth_Beta: tweet 200')
        self.assertEqual(rt.url, 'https://x.com/Synth_Alpha/status/300')
        self.assertEqual(rt.lang, 'en')
        self.assertEqual(qt.links, ['https://example.com/a'])
        self.assertEqual(qt.media, ['https://pbs.example/p1.jpg'])
        self.assertEqual(rt.published_at, datetime(2026, 12, 11, 14, 35))
        self.assertIsNone(rt.published_at.tzinfo)
        self.assertEqual(rt.fetched_at, NOW)
        self.assertTrue(all(i.list_ids == [LIST_ID] for i in items))

    def test_reply_and_missing_referenced_tweet_ids(self):
        tweet = make_tweet(500, reply_to=499, quoted_id='450')
        items = tweet_to_items(tweet, LIST_ID, LIST_KEY, NOW)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].reply_to_id, 'x:499')
        self.assertEqual(items[0].quoted_id, 'x:450')

    def test_tweet_without_handle_uses_list_key(self):
        tweet = make_tweet(600, handle='')
        [item] = tweet_to_items(tweet, LIST_ID, LIST_KEY, NOW)
        self.assertEqual(item.author, '')
        self.assertEqual(item.source_key, LIST_KEY)
        self.assertEqual(tweet_authors(tweet, NOW), [])

    def test_tweet_authors_lowercased_and_verified(self):
        quoted = make_tweet(100, user=make_user('Synth_Gamma', followers=5, blue=True))
        tweet = make_tweet(200, quoted=quoted)
        authors = tweet_authors(tweet, NOW)
        self.assertTrue(all(isinstance(a, XAuthor) for a in authors))
        self.assertEqual([(a.username, a.followers, a.verified) for a in authors],
                         [('synth_alpha', 1200, False), ('synth_gamma', 5, True)])
        self.assertEqual(authors[0].display_name, 'Synth_Alpha display')
        self.assertEqual(authors[0].updated_at, NOW)

    def test_placeholder_author_is_not_an_xauthor(self):
        # twscrape's placeholder for an author X sent without a profile: counts 0, no avatar.
        placeholder = make_user('Synth_Gamma', followers=0, avatar='')
        tweet = make_tweet(200, quoted=make_tweet(100, user=placeholder))
        self.assertEqual([a.username for a in tweet_authors(tweet, NOW)], ['synth_alpha'])
        self.assertEqual(tweet_to_items(tweet, LIST_ID, LIST_KEY, NOW)[1].author, 'synth_gamma')


class CollectTest(unittest.TestCase):
    def collect(self, timelines, cursor, page_limit=400):
        api = FakeApi(timelines)
        got = asyncio.run(collect_list(api, LIST_ID, cursor, page_limit))
        self.overflow = got.overflow
        return api, [t.id for t in got.new], got.seen, got.newest

    def test_collect_stops_at_cursor_comparing_ints(self):
        api, new, seen, newest = self.collect(
            {LIST_ID: [gql.ids_page([1000, 999, 998]), gql.ids_page([997])]}, '999')
        self.assertEqual(new, [1000])
        self.assertEqual((seen, newest), (3, '1000'))
        self.assertEqual(api.pages_yielded[int(LIST_ID)], 1)     # never asks for page 2
        self.assertTrue(api.closed[int(LIST_ID)])

    def test_collect_pages_until_the_cursor(self):
        api, new, _, newest = self.collect(
            {LIST_ID: [gql.ids_page([1010, 1009]), gql.ids_page([1008, 999]),
                       gql.ids_page([998])]}, '1000')
        self.assertEqual((new, newest), ([1010, 1009, 1008], '1010'))
        self.assertEqual(api.pages_yielded[int(LIST_ID)], 2)

    def test_quote_of_an_older_list_tweet_loses_nothing(self):
        # twscrape yields [1005, 990, 1004, 1003, 989]: the quoted 990 comes early.
        _, new, _, newest = self.collect({LIST_ID: load_fixture('quote_of_older_list_tweet.json')},
                                         '1000')
        self.assertEqual((new, newest), ([1005, 1004, 1003], '1005'))

    def test_conversation_module_parent_loses_nothing(self):
        # twscrape yields [1006, 980, 1005, 1004, 999]: the old parent sits before its reply.
        _, new, _, newest = self.collect({LIST_ID: load_fixture('list_conversation_module.json')},
                                         '1000')
        self.assertEqual((new, newest), ([1006, 1005, 1004], '1006'))

    def test_conversation_module_at_page_bottom_reads_next_page(self):
        # Page 1 ends with a module [970 parent, 1008 reply]: its place is the reply's, so the
        # cursor is not reached yet and page 2 still holds 1003.
        api, new, _, _ = self.collect(
            {LIST_ID: load_fixture('conversation_module_at_page_bottom.json')}, '1000')
        self.assertEqual(new, [1010, 1008, 1003])
        self.assertEqual(api.pages_yielded[int(LIST_ID)], 2)

    def test_collect_first_run_reads_up_to_page_limit(self):
        api, new, _, newest = self.collect(
            {LIST_ID: [gql.ids_page([15, 14, 13]), gql.ids_page([12, 11])]}, None, page_limit=3)
        self.assertEqual((new, newest), ([15, 14, 13], '15'))
        self.assertEqual(api.pages_yielded[int(LIST_ID)], 1)

    def test_page_limit_before_the_cursor_is_flagged(self):
        pages = [gql.ids_page([1010, 1009]), gql.ids_page([1008, 1007]), gql.ids_page([999])]
        api, new, _, newest = self.collect({LIST_ID: pages}, '1000', page_limit=3)
        self.assertEqual((new, newest, self.overflow), ([1010, 1009, 1008, 1007], '1010', True))
        self.assertEqual(api.pages_yielded[int(LIST_ID)], 2)
        self.collect({LIST_ID: pages}, '1008', page_limit=3)       # cursor reached on page 2
        self.assertFalse(self.overflow)
        self.collect({LIST_ID: pages}, None, page_limit=3)         # first run: limit expected
        self.assertFalse(self.overflow)

    def test_tweets_repeated_across_pages_counted_once(self):
        _, new, seen, _ = self.collect(
            {LIST_ID: [gql.ids_page([1003, 1002]), gql.ids_page([1002, 1001, 999])]}, '1000')
        self.assertEqual((new, seen), ([1003, 1002, 1001], 4))

    def test_collect_nothing_new_keeps_cursor(self):
        api, new, seen, newest = self.collect(
            {LIST_ID: [gql.ids_page([50, 49]), gql.ids_page([48])]}, '50')
        self.assertEqual((new, seen, newest), ([], 2, '50'))
        self.assertEqual(api.pages_yielded[int(LIST_ID)], 1)

    def test_collect_empty_timeline(self):
        _, new, seen, newest = self.collect({}, '7')
        self.assertEqual((new, seen, newest), ([], 0, '7'))


class AccountsTest(TempPoolMixin, unittest.TestCase):
    def test_parse_accounts_formats(self):
        accounts, errors = parse_accounts(ACCOUNTS)
        self.assertEqual(errors, [])
        self.assertEqual(accounts, {
            'burner_one': {'auth_token': SECRET_A, 'ct0': 'ct0_secret_aaaa'},
            'burner_two': {'auth_token': SECRET_B, 'ct0': 'ct0_secret_bbbb'}})
        for raw in (None, '', '  ', '[]'):
            with self.subTest(raw=raw):
                self.assertEqual(parse_accounts(raw), ({}, []))

    def test_bad_account_entries_reported_without_values(self):
        cases = {
            '{not json': 'INTEL_X_ACCOUNTS',
            json.dumps({'username': 'burner_one', 'cookies': f'auth_token={SECRET_A}'}):
                'INTEL_X_ACCOUNTS',
            json.dumps([f'auth_token={SECRET_A}']): 'INTEL_X_ACCOUNTS[0]',
            json.dumps([{'cookies': f'auth_token={SECRET_A}; ct0=c'}]): 'INTEL_X_ACCOUNTS[0]',
            json.dumps([{'username': 'burner_one'}]): 'INTEL_X_ACCOUNTS[0]',
            json.dumps([{'username': 'burner_one', 'cookies': f'auth_token={SECRET_A}'}]):
                'INTEL_X_ACCOUNTS[0]',
            json.dumps([{'username': 'burner_one', 'cookies': f'auth_token={SECRET_A}; ct0=c'},
                        {'username': 'burner_one', 'cookies': f'auth_token={SECRET_B}; ct0=c'}]):
                'INTEL_X_ACCOUNTS[1]',
        }
        for raw, where in cases.items():
            with self.subTest(raw=raw):
                accounts, errors = parse_accounts(raw)
                self.assertEqual(len(errors), 1, errors)
                self.assertTrue(errors[0].startswith(where), errors)
                self.assertNotIn(SECRET_A, errors[0])
                self.assertNotIn(SECRET_B, errors[0])
                self.assertNotIn('burner_one', errors[0])
        accounts, _ = parse_accounts(json.dumps(
            [{'username': 'burner_one'}, json.loads(ACCOUNTS)[1]]))
        self.assertEqual(list(accounts), ['burner_two'])

    def test_sync_accounts_adds_updates_and_removes(self):
        pool = AccountsPool(self.pool_db)
        accounts, _ = parse_accounts(ACCOUNTS)

        async def scenario():
            await sync_accounts(pool, accounts)
            got = {a.username: a for a in await pool.get_all()}
            self.assertEqual(set(got), {'burner_one', 'burner_two'})
            self.assertTrue(all(a.active for a in got.values()))
            self.assertEqual(got['burner_two'].cookies['auth_token'], SECRET_B)

            # twscrape marked it inactive (banned/expired): the same cookies must not revive it.
            await pool.mark_inactive('burner_one', '(32) Could not authenticate you')
            await sync_accounts(pool, accounts)
            self.assertFalse((await pool.get('burner_one')).active)

            # The user pastes fresh cookies: reactivated.
            fresh = dict(accounts, burner_one={'auth_token': 'tok_new', 'ct0': 'ct0_new'})
            await sync_accounts(pool, fresh)
            one = await pool.get('burner_one')
            self.assertTrue(one.active)
            self.assertEqual(one.cookies['auth_token'], 'tok_new')

            # Removed from the env: removed from the pool.
            await sync_accounts(pool, {'burner_one': fresh['burner_one']})
            self.assertEqual([a.username for a in await pool.get_all()], ['burner_one'])

        asyncio.run(scenario())

    def test_make_api_fails_fast_without_accounts(self):
        path = os.path.join(self._tmp.name, 'sub', 'dir', 'pool.db')
        api = make_api(path)
        self.assertTrue(os.path.isdir(os.path.dirname(path)))
        with self.assertRaises(NoAccountError):
            asyncio.run(api.pool.get_for_queue_or_wait('ListLatestTweetsTimeline'))

    def test_pool_db_path_env_overrides_config(self):
        self.assertEqual(pool_db_path(DEFAULTS, {}),
                         os.path.expanduser('~/intel/x_accounts.db'))
        self.assertEqual(pool_db_path(DEFAULTS, {'INTEL_X_POOL_DB': '/data/x.db'}), '/data/x.db')
        self.assertEqual(pool_db_path(DEFAULTS, {'INTEL_X_POOL_DB': ' '}),
                         os.path.expanduser('~/intel/x_accounts.db'))


LIST2_ID = '1000000000000000002'
LIST2_KEY = f'xlist:{LIST2_ID}'
ENV = {'INTEL_X_ACCOUNTS': ACCOUNTS}


async def no_sleep(_seconds):
    return None


class RoundTest(TempPoolMixin, IntelDbTestCase):
    def setUp(self):
        super().setUp()
        x_query.record_check(self.db, None, utcnow())

    def add_list(self, key, cursor=None, enabled=True, minutes=0):
        store.upsert(self.db, Source(key=key, kind='x_list', name='synthetic list', cursor=cursor,
                                     enabled=enabled, added_at=T0 + timedelta(minutes=minutes)))

    def fake_api(self, timelines, **kw):
        return FakeApi(timelines, pool=AccountsPool(self.pool_db), **kw)

    def run_round(self, api, settings=DEFAULTS, environ=ENV, sleep=no_sleep, fetch=None):
        self.factory_paths = []

        def factory(path):
            self.factory_paths.append(path)
            return api

        self.fetch = mock.Mock(side_effect=fetch if callable(fetch) or isinstance(fetch, Exception)
                               else None, return_value=fetch)
        return run_x_round(self.db, settings, factory, environ=environ, sleep=sleep, fetch=self.fetch)

    def cursor(self, key):
        return store.get(self.db, Source, key=key).cursor

    def test_round_saves_new_tweets_and_advances_cursor(self):
        self.add_list(LIST_KEY, cursor='10')
        api = self.fake_api({LIST_ID: [gql.page([
            gql.entry(gql.tweet(12, quoted=gql.tweet(5, 'synth_gamma'))),
            gql.entry(gql.tweet(11, 'synth_beta')), gql.entry(gql.tweet(10))])]})
        result = self.run_round(api)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.saved, 3)                       # 12, its quoted 5, 11
        self.assertEqual(self.cursor(LIST_KEY), '12')
        items = store.find(self.db, Item, {}, sort=[('item_id', 1)])
        self.assertEqual([i.item_id for i in items], ['x:11', 'x:12', 'x:5'])
        self.assertTrue(all(i.list_ids == [LIST_ID] for i in items))
        self.assertEqual(sorted(a.username for a in store.find(self.db, XAuthor, {})),
                         ['synth_alpha', 'synth_beta', 'synth_gamma'])
        self.assertEqual(len(self.factory_paths), 1)
        self.assertEqual(len(asyncio.run(api.pool.get_all())), 2)

    def test_placeholder_author_does_not_overwrite_reach(self):
        self.add_list(LIST_KEY)
        store.upsert(self.db, XAuthor(username='synth_gamma', display_name='Gamma',
                                      followers=5000, verified=True, updated_at=NOW))
        quoted = gql.tweet(990, 'synth_gamma', profile=False)     # placeholder via permalink
        api = self.fake_api({LIST_ID: [gql.page([gql.entry(gql.tweet(1005, quoted=quoted))])]})
        result = self.run_round(api)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(store.get(self.db, Item, item_id='x:990').author, 'synth_gamma')
        gamma = store.get(self.db, XAuthor, username='synth_gamma')
        self.assertEqual((gamma.followers, gamma.verified, gamma.display_name),
                         (5000, True, 'Gamma'))

    def test_round_twice_saves_nothing_new_and_merges_lists(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: [77], LIST2_ID: [77]})
        first = self.run_round(api)
        self.assertEqual((first.ok, first.saved), (True, 1))
        [item] = store.find(self.db, Item, {})
        self.assertEqual(item.list_ids, [LIST_ID, LIST2_ID])
        second = self.run_round(api)
        self.assertEqual((second.ok, second.saved, second.errors), (True, 0, []))
        self.assertEqual((self.cursor(LIST_KEY), self.cursor(LIST2_KEY)), ('77', '77'))

    def test_empty_timeline_fails_the_list_but_not_the_others(self):
        self.add_list(LIST_KEY, cursor='3')
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: [], LIST2_ID: [40]})
        with self.assertLogs(x_module.log, level='WARNING') as logs:
            result = self.run_round(api)
        self.assertEqual((result.ok, result.errors, result.skipped),
                         (True, [], [x_module.LIST_FAILED_NOTE]))
        self.assertIn(f'{LIST_KEY}: empty timeline', '\n'.join(logs.output))
        self.assertEqual(result.saved, 1)
        self.assertEqual((self.cursor(LIST_KEY), self.cursor(LIST2_KEY)), ('3', '40'))

    def test_every_list_failing_fails_the_round(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: [], LIST2_ID: RuntimeError('boom')})
        result = self.run_round(api)
        self.assertFalse(result.ok)
        self.assertEqual([e.split(': ')[0] for e in result.errors], [LIST_KEY, LIST2_KEY])

    def test_list_exception_does_not_advance_cursor(self):
        self.add_list(LIST_KEY, cursor='10')
        api = self.fake_api({LIST_ID: RuntimeError('boom')}, fail_after=1)
        result = self.run_round(api)
        self.assertFalse(result.ok)
        self.assertIn(LIST_KEY, result.errors[0])
        self.assertIn('boom', result.errors[0])
        self.assertEqual(self.cursor(LIST_KEY), '10')
        self.assertEqual(store.find(self.db, Item, {}), [])

    def test_no_active_account_fails_fast_and_stops_round(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: NoAccountError('No account available for queue x'),
                             LIST2_ID: [40]})
        result = self.run_round(api)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.errors), 1)
        self.assertIn(LIST_KEY, result.errors[0])
        self.assertIn('2 of 2 accounts active', result.errors[0])
        self.assertIn('rate-limited', result.errors[0])
        self.assertNotIn('paste fresh cookies', result.errors[0])
        self.assertEqual(api.calls, [int(LIST_ID)])
        self.assertIsNone(self.cursor(LIST2_KEY))

    def test_all_accounts_inactive_asks_for_fresh_cookies(self):
        self.add_list(LIST_KEY)
        pool = AccountsPool(self.pool_db)

        async def dead_pool():
            await sync_accounts(pool, parse_accounts(ACCOUNTS)[0])
            await pool.mark_inactive('burner_one', '(32) Could not authenticate you')
            await pool.mark_inactive('burner_two', '(64) Your account is suspended')

        asyncio.run(dead_pool())
        api = self.fake_api({LIST_ID: NoAccountError('No account available for queue x')})
        result = self.run_round(api)                      # same cookies: stay inactive
        self.assertFalse(result.ok)
        [msg] = result.errors
        self.assertIn('0 of 2 accounts active', msg)
        self.assertIn('inactive: burner_one, burner_two', msg)
        self.assertIn('paste fresh cookies into INTEL_X_ACCOUNTS', msg)
        for secret in (SECRET_A, SECRET_B, 'ct0_secret'):
            self.assertNotIn(secret, msg)

    def test_disabled_without_accounts(self):
        self.add_list(LIST_KEY)
        for environ in ({}, {'INTEL_X_ACCOUNTS': ''}, {'INTEL_X_ACCOUNTS': '[]'}):
            with self.subTest(environ=environ):
                result = self.run_round(self.fake_api({}), environ=environ)
                self.assertEqual((result.ok, result.saved, result.errors, result.skipped),
                                 (True, 0, [], [DISABLED]))
                self.assertEqual(self.factory_paths, [])

    def test_only_bad_accounts_fails_without_api(self):
        self.add_list(LIST_KEY)
        result = self.run_round(self.fake_api({}),
                                environ={'INTEL_X_ACCOUNTS': json.dumps([{'username': 'b'}])})
        self.assertFalse(result.ok)
        self.assertEqual(result.errors, ['INTEL_X_ACCOUNTS[0]: missing cookies'])
        self.assertEqual(self.factory_paths, [])

    def test_bad_entry_reported_but_valid_accounts_run(self):
        self.add_list(LIST_KEY)
        entries = json.loads(ACCOUNTS) + [{'username': 'b'}]
        api = self.fake_api({LIST_ID: [8]})
        with self.assertLogs(x_module.log, level='WARNING') as logs:
            result = self.run_round(api, environ={'INTEL_X_ACCOUNTS': json.dumps(entries)})
        self.assertEqual((result.ok, result.errors, result.skipped),
                         (True, [], [x_module.ACCOUNT_ENTRY_NOTE]))
        self.assertIn('INTEL_X_ACCOUNTS[2]: missing cookies', '\n'.join(logs.output))
        self.assertEqual((result.saved, self.cursor(LIST_KEY)), (1, '8'))

    def test_no_enabled_lists_is_ok(self):
        self.add_list(LIST_KEY, enabled=False)
        store.upsert(self.db, Source(key='rss:synthetic', kind='rss', name='feed', added_at=T0))
        result = self.run_round(self.fake_api({LIST_ID: [1]}))
        self.assertEqual((result.ok, result.saved, result.errors), (True, 0, []))
        self.assertEqual(self.factory_paths, [])

    def test_jitter_before_and_between_lists_uses_config(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        slept = []

        async def sleep(seconds):
            slept.append(seconds)

        settings = DEFAULTS.model_copy(
            update={'x': XCfg(start_jitter_s=(1.5, 1.5), list_jitter_s=(4.0, 4.0))})
        api = self.fake_api({LIST_ID: [1], LIST2_ID: [2]})
        result = self.run_round(api, settings=settings, sleep=sleep)
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(slept, [1.5, 4.0])

    def test_non_numeric_list_id_fails_that_list(self):
        self.add_list('xlist:not-a-number')
        self.add_list(LIST_KEY, minutes=1)
        api = self.fake_api({LIST_ID: [9]})
        with self.assertLogs(x_module.log, level='WARNING') as logs:
            result = self.run_round(api)
        self.assertEqual((result.ok, result.skipped), (True, [x_module.LIST_FAILED_NOTE]))
        self.assertIn('xlist:not-a-number', '\n'.join(logs.output))
        self.assertEqual(self.cursor(LIST_KEY), '9')

    def test_unmappable_tweet_is_skipped_and_reported_not_blocking(self):
        self.add_list(LIST_KEY, cursor='10')
        api = self.fake_api({LIST_ID: [13, 12, 10]})
        real = x_module.tweet_to_items

        def poisoned(tweet, *args):
            if tweet.id == 13:
                raise ValueError('synthetic mapping failure')
            return real(tweet, *args)

        with mock.patch.object(x_module, 'tweet_to_items', poisoned), \
                self.assertLogs(x_module.log, level='WARNING') as logs:
            result = self.run_round(api)
        self.assertEqual((result.ok, result.errors, result.skipped),
                         (True, [], [x_module.TWEET_SKIPPED_NOTE]))
        self.assertIn(f'{LIST_KEY}: tweet 13 skipped', '\n'.join(logs.output))
        self.assertEqual(result.saved, 1)
        self.assertEqual(self.cursor(LIST_KEY), '13')

    def test_page_limit_overflow_is_a_note_not_a_failure(self):
        self.add_list(LIST_KEY, cursor='1000')
        settings = DEFAULTS.model_copy(update={'x': XCfg(page_limit=2)})
        api = self.fake_api({LIST_ID: [gql.ids_page([1010, 1009]), gql.ids_page([1008])]})
        result = self.run_round(api, settings=settings)
        self.assertTrue(result.ok)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.skipped, [
            f'{LIST_KEY}: page limit 2 reached before the cursor; older new tweets skipped'])
        self.assertEqual((result.saved, self.cursor(LIST_KEY)), (2, '1010'))

    def test_soft_time_limit_ends_the_round(self):
        from celery.exceptions import SoftTimeLimitExceeded
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: SoftTimeLimitExceeded(), LIST2_ID: [40]})
        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_round(api)
        self.assertEqual(api.calls, [int(LIST_ID)])

    def test_a_retired_query_id_is_replaced_by_xs_current_one(self):
        self.add_list(LIST_KEY, cursor='10')
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: [12, 11], LIST2_ID: [40]}, refused={PINNED})
        result = self.run_round(api, fetch=table(NEW_ID))
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.saved, 3)
        self.assertEqual((self.cursor(LIST_KEY), self.cursor(LIST2_KEY)), ('12', '40'))
        self.assertEqual(api.ops, [f'{NEW_ID}/{OPERATION}'] * 2)
        self.fetch.assert_called_once()
        [note] = result.skipped
        self.assertIn(f'X retired the list query id {PINNED}; now {NEW_ID}', note)
        self.assertEqual(x_query.query_id_in_use(self.db), NEW_ID)
        self.run_round(api, fetch=table(NEW_ID))
        self.fetch.assert_not_called()

    def test_a_refusal_of_xs_current_id_names_request_signing(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: [12], LIST2_ID: [40]}, refused={PINNED})
        result = self.run_round(api, fetch=table(PINNED))
        self.assertFalse(result.ok)
        self.assertEqual(len(result.errors), 2)
        self.assertIn(f"X answered 'not found' to the list request although {PINNED} is X's current "
                      'query id', result.errors[0])
        self.assertIn('x-client-transaction-id', result.errors[0])
        self.assertNotIn('XClIdGen', ' '.join(result.errors))
        self.fetch.assert_called_once()
        self.assertEqual(x_query.query_id_in_use(self.db), PINNED)

    def test_an_unreadable_table_says_the_id_is_probably_retired(self):
        self.add_list(LIST_KEY)
        api = self.fake_api({LIST_ID: [12]}, refused={PINNED})
        result = self.run_round(api, fetch=TimeoutError('response not complete within 60 s'))
        self.assertFalse(result.ok)
        [error] = result.errors
        self.assertIn(f'query id {PINNED} is probably retired', error)
        self.assertIn('TimeoutError', error)

    def test_a_current_id_that_is_refused_too_is_not_kept(self):
        self.add_list(LIST_KEY, cursor='10')
        api = self.fake_api({LIST_ID: [12]}, refused={PINNED, NEW_ID})
        result = self.run_round(api, fetch=table(NEW_ID))
        self.assertFalse(result.ok)
        self.assertIn(f'refused {NEW_ID} as well', result.errors[0])
        self.assertEqual((x_query.query_id_in_use(self.db), self.cursor(LIST_KEY)), (PINNED, '10'))

    def published(self):
        return store.get(self.db, StageState, name=x_query.CHECK_STATE).data['published']

    def test_a_newer_id_found_by_the_weekly_check_is_logged(self):
        self.add_list(LIST_KEY)
        for published, logged in ((NEW_ID, True), (PINNED, False)):
            x_query.record_check(self.db, None, utcnow() - timedelta(days=DEFAULTS.x.query_check_days))
            with self.subTest(published), self.assertLogs(x_module.log, level='INFO') as logs:
                x_module.log.info('round')
                self.run_round(self.fake_api({LIST_ID: [12]}), fetch=table(published))
            self.assertEqual(f"X's current list query id is {NEW_ID}" in '\n'.join(logs.output), logged)

    def test_the_round_looks_up_xs_current_id_once_a_week(self):
        self.add_list(LIST_KEY)
        x_query.record_check(self.db, None, utcnow() - timedelta(days=DEFAULTS.x.query_check_days))
        result = self.run_round(self.fake_api({LIST_ID: [12]}), fetch=table(NEW_ID))
        self.assertTrue(result.ok, result.errors)
        self.fetch.assert_called_once()
        self.assertEqual(self.published(), NEW_ID)
        self.assertEqual(x_query.query_id_in_use(self.db), PINNED)
        self.run_round(self.fake_api({LIST_ID: [12]}), fetch=table(NEW_ID))
        self.fetch.assert_not_called()

    def test_a_lookup_after_a_refusal_is_the_weekly_check_too(self):
        self.add_list(LIST_KEY)
        x_query.record_check(self.db, None, utcnow() - timedelta(days=DEFAULTS.x.query_check_days))
        self.run_round(self.fake_api({LIST_ID: [12]}, refused={PINNED}), fetch=table(NEW_ID))
        self.fetch.assert_called_once()
        self.assertEqual(self.published(), NEW_ID)

    def test_a_switch_replaces_the_id_the_weekly_check_saw(self):
        self.add_list(LIST_KEY)
        x_query.record_check(self.db, 'EarlierSynthQueryId_1', utcnow())
        self.run_round(self.fake_api({LIST_ID: [12]}, refused={PINNED}), fetch=table(NEW_ID))
        self.assertEqual(self.published(), NEW_ID)
        self.assertEqual(x_query.query_id_in_use(self.db), NEW_ID)

    def test_the_table_is_read_where_the_soft_time_limit_can_stop_it(self):
        self.add_list(LIST_KEY)
        threads = []

        def fetch(url, cfg):
            threads.append(threading.current_thread())
            return table(NEW_ID)
        self.run_round(self.fake_api({LIST_ID: [12]}, refused={PINNED}), fetch=fetch)
        self.assertEqual(threads, [threading.main_thread()])

    def test_any_failure_of_the_weekly_check_does_not_fail_the_round(self):
        self.add_list(LIST_KEY)
        x_query.record_check(self.db, None, utcnow() - timedelta(days=DEFAULTS.x.query_check_days))
        with mock.patch.object(x_query, 'published_query_id', side_effect=TypeError('unhashable')), \
                self.assertLogs(x_module.log, level='WARNING'):
            result = self.run_round(self.fake_api({LIST_ID: [12]}), fetch=table(NEW_ID))
        self.assertEqual((result.ok, result.saved), (True, 1))

    def test_an_unreadable_table_in_the_weekly_check_does_not_fail_the_round(self):
        self.add_list(LIST_KEY)
        x_query.record_check(self.db, NEW_ID, utcnow() - timedelta(days=DEFAULTS.x.query_check_days))
        with self.assertLogs(x_module.log, level='WARNING') as logs:
            result = self.run_round(self.fake_api({LIST_ID: [12]}), fetch=TimeoutError('slow'))
        self.assertEqual((result.ok, result.saved), (True, 1))
        self.assertIn('weekly query id check: query table: TimeoutError: slow', '\n'.join(logs.output))
        self.assertIsNone(self.published())
        self.assertFalse(x_query.check_due(self.db, DEFAULTS, utcnow()))

    def test_a_refusal_after_the_switch_names_the_new_id(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: [12], LIST2_ID: AbortReqError(RETIRED)}, refused={PINNED})
        with self.assertLogs(x_module.log, level='WARNING') as logs:
            result = self.run_round(api, fetch=table(NEW_ID))
        self.assertIn(x_module.LIST_FAILED_NOTE, result.skipped)
        self.assertIn(f"{LIST2_KEY}: X answered 'not found' to the list request under query id {NEW_ID}",
                      '\n'.join(logs.output))
        self.fetch.assert_called_once()
        self.assertEqual(x_query.query_id_in_use(self.db), NEW_ID)
        self.assertIn(f'now {NEW_ID}', ' '.join(result.skipped))

    def test_another_error_under_the_new_id_costs_only_that_list(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        api = self.fake_api({LIST_ID: TimeoutError('slow'), LIST2_ID: [40]}, refused={PINNED})
        with self.assertLogs(x_module.log, level='WARNING'):
            result = self.run_round(api, fetch=table(NEW_ID))
        self.assertEqual((result.ok, result.saved), (True, 1))
        self.assertEqual(x_query.query_id_in_use(self.db), NEW_ID)

    def test_an_id_that_never_read_a_list_is_not_kept(self):
        self.add_list(LIST_KEY)
        api = self.fake_api({LIST_ID: TimeoutError('slow')}, refused={PINNED})
        result = self.run_round(api, fetch=table(NEW_ID))
        self.assertFalse(result.ok)
        self.assertEqual(result.skipped, [])
        self.assertEqual(x_query.query_id_in_use(self.db), PINNED)

    def test_an_unreadable_table_is_downloaded_once_a_round(self):
        self.add_list(LIST_KEY)
        self.add_list(LIST2_KEY, minutes=1)
        x_query.record_check(self.db, None, utcnow() - timedelta(days=DEFAULTS.x.query_check_days))
        self.run_round(self.fake_api({LIST_ID: [12], LIST2_ID: [40]}, refused={PINNED}), fetch=TimeoutError('slow'))
        self.fetch.assert_called_once()
        self.assertFalse(x_query.check_due(self.db, DEFAULTS, utcnow()))

    def test_the_soft_time_limit_is_not_taken_for_an_unreadable_table(self):
        for refused in ({PINNED}, set()):
            with self.subTest(refused=refused):
                self.add_list(LIST_KEY)
                x_query.record_check(self.db, None, utcnow() - timedelta(days=DEFAULTS.x.query_check_days))
                with self.assertRaises(SoftTimeLimitExceeded):
                    self.run_round(self.fake_api({LIST_ID: [12]}, refused=refused),
                                   fetch=SoftTimeLimitExceeded())

    def test_other_aborts_do_not_look_up_the_id(self):
        self.add_list(LIST_KEY)
        api = self.fake_api({LIST_ID: AbortReqError('Blocked by Cloudflare: 403 - x')})
        result = self.run_round(api, fetch=table(NEW_ID))
        self.assertFalse(result.ok)
        self.assertIn('Blocked by Cloudflare', result.errors[0])
        self.fetch.assert_not_called()

    def test_long_error_truncated(self):
        self.add_list(LIST_KEY)
        api = self.fake_api({LIST_ID: RuntimeError('y' * 5000)})
        result = self.run_round(api)
        self.assertEqual(len(result.errors[0]), DEFAULTS.x.max_error_chars)


if __name__ == '__main__':
    unittest.main()
