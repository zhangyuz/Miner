"""X list collector (WP1.1). No network: twscrape is faked, its account pool is a temp SQLite file.

All ids, handles and cookies below are synthetic.
"""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError
from twscrape import AccountsPool, Media, NoAccountError, MediaPhoto, MediaVideo, TextLink, Tweet, User

from intel.config import DEFAULTS
from intel.config.defaults import XCfg
from intel.contracts import Item, XAuthor
from intel.ingest.x import (collect_list, make_api, parse_accounts, pool_db_path, sync_accounts,
                            tweet_authors, tweet_to_items)

LIST_ID = '1000000000000000001'
LIST_KEY = f'xlist:{LIST_ID}'
T0 = datetime(2026, 12, 11, 14, 30, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 11, 15, 0)


def make_user(handle='Synth_Alpha', followers=1200, blue=False, verified=False):
    return User(id=7, id_str='7', url=f'https://x.com/{handle}', username=handle,
                displayname=f'{handle} display', rawDescription='', created=T0,
                followersCount=followers, friendsCount=1, statusesCount=1, favouritesCount=0,
                listedCount=0, mediaCount=0, location='', profileImageUrl='',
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
    """``list_timeline`` like twscrape's: an async generator, newest first.

    ``timelines`` maps list id -> list of tweets, or an exception to raise after yielding
    ``fail_after`` tweets. ``pool`` is set by tests that need account syncing.
    """

    def __init__(self, timelines=None, pool=None, fail_after=0):
        self.timelines = timelines or {}
        self.pool = pool
        self.fail_after = fail_after
        self.calls: list[tuple[int, int]] = []
        self.yielded: dict[int, int] = {}
        self.closed: dict[int, bool] = {}

    async def list_timeline(self, list_id: int, limit=-1):
        self.calls.append((list_id, limit))
        self.yielded[list_id] = 0
        self.closed[list_id] = False
        script = self.timelines.get(str(list_id), [])
        try:
            if isinstance(script, BaseException):
                for _ in range(self.fail_after):
                    self.yielded[list_id] += 1
                    yield make_tweet(9_000_000 + self.yielded[list_id])
                raise script
            for tweet in script[:limit] if limit > 0 else script:
                self.yielded[list_id] += 1
                yield tweet
        finally:
            self.closed[list_id] = True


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


class CollectTest(unittest.TestCase):
    def test_collect_stops_at_cursor_comparing_ints(self):
        api = FakeApi({LIST_ID: [make_tweet(i) for i in (1000, 999, 998)]})
        new, seen, newest = asyncio.run(collect_list(api, LIST_ID, '999', 400))
        self.assertEqual([t.id for t in new], [1000])
        self.assertEqual((seen, newest), (2, '1000'))
        self.assertEqual(api.yielded[int(LIST_ID)], 2)
        self.assertTrue(api.closed[int(LIST_ID)])

    def test_collect_first_run_reads_up_to_page_limit(self):
        api = FakeApi({LIST_ID: [make_tweet(i) for i in (15, 14, 13, 12, 11)]})
        new, seen, newest = asyncio.run(collect_list(api, LIST_ID, None, 3))
        self.assertEqual(api.calls, [(int(LIST_ID), 3)])
        self.assertEqual([t.id for t in new], [15, 14, 13])
        self.assertEqual((seen, newest), (3, '15'))

    def test_collect_nothing_new_keeps_cursor(self):
        api = FakeApi({LIST_ID: [make_tweet(i) for i in (50, 49)]})
        new, seen, newest = asyncio.run(collect_list(api, LIST_ID, '50', 400))
        self.assertEqual((new, seen, newest), ([], 1, '50'))

    def test_collect_empty_timeline(self):
        new, seen, newest = asyncio.run(collect_list(FakeApi(), LIST_ID, '7', 400))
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


if __name__ == '__main__':
    unittest.main()
