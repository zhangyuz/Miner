from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
from unittest import mock

from celery.exceptions import SoftTimeLimitExceeded
from twscrape import AccountsPool, Media, MediaPhoto, MediaVideo, NoAccountError, TextLink, Tweet, User
from twscrape.models import parse_tweets
from twscrape.queue_client import AbortReqError

from intel.config import DEFAULTS
from intel.contracts import Item, Source, XAuthor
from intel.ingest import x
from intel.ingest.x import (ACCOUNT_ENTRY_NOTE, DISABLED, LIST_FAILED_NOTE, TWEET_SKIPPED_NOTE, collect_list, make_api,
                            parse_accounts, run_x_round, sync_accounts, tweet_authors, tweet_originals, tweet_to_items)
from intel.ingest.x_query import OPERATION, PINNED, query_id_in_use
from intel.ingest.x_reach import NOT_READ_NOTE, id_at, own_numbers
from intel.originals import Original, Reach, Reading
from intel.store import find, get, upsert

import _x_graphql as gql
from _intel_testdb import IntelDbTestCase
from test_x_query import NEW_ID, operation, table

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'wp1.1')
T0 = datetime(2026, 12, 11, 14, 30, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 11, 15, 0)
FIRST, SECOND = '1000000000000000001', '1000000000000000002'
FIRST_KEY, SECOND_KEY = f'xlist:{FIRST}', f'xlist:{SECOND}'
SECRET_A, SECRET_B = 'tok_secret_aaaa', 'tok_secret_bbbb'
ACCOUNTS = [{'username': 'account_one', 'cookies': f'auth_token={SECRET_A}; ct0=ct0_secret_aaaa'},
            {'username': 'account_two', 'cookies': {'auth_token': SECRET_B, 'ct0': 'ct0_secret_bbbb'}}]


def user(handle: str, followers=1200, avatar='https://pbs.example/avatar.jpg') -> User:
    return User(id=7, id_str='7', url=f'https://x.com/{handle}', username=handle, displayname=handle, rawDescription='',
                created=T0, followersCount=followers, friendsCount=1, statusesCount=1, favouritesCount=0, listedCount=0,
                mediaCount=0, location='', profileImageUrl=avatar, verified=False, blue=False)


def tweet(n: int, author: User, quoted: Tweet | None = None, retweeted: Tweet | None = None, links=(),
          photos=()) -> Tweet:
    media = Media(photos=[MediaPhoto(url=u) for u in photos],
                  videos=[MediaVideo(thumbnailUrl='https://pbs.example/thumb.jpg', variants=[], duration=1000)])
    return Tweet(id=n, id_str=str(n), url=f'https://x.com/{author.username}/status/{n}', date=T0, user=author,
                 lang='en',
                 rawContent=f'tweet {n}', replyCount=0, retweetCount=0, likeCount=0, quoteCount=0, bookmarkedCount=0,
                 conversationId=n, conversationIdStr=str(n), hashtags=[], cashtags=[], mentionedUsers=[], media=media,
                 links=[TextLink(url=u, text=None, tcourl='https://t.co/x') for u in links],
                 quotedTweet=quoted, quotedTweetIdStr=quoted.id_str if quoted else None,
                 retweetedTweet=retweeted, retweetedTweetIdStr=retweeted.id_str if retweeted else None)


class FakeApi:
    def __init__(self, timelines: dict, pool=None, refused=()):
        self.timelines, self.pool, self.refused = timelines, pool, refused
        self.asked: list[tuple[str, str]] = []
        self.pages_read, self.closed = 0, False

    async def _gql_items(self, op: str, kv: dict, toggles):
        assert toggles == {'withArticleRichContentState': True}
        async with aclosing(self._read(kv['listId'], op.split('/')[0])) as pages:
            async for page in pages:
                yield page

    async def _read(self, list_id: str, query_id: str):
        self.asked.append((list_id, query_id))
        if query_id in self.refused:
            raise AbortReqError('Failed to get XClIdGen. See: https://github.com/vladkens/twscrape/issues/248')
        try:
            for page in self.timelines[list_id]:
                if isinstance(page, BaseException):
                    raise page
                self.pages_read += 1
                yield page if isinstance(page, dict) else gql.ids_page(page)
        finally:
            self.closed = True


