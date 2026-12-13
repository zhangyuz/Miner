"""Source management functions and the ``python -m intel.sources`` CLI."""
import contextlib
import io
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from intel import sources
from intel.config import DEFAULTS
from intel.contracts import Source, SourceKind
from intel.store import get

from _intel_testdb import IntelDbTestCase

UC = 'UC' + 'a1B2c3D4e5F6g7H8i9J0k_'   # synthetic, 24 chars


class SourceKeyTest(unittest.TestCase):
    def test_source_key_normalizes_and_rejects(self):
        self.assertEqual(sources.source_key('x_account', '@SomeUser'), 'x:someuser')
        self.assertEqual(sources.source_key(SourceKind.X_LIST, ' 12345 '), 'xlist:12345')
        self.assertEqual(sources.source_key('youtube', UC), f'yt:{UC}')
        self.assertEqual(sources.source_key('rss', 'my_feed-1'), 'rss:my_feed-1')
        for kind, ident in (('x_list', 'abc'), ('x_account', 'way_too_long_handle_x'),
                            ('youtube', 'UCshort'), ('rss', 'Bad Slug'), ('gdelt', 'q'),
                            ('nope', 'x')):
            with self.subTest(kind=kind, ident=ident), self.assertRaises(ValueError):
                sources.source_key(kind, ident)

    def test_parse_channel_id(self):
        html = f'<head><link rel="canonical" href="https://www.youtube.com/channel/{UC}"></head>'
        self.assertEqual(sources.parse_channel_id(html), UC)
        self.assertIsNone(sources.parse_channel_id('<head></head>'))

    def test_resolve_handle_uses_injected_get(self):
        calls = []

        def fake_get(url, **kwargs):
            calls.append((url, kwargs))
            return SimpleNamespace(
                text=f'<link rel="canonical" href="https://www.youtube.com/channel/{UC}">',
                raise_for_status=lambda: None)

        self.assertEqual(sources.resolve_youtube_channel('@demo', DEFAULTS.news, get=fake_get), UC)
        url, kwargs = calls[0]
        self.assertEqual(url, 'https://www.youtube.com/@demo')
        self.assertEqual(kwargs['timeout'], DEFAULTS.news.timeout_s)
        self.assertEqual(kwargs['headers']['User-Agent'], DEFAULTS.news.user_agent)

        def no_id(url, **kwargs):
            return SimpleNamespace(text='<html></html>', raise_for_status=lambda: None)

        with self.assertRaises(ValueError):
            sources.resolve_youtube_channel('demo', DEFAULTS.news, get=no_id)


class ConnectTest(unittest.TestCase):
    """The CLI's database target: never the production server by accident."""

    def _connect(self, environ, write=True):
        err = io.StringIO()
        with mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch('detonator.make_db_connection') as connect, \
                mock.patch.object(sources, 'intel_db') as intel_db, \
                mock.patch.object(sources, 'ensure_indexes') as ensure, \
                mock.patch.object(sources, 'load_settings', return_value=DEFAULTS), \
                contextlib.redirect_stderr(err):
            try:
                sources._connect(write=write)
            except ValueError as exc:
                return connect, ensure, err.getvalue(), exc
        return connect, ensure, err.getvalue(), intel_db

    def test_connect_refuses_dev_on_27017(self):
        for environ in ({}, {'RUNTIME_ENV': 'DEV'}, {'RUNTIME_ENV': 'TEST'}):
            with self.subTest(environ=environ):
                connect, ensure, err, exc = self._connect(environ)
                self.assertIsInstance(exc, ValueError)
                self.assertIn('27017', str(exc))
                self.assertIn('mongogo-test@localhost:27017', err)
                connect.assert_not_called()
                ensure.assert_not_called()

    def test_connect_explicit_target_prints_and_indexes(self):
        connect, ensure, err, _ = self._connect(
            {'RUNTIME_ENV': 'DEV', 'MONGO_HOST': '127.0.0.1', 'MONGO_PORT': '27028',
             'MONGO_DB': 'scratch'})
        self.assertIn('scratch@127.0.0.1:27028', err)
        connect.assert_called_once_with()
        ensure.assert_called_once()

    def test_connect_prod_allowed(self):
        connect, ensure, err, _ = self._connect({'RUNTIME_ENV': 'PROD'})
        self.assertIn('mongogo@miner-mongodb:27017', err)
        connect.assert_called_once_with()

    def test_list_does_not_create_indexes(self):
        connect, ensure, _, _ = self._connect({'RUNTIME_ENV': 'PROD'}, write=False)
        connect.assert_called_once_with()
        ensure.assert_not_called()

    def test_main_connects_read_only_for_list(self):
        with mock.patch.object(sources, '_connect', side_effect=ValueError('refused')) as conn, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sources.main(['list']), 1)
            conn.assert_called_once_with(write=False)
            self.assertEqual(sources.main(['seed']), 1)
            conn.assert_called_with(write=True)


