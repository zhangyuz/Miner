from __future__ import annotations

import contextlib
import io
import os
import unittest
from unittest import mock

from intel import sources
from intel.contracts import Item, Source, XAuthor, utcnow
from intel.feeds import DEFAULT_FEEDS
from intel.store import connection, count, get, insert_new

from _intel_testdb import IntelDbTestCase

UC = 'UC' + 'a1B2c3D4e5F6g7H8i9J0k_'


class KeyTest(unittest.TestCase):
    def test_a_key_is_normalized_or_refused(self):
        for kind, ident, key in (('x_account', '@SomeUser', 'x:someuser'), ('x_list', ' 12345 ', 'xlist:12345'),
                                 ('youtube', UC, f'yt:{UC}'), ('rss', 'my_feed-1', 'rss:my_feed-1')):
            self.assertEqual(sources.source_key(kind, ident), key)
        for kind, ident in (('x_list', 'abc'), ('x_account', 'way_too_long_handle_x'), ('youtube', 'UCshort'),
                            ('rss', 'Bad Slug'), ('gdelt', 'q'), ('nope', 'x')):
            with self.assertRaises(ValueError):
                sources.source_key(kind, ident)

    def test_the_channel_id_of_a_handle_is_read_from_its_page(self):
        pages = {'https://www.youtube.com/@demo': f'<link rel="canonical" href="https://www.youtube.com/channel/{UC}">'}
        self.assertEqual(sources.resolve_youtube_channel('@demo', lambda url: pages[url].encode()), UC)
        with self.assertRaises(ValueError):
            sources.resolve_youtube_channel('demo', lambda url: b'<html></html>')


class ConnectTest(unittest.TestCase):
    def test_the_production_server_is_used_only_in_production(self):
        for env, argv, allowed in (({}, ['seed'], False), ({'RUNTIME_ENV': 'TEST'}, ['seed'], False),
                                   ({'MONGO_PORT': '27017'}, ['list'], True),
                                   ({'RUNTIME_ENV': 'PROD'}, ['weight', 'rss:x', '1'], True),
                                   ({'RUNTIME_ENV': 'PROD'}, ['list'], True)):
            with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(io.StringIO()) as err, \
                    contextlib.redirect_stdout(io.StringIO()), mock.patch.object(connection, 'connect_db') as connect, \
                    mock.patch.object(sources, 'set_fields'), mock.patch.object(sources, 'find', return_value=[]):
                if allowed:
                    self.assertEqual(sources.main(argv), 0)
                else:
                    with self.assertRaisesRegex(SystemExit, 'production'):
                        sources.main(argv)
            self.assertIn('27017', err.getvalue())
            self.assertEqual(connect.mock_calls, [mock.call(argv != ['list'])] if allowed else [])