class MappingTest(unittest.TestCase):
    def test_importing_the_collector_turns_twscrape_telemetry_off(self):
        env = {k: v for k, v in os.environ.items() if k not in ('TWS_TELEMETRY', 'DO_NOT_TRACK')}
        code = 'import intel.ingest.x; from twscrape import telemetry; print(telemetry._is_disabled())'
        out = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), 'True')

    def test_a_tweet_brings_the_ones_it_repeats_or_quotes(self):
        quoting = tweet(200, user('Synth_Beta'), quoted=tweet(100, user('Synth_Gamma')),
                        photos=['https://pbs.example/p1.jpg'],
                        links=['https://example.com/a', 'https://example.com/a'])
        items = tweet_to_items(tweet(300, user('Synth_Alpha'), retweeted=quoting), FIRST, FIRST_KEY, NOW)
        self.assertEqual([(i.item_id, i.author, i.source_key, i.retweeted_id, i.quoted_id) for i in items],
                         [('x:300', 'synth_alpha', 'x:synth_alpha', 'x:200', None),
                          ('x:200', 'synth_beta', 'x:synth_beta', None, 'x:100'),
                          ('x:100', 'synth_gamma', 'x:synth_gamma', None, None)])
        got = items[1]
        self.assertEqual((got.links, got.media, got.published_at, got.fetched_at, got.list_ids, got.text, got.url),
                         (['https://example.com/a'], ['https://pbs.example/p1.jpg'], datetime(2026, 12, 11, 14, 30),
                          NOW,
                          [FIRST], 'tweet 200', 'https://x.com/Synth_Beta/status/200'))

    def test_a_repost_has_no_numbers_of_its_own(self):
        original = tweet(100, user('Synth_Gamma'))
        original.likeCount, original.retweetCount, original.replyCount, original.quoteCount = 5, 4, 3, 2
        self.assertEqual(own_numbers([tweet(300, user('Synth_Alpha'), retweeted=original), original], NOW),
                         [Reach(item_id='x:100', read_at=NOW, likes=5, reposts=4, replies=3, quotes=2, views=None)])

    def test_an_article_is_kept_in_full(self):
        blocks = [{'text': '第一段'}, {'type': 'atomic', 'text': ' '}, {'text': '第二段'}]
        article = {'rest_id': '9', 'title': '标题', 'preview_text': '开头'}
        for content, text in (({'content_state': {'blocks': blocks}}, '第一段\n第二段'), ({}, '开头')):
            entry = {**gql.tweet(5), 'article': {'article_results': {'result': {**article, **content}}}}
            parsed, = parse_tweets(gql.page([gql.entry(entry)]))
            item, original = *tweet_to_items(parsed, FIRST, FIRST_KEY, NOW), *tweet_originals(parsed, FIRST_KEY, NOW)
            for got in (item, original):
                self.assertEqual((got.title, got.text), ('标题', f'synthetic tweet 5\n\n{text}'))

    def test_an_author_without_a_profile_is_not_kept_as_one(self):
        placeholder = tweet(100, user('Synth_Gamma', followers=0, avatar=''))
        self.assertEqual([a.username for a in tweet_authors(tweet(200, user('Synth_Alpha'), quoted=placeholder), NOW)],
                         ['synth_alpha'])