class SourcesDbTest(IntelDbTestCase):
    def test_add_new_defaults(self):
        rss = sources.add_source(self.db, 'rss', 'feed', url='https://example.com/rss')
        self.assertEqual((rss.key, rss.kind, rss.name, rss.enabled, rss.flash),
                         ('rss:feed', 'rss', 'feed', True, False))
        xl = sources.add_source(self.db, 'x_list', '42', name='Macro list')
        self.assertEqual((xl.key, xl.name, xl.flash), ('xlist:42', 'Macro list', False))
        with self.assertRaises(ValueError):
            sources.add_source(self.db, 'rss', 'nourl')

    def test_add_existing_keeps_flags_updates_url(self):
        sources.add_source(self.db, 'rss', 'feed', name='Feed', url='https://example.com/a')
        sources.set_enabled(self.db, 'rss:feed', False)
        sources.set_flash(self.db, 'rss:feed', False)
        sources.set_weight(self.db, 'rss:feed', 2.5)
        again = sources.add_source(self.db, 'rss', 'feed', url='https://example.com/b', flash=True)
        self.assertEqual(self.db.intel_source.count_documents({}), 1)
        self.assertEqual((again.url, again.name, again.enabled, again.flash, again.weight),
                         ('https://example.com/b', 'Feed', False, False, 2.5))

    def test_seed_adds_every_default_once(self):
        first = sources.seed_defaults(self.db, DEFAULTS)
        self.assertEqual(sorted(first), sorted(f'rss:{s}' for s in DEFAULTS.news.default_feeds))
        self.assertEqual(sources.seed_defaults(self.db, DEFAULTS), [])
        stored = sources.list_sources(self.db, 'rss')
        self.assertEqual(len(stored), 9)
        self.assertTrue(all(s.enabled and not s.flash for s in stored))
        cnbc = get(self.db, Source, key='rss:cnbc_top')
        self.assertEqual((cnbc.name, cnbc.url), DEFAULTS.news.default_feeds['cnbc_top'][:2])

    def test_seed_uses_per_feed_flash(self):
        feeds = {'a': ('A', 'https://a.example.com/rss', True),
                 'b': ('B', 'https://b.example.com/rss', False)}
        settings = DEFAULTS.model_copy(
            update={'news': DEFAULTS.news.model_copy(update={'default_feeds': feeds})})
        sources.seed_defaults(self.db, settings)
        self.assertEqual([(s.key, s.flash) for s in sources.list_sources(self.db)],
                         [('rss:a', True), ('rss:b', False)])

    def test_seed_keeps_user_flags(self):
        sources.seed_defaults(self.db, DEFAULTS)
        sources.set_enabled(self.db, 'rss:ft_markets', False)
        sources.set_flash(self.db, 'rss:ft_markets', True)
        sources.set_weight(self.db, 'rss:ft_markets', 3)
        sources.seed_defaults(self.db, DEFAULTS)
        ft = get(self.db, Source, key='rss:ft_markets')
        self.assertEqual((ft.enabled, ft.flash, ft.weight), (False, True, 3.0))

    def test_enabled_sources_filters_kind_and_enabled(self):
        sources.add_source(self.db, 'youtube', UC)
        sources.add_source(self.db, 'youtube', 'UC' + 'z' * 22)
        sources.add_source(self.db, 'rss', 'feed', url='https://example.com/rss')
        sources.set_enabled(self.db, 'yt:UC' + 'z' * 22, False)
        self.assertEqual([s.key for s in sources.enabled_sources(self.db, 'youtube')],
                         [f'yt:{UC}'])
        self.assertEqual(len(sources.list_sources(self.db)), 3)

    def test_setters_unknown_key_false(self):
        self.assertFalse(sources.set_enabled(self.db, 'rss:none', True))
        self.assertFalse(sources.set_flash(self.db, 'rss:none', True))
        self.assertFalse(sources.set_weight(self.db, 'rss:none', 1))

    def test_set_weight_out_of_range_rejected(self):
        sources.add_source(self.db, 'rss', 'feed', url='https://example.com/rss')
        for bad in (-0.1, 5.1):
            with self.subTest(weight=bad), self.assertRaises(ValueError):
                sources.set_weight(self.db, 'rss:feed', bad)

    def _cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = sources.main(list(argv), db=self.db)
        return code, out.getvalue()

    def test_cli_add_list_disable(self):
        self.assertEqual(self._cli('add-rss', 'feed', 'https://example.com/rss')[0], 0)
        self.assertEqual(self._cli('add-rss', 'wire', 'https://example.com/w', '--flash')[0], 0)
        self.assertEqual(self._cli('add-x', '@Someone', '--flash')[0], 0)
        self.assertEqual(self._cli('add-xlist', '777', '--name', 'Lst')[0], 0)
        self.assertEqual(self._cli('add-youtube', UC, '--lang', 'zh-Hans,en')[0], 0)
        self.assertEqual(self._cli('disable', 'rss:feed')[0], 0)
        self.assertEqual(self._cli('weight', 'x:someone', '2')[0], 0)
        code, out = self._cli('list')
        self.assertEqual(code, 0)
        for key in ('rss:feed', 'x:someone', 'xlist:777', f'yt:{UC}'):
            self.assertIn(key, out)
        feed = get(self.db, Source, key='rss:feed')
        self.assertEqual((feed.enabled, feed.flash), (False, False))
        self.assertTrue(get(self.db, Source, key='rss:wire').flash)
        someone = get(self.db, Source, key='x:someone')
        self.assertEqual((someone.flash, someone.weight), (True, 2.0))
        self.assertEqual(get(self.db, Source, key=f'yt:{UC}').languages, ['zh-Hans', 'en'])

    def test_cli_readd_without_name_keeps_name(self):
        self.assertEqual(self._cli('add-youtube', UC, '--name', 'Macro Channel')[0], 0)
        self.assertEqual(self._cli('add-youtube', UC)[0], 0)
        self.assertEqual(get(self.db, Source, key=f'yt:{UC}').name, 'Macro Channel')

    def test_cli_seed_and_flash(self):
        code, out = self._cli('seed')
        self.assertEqual(code, 0)
        self.assertIn('9', out)
        self.assertEqual(self._cli('flash', 'rss:wsj_markets')[0], 0)
        self.assertTrue(get(self.db, Source, key='rss:wsj_markets').flash)
        self.assertEqual(self._cli('unflash', 'rss:wsj_markets')[0], 0)
        self.assertFalse(get(self.db, Source, key='rss:wsj_markets').flash)

    def test_cli_errors_exit_1(self):
        self.assertEqual(self._cli('enable', 'rss:none')[0], 1)
        self.assertEqual(self._cli('add-xlist', 'not-a-number')[0], 1)
        self.assertEqual(self._cli('weight', 'rss:none', '9')[0], 1)


if __name__ == '__main__':
    unittest.main()