class CommandTest(IntelDbTestCase):
    def run_command(self, *argv) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            code = sources.main(list(argv), db=self.db)
        return out.getvalue() if code == 0 else f'exit {code}'

    def source(self, key: str) -> Source:
        return get(self.db, Source, key=key)

    def test_adding_a_source_again_keeps_what_the_owner_set(self):
        self.run_command('add-rss', 'feed', 'https://example.com/a', '--name', 'Feed')
        for change in (['disable', 'rss:feed'], ['weight', 'rss:feed', '2.5']):
            self.run_command(*change)
        self.run_command('add-rss', 'feed', 'https://example.com/b')
        got = self.source('rss:feed')
        self.assertEqual((got.url, got.name, got.enabled, got.weight),
                         ('https://example.com/b', 'Feed', False, 2.5))
        self.assertEqual(sources.enabled_sources(self.db, 'rss'), [])

    def test_every_kind_can_be_added_changed_and_listed(self):
        for argv in (['add-rss', 'wire', 'https://example.com/w'], ['add-x', '@Someone'],
                     ['add-xlist', '777', '--name', 'Lst'], ['add-youtube', UC, '--lang', 'zh-Hans, en'],
                     ['fetch-every', 'rss:wire', '15'], ['stale-after', 'rss:wire', '336']):
            self.assertNotIn('exit', self.run_command(*argv))
        listed = self.run_command('list')
        for part in ('x:someone', 'xlist:777', f'yt:{UC}', 'every 15 min', 'stale after 336 h', '4 source(s)'):
            self.assertIn(part, listed)
        self.assertEqual(self.source(f'yt:{UC}').languages, ['zh-Hans', 'en'])
        podcast = 'https://pod.example/rss'
        self.assertIn(podcast, self.run_command('add-youtube', UC, '--podcast', podcast))
        self.assertEqual((self.source(f'yt:{UC}').podcast_url, self.source(f'yt:{UC}').languages),
                         (podcast, ['zh-Hans', 'en']))
        self.assertIn(podcast, self.run_command('add-youtube', UC, '--name', 'renamed'))
        self.assertNotIn(podcast, self.run_command('add-youtube', UC, '--podcast', ''))
        self.assertEqual(self.source(f'yt:{UC}').podcast_url, '')
        self.run_command('fetch-every', 'rss:wire', 'default')
        self.assertIsNone(self.source('rss:wire').fetch_minutes)

    def test_the_default_feeds_are_added_once(self):
        self.assertIn(f'seeded {len(DEFAULT_FEEDS)} feed(s)', self.run_command('seed'))
        self.run_command('disable', 'rss:ft_markets')
        self.assertIn('seeded 0 feed(s): -', self.run_command('seed'))
        self.assertFalse(self.source('rss:ft_markets').enabled)
        for slug, feed in DEFAULT_FEEDS.items():
            stored = self.source(f'rss:{slug}')
            self.assertEqual({name: getattr(stored, name) for name in feed}, feed)

    def test_a_new_youtube_channel_is_named_after_its_handle(self):
        with mock.patch.object(sources, 'resolve_youtube_channel', return_value=UC):
            for argv, name in (([], '@macro'), (['--name', 'Macro Channel'], 'Macro Channel'), ([], 'Macro Channel')):
                self.run_command('add-youtube', '@macro', *argv)
                self.assertEqual(self.source(f'yt:{UC}').name, name)

    def test_switches_of_a_source(self):
        self.run_command('add-x', 'someone')
        for command, value in (('disable', False), ('enable', True)):
            self.run_command(command, 'x:someone')
            self.assertIs(self.source('x:someone').enabled, value, command)

    def test_the_desk_of_a_list_says_how_its_posts_are_treated(self):
        for ident, desk in (('1', 'news'), ('2', 'traders'), ('3', 'traders'), ('4', 'news')):
            self.run_command('add-xlist', ident)
            self.run_command('desk', f'xlist:{ident}', desk)
        for ident in '34':
            self.run_command('disable', f'xlist:{ident}')
        self.assertIn('desk=traders', self.run_command('list'))
        self.db.intel_source.update_one({'key': 'xlist:4'}, {'$unset': {'desk': 1}})
        desks = sources.desks_of_lists(self.db)
        self.assertEqual(desks, {'1': 'news', '2': 'traders', '3': 'traders'})
        for lists, desk in ((['2'], 'traders'), (['2', '3'], 'traders'), (['1', '2'], 'news'), (['3'], 'traders'),
                            (['3', '4'], 'traders'), (['4'], 'news'), ([], 'news')):
            self.assertEqual(sources.desk_of(mock.Mock(list_ids=lists), desks), desk, lists)

    def test_a_bad_command_changes_nothing(self):
        self.run_command('add-xlist', '42')
        for argv in (['enable', 'rss:none'], ['add-xlist', 'not-a-number'], ['weight', 'xlist:42', '9'],
                     ['fetch-every', 'xlist:42', '15'], ['stale-after', 'xlist:42', '15'], ['add-rss', 'x', 'ftp://x'],
                     ['desk', 'xlist:43', 'macro'],
                     ['add-youtube', UC, '--podcast', 'ftp://x'],
                     ['add-rss', 'x', '']):
            self.assertEqual(self.run_command(*argv), 'exit 1', argv)
        self.assertEqual(count(self.db, Source, {}), 1)


class NameTest(IntelDbTestCase):
    def test_a_post_is_shown_under_the_name_its_writer_shows(self):
        now = utcnow()
        insert_new(self.db, [XAuthor(username='deitaone', display_name='*Walter Bloomberg', updated_at=now),
                             XAuthor(username='shy', updated_at=now),
                             Source(key='rss:wire', kind='rss', name='Flash Wire', added_at=now),
                             Source(key='xlist:1', kind='x_list', name='我的列表', added_at=now)])
        for item_id, kind, source, author, name in (
                ('x:1', 'tweet', 'xlist:1', 'DeItaone', '*Walter Bloomberg'), ('x:2', 'tweet', 'xlist:1', 'shy', 'X 用户'),
                ('x:3', 'tweet', 'xlist:1', 'new', 'X 用户'), ('rss:1', 'news', 'rss:wire', 'wire.example.com', 'Flash Wire'),
                ('rss:2', 'news', 'rss:gone', 'gone.example.com', 'gone.example.com'),
                ('rss:3', 'news', 'rss:gone', '', 'gone'), ('yt:v', 'video', 'yt:c', '频道', '频道')):
            with self.subTest(item_id):
                item = Item(item_id=item_id, kind=kind, source_key=source, author=author, text='', published_at=now,
                            fetched_at=now)
                self.assertEqual(sources.author_names(self.db, [item]), {item_id: name})


if __name__ == '__main__':
    unittest.main()