class CollectTest(unittest.TestCase):
    def test_a_list_is_read_down_to_the_cursor(self):
        def recorded(name: str) -> list[dict]:
            with open(os.path.join(FIXTURES, name), encoding='utf-8') as file:
                return json.load(file)['pages']
        pages = [[1010, 1009], [1008, 1007], [999]]
        for name, timeline, cursor, limit, new, pages_read, overflow in (
                ('ids are compared as numbers', [[1000, 999, 998], [997]], '999', 9, [1000], 1, False),
                ('several pages', [[1010, 1009], [1008, 999], [998]], '1000', 9, [1010, 1009, 1008], 2, False),
                ('repeated tweets', [[1003, 1002], [1002, 1001, 999]], '1000', 9, [1003, 1002, 1001], 2, False),
                ('an older quoted tweet comes early', recorded('quote_of_older_list_tweet.json'), '1000', 9,
                 [1005, 1004, 1003], 1, False),
                ('a conversation at the bottom of a page', recorded('conversation_module_at_page_bottom.json'), '1000',
                 9,
                 [1010, 1008, 1003], 2, False),
                ('too many before the cursor', pages, '1000', 3, [1010, 1009, 1008, 1007], 2, True),
                ('first read', pages, None, 3, [1010, 1009, 1008, 1007], 2, False)):
            with self.subTest(name):
                api = FakeApi({FIRST: timeline})
                got = asyncio.run(collect_list(api, FIRST, cursor, limit))
                self.assertEqual(([t.id for t in got.new], got.newest, got.overflow), (new, str(new[0]), overflow))
                self.assertEqual((api.pages_read, api.closed), (pages_read, True))


class PoolTestCase(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, 'sub', 'pool.db')
        os.makedirs(os.path.dirname(self.path))
        self.pool = AccountsPool(self.path)

    def in_pool(self) -> dict[str, tuple[bool, str]]:
        return {a.username: (a.active, a.cookies['auth_token']) for a in asyncio.run(self.pool.get_all())}


class AccountsTest(PoolTestCase):
    def test_a_bad_entry_is_named_without_its_values(self):
        good = f'auth_token={SECRET_A}; ct0=c'
        for given, error in (('{not json', 'INTEL_X_ACCOUNTS is not valid JSON'),
                             (ACCOUNTS[0], 'INTEL_X_ACCOUNTS must be'),
                             ([good], '[0]: not an object'), ([{'cookies': good}], '[0]: missing username'),
                             ([{'username': 'account_one'}], '[0]: missing cookies'),
                             ([{'username': 'account_one', 'cookies': f'auth_token={SECRET_A}'}],
                              '[0]: cookies need both'),
                             ([{'username': 'account_one', 'cookies': good}] * 2, '[1]: repeats')):
            _, errors = parse_accounts(given if isinstance(given, str) else json.dumps(given))
            self.assertEqual(len(errors), 1)
            self.assertIn(error, errors[0])
            for private in (SECRET_A, 'account_one'):
                self.assertNotIn(private, errors[0])

    def test_the_pool_follows_the_given_accounts(self):
        accounts, _ = parse_accounts(json.dumps(ACCOUNTS))
        renewed = {'account_one': {'auth_token': 'tok_new', 'ct0': 'ct0_new'}}
        for given, refused, expected in (
                (accounts, None, {'account_one': (True, SECRET_A), 'account_two': (True, SECRET_B)}),
                (accounts, 'account_one', {'account_one': (False, SECRET_A), 'account_two': (True, SECRET_B)}),
                (renewed, None, {'account_one': (True, 'tok_new')})):
            if refused:
                asyncio.run(self.pool.mark_inactive(refused, '(32) Could not authenticate you'))
            asyncio.run(sync_accounts(self.pool, given))
            self.assertEqual(self.in_pool(), expected)

    def test_a_pool_without_accounts_fails_at_once(self):
        with self.assertRaises(NoAccountError):
            asyncio.run(make_api(os.path.join(self.path + '.d', 'new.db')).pool.get_for_queue_or_wait(OPERATION))


async def no_sleep(_seconds):
    return None


class RoundTestCase(PoolTestCase):
    def setUp(self):
        super().setUp()
        self.fetch = mock.Mock(return_value=table(operation()))

    def add_list(self, key=FIRST_KEY, cursor=None, enabled=True):
        upsert(self.db, Source(key=key, kind='x_list', name='synthetic', cursor=cursor, enabled=enabled, added_at=T0))

    def run_round(self, timelines, accounts=ACCOUNTS, refused=()):
        self.api = FakeApi(timelines, self.pool, refused)
        return run_x_round(self.db, DEFAULTS, lambda path: self.api, environ={'INTEL_X_ACCOUNTS': json.dumps(accounts)},
                           sleep=no_sleep, fetch=self.fetch)

    def cursor(self, key=FIRST_KEY):
        return get(self.db, Source, key=key).cursor


class RoundTest(RoundTestCase):
    def test_new_tweets_and_their_authors_are_saved_once(self):
        self.add_list(cursor='10')
        self.add_list(SECOND_KEY)
        quoting = gql.page([gql.entry(gql.tweet(12, quoted=gql.tweet(5, 'synth_gamma'))),
                            gql.entry(gql.tweet(11, 'synth_beta')), gql.entry(gql.tweet(10))])
        timelines = {FIRST: [quoting], SECOND: [[12]]}
        self.assertEqual([(r.saved, r.errors) for r in (self.run_round(timelines) for _ in range(2))],
                         [(3, []), (0, [])])
        self.assertEqual({i.item_id: i.list_ids for i in find(self.db, Item, {})},
                         {'x:12': [FIRST, SECOND], 'x:11': [FIRST], 'x:5': [FIRST]})
        self.assertEqual({a.username for a in find(self.db, XAuthor, {})}, {'synth_alpha', 'synth_beta', 'synth_gamma'})
        self.assertEqual((self.cursor(), self.cursor(SECOND_KEY)), ('12', '12'))
        self.assertEqual(set(self.in_pool()), {'account_one', 'account_two'})

    def test_the_archive_keeps_a_tweet_with_its_author_and_its_counts(self):
        self.add_list()
        quoting = gql.page([gql.entry(gql.tweet(12, quoted=gql.tweet(5, 'synth_gamma')))])
        with mock.patch.object(x, 'tweet_to_items', side_effect=ValueError('synthetic')):
            self.run_round({FIRST: [quoting]})
        kept = {o.item_id: o for o in find(self.db, Original, {})}
        self.assertEqual(set(kept), {'x:12', 'x:5'})
        got = kept['x:12']
        self.assertEqual((got.source_key, got.author, got.author_name, got.author_id, got.text, got.published_at),
                         ('x:synth_alpha', 'synth_alpha', got.raw['user']['displayname'], got.raw['user']['id_str'],
                          got.raw['rawContent'], got.raw['date']))
        self.assertLessEqual({'likeCount', 'viewCount', 'links', 'media', 'quotedTweetIdStr'}, got.raw.keys())
        self.assertNotIn('quotedTweet', got.raw)
        self.assertEqual([r.source_key for r in find(self.db, Reading, {})], [FIRST_KEY])

    def test_an_odd_tweet_is_archived_too_and_does_not_block_the_list(self):
        self.add_list(cursor='10')
        nameless, huge = gql.tweet(13), gql.tweet(12, 'synth_beta')
        read = x.collect_list

        async def odd(*args):
            got = await read(*args)
            got.new[0].user.displayname, got.new[1].likeCount = None, 2 ** 70
            return got
        with mock.patch.object(x, 'collect_list', odd):
            result = self.run_round({FIRST: [gql.page([gql.entry(nameless), gql.entry(huge)])]})
        self.assertEqual((result.ok, result.saved, self.cursor()), (True, 2, '13'))
        kept = {o.item_id: o for o in find(self.db, Original, {})}
        self.assertEqual(kept['x:13'].author_name, '')
        self.assertIn(str(2 ** 70), kept['x:12'].raw['json'])

    def test_a_failing_list_keeps_its_cursor_and_does_not_stop_the_others(self):
        self.add_list(cursor='3')
        self.add_list(SECOND_KEY)
        for timeline, error in (([], 'empty timeline'), ([[9], RuntimeError('boom')], 'boom')):
            with self.assertLogs(x.log, 'WARNING') as logs:
                result = self.run_round({FIRST: timeline, SECOND: [[40]]})
            self.assertEqual((result.errors, result.skipped), ([], [LIST_FAILED_NOTE]))
            self.assertIn(error, ' '.join(logs.output))
            self.assertEqual((self.cursor(), self.cursor(SECOND_KEY)), ('3', '40'))
        self.assertIn('empty timeline', ' '.join(self.run_round({FIRST: [], SECOND: []}).errors))

    def test_without_a_usable_account_the_round_stops_and_says_what_to_do(self):
        self.add_list()
        self.add_list(SECOND_KEY)
        for inactive, parts in (((), ('2 of 2 accounts active', 'rate-limited')),
                                (('account_one', 'account_two'),
                                 ('0 of 2 accounts active', 'inactive: account_one, account_two',
                                  'paste fresh cookies into INTEL_X_ACCOUNTS'))):
            for username in inactive:
                asyncio.run(self.pool.mark_inactive(username, '(32) Could not authenticate you'))
            error, = self.run_round({FIRST: [NoAccountError('No account available')], SECOND: [[40]]}).errors
            self.assertEqual(self.api.asked, [(FIRST, PINNED)])
            for part in parts:
                self.assertIn(part, error)
            for secret in (SECRET_A, SECRET_B, 'ct0_secret'):
                self.assertNotIn(secret, error)

    def test_what_is_not_configured_is_not_asked(self):
        self.assertEqual(self.run_round({}).skipped, [])
        self.add_list(enabled=False)
        self.assertEqual(self.run_round({}).skipped, [])
        self.add_list(SECOND_KEY)
        self.assertEqual(self.run_round({}, accounts=[]).skipped, [DISABLED])
        self.assertEqual(self.run_round({}, accounts=[{'username': 'b'}]).errors,
                         ['INTEL_X_ACCOUNTS[0]: missing cookies'])
        self.assertEqual(self.api.asked, [])

    def test_a_bad_account_entry_does_not_stop_the_good_ones(self):
        self.add_list()
        result = self.run_round({FIRST: [[8]]}, accounts=[*ACCOUNTS, {'username': 'b'}])
        self.assertEqual((result.errors, result.skipped, result.saved), ([], [ACCOUNT_ENTRY_NOTE], 1))

    def test_a_tweet_that_cannot_be_mapped_is_skipped(self):
        self.add_list(cursor='10')
        with mock.patch.object(x, 'tweet_to_items', side_effect=[ValueError('synthetic'), []]):
            result = self.run_round({FIRST: [[13, 12, 10]]})
        self.assertEqual((result.errors, result.skipped, self.cursor()), ([], [TWEET_SKIPPED_NOTE], '13'))

    def test_more_new_tweets_than_the_limit_are_noted(self):
        self.add_list(cursor='1000')
        self.run_round({FIRST: [[1000]]})
        with mock.patch.object(x, 'PAGE_LIMIT', 2):
            result = self.run_round({FIRST: [[1010, 1009], [1008]]})
        self.assertEqual((result.ok, result.saved, self.cursor()), (True, 2, '1010'))
        self.assertIn('page limit 2 reached before the cursor', result.skipped[0])
        self.assertEqual(len(find(self.db, Reading, {})), 2)

    def test_the_time_limit_ends_the_round(self):
        self.add_list()
        self.add_list(SECOND_KEY)
        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_round({FIRST: [SoftTimeLimitExceeded()]})
        self.fetch.side_effect = SoftTimeLimitExceeded()
        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_round({}, refused={PINNED})


class ReachTest(RoundTestCase):
    def post(self, minutes: int, likes: int) -> dict:
        found = gql.tweet(int(id_at(NOW + timedelta(minutes=minutes))))
        found['legacy']['favorite_count'] = likes
        return gql.entry(found)

    def round_at(self, minutes: int, *pages, **options):
        with mock.patch.object(x, 'utcnow', return_value=NOW + timedelta(minutes=minutes)):
            return self.run_round({FIRST: list(pages)}, **options)

    def read(self) -> list[tuple[int, int]]:
        return [((r.read_at - NOW) // timedelta(minutes=1), r.likes)
                for r in find(self.db, Reach, {}, [('read_at', 1)])]

    def test_the_numbers_of_the_last_two_hours_are_read_once_an_hour(self):
        self.add_list()
        for minutes in (0, 3, 49, 50, 53, 59, 62, 109, 120):
            self.round_at(minutes, gql.page([self.post(-1, minutes), self.post(-130, 7)]))
        self.assertEqual(self.read(), [(0, 0), (50, 50)])

    def test_the_longer_reading_leaves_the_collection_alone(self):
        self.add_list(cursor=id_at(NOW))
        result = self.round_at(1, gql.page([self.post(-1, 5)]), gql.page([self.post(-60, 6)]))
        self.assertEqual((result.saved, result.ok, result.skipped, self.cursor()), (0, True, [], id_at(NOW)))
        self.assertEqual(([likes for _, likes in self.read()], find(self.db, Item, {})), ([5, 6], []))

    def test_without_the_numbers_the_round_is_still_good(self):
        self.add_list(cursor='10')
        normal = asyncio.run(collect_list(FakeApi({FIRST: [[12]]}), FIRST, '10', 9))
        for error in (ConnectionError('down'), NoAccountError('rate-limited')):
            with mock.patch.object(x, 'collect_list', side_effect=[normal, error]):
                result = self.round_at(0)
            self.assertEqual((result.ok, result.skipped, self.cursor(), self.read()), (True, [NOT_READ_NOTE], '12', []))

    def test_a_list_that_cannot_be_read_is_not_asked_for_numbers(self):
        self.add_list()
        self.add_list(SECOND_KEY)
        self.run_round({FIRST: [RuntimeError('boom')], SECOND: [[40]]})
        self.assertEqual([asked for asked, _ in self.api.asked], [FIRST, SECOND, SECOND])


class RetiredQueryTest(RoundTestCase):
    def setUp(self):
        super().setUp()
        self.add_list(cursor='10')

    def test_a_retired_query_id_is_replaced_by_the_current_one(self):
        self.add_list(SECOND_KEY)
        timelines = {FIRST: [[12, 11]], SECOND: [[40]]}
        first = self.run_round(timelines, refused={PINNED})
        self.assertEqual((first.errors, first.saved), ([], 3))
        self.assertEqual(self.api.asked, [(FIRST, PINNED), *[(FIRST, NEW_ID), (SECOND, NEW_ID)] * 2])
        self.assertIn(f'X retired the list query id {PINNED}; now {NEW_ID}', first.skipped[0])
        self.assertEqual(self.run_round(timelines, refused={PINNED}).skipped, [])
        self.fetch.assert_called_once()

    def test_an_id_that_did_not_read_a_list_is_not_kept(self):
        for name, published, timeline, refused, error in (
                ('the pinned id is current', PINNED, [[12]], {PINNED}, f"although {PINNED} is X's current query id"),
                ('refused too', NEW_ID, [[12]], {PINNED, NEW_ID}, 'XClIdGen'),
                ('another failure', NEW_ID, [TimeoutError('slow')], {PINNED}, 'slow')):
            with self.subTest(name):
                self.fetch.return_value = table(operation(published))
                self.assertIn(error, self.run_round({FIRST: timeline}, refused=refused).errors[0])
                self.assertEqual((query_id_in_use(self.db), self.cursor()), (PINNED, '10'))


if __name__ == '__main__':
    unittest.main()
