"""The thread that reads Yahoo's live quotes; a stand-in takes the place of Yahoo."""
import unittest
from queue import Queue
from threading import Event
from unittest import mock

from dataminer import _live_quote_source
from dataminer._live_quote_source import LiveQuoteSource

WATCHDOG_S = 30


class StandInYahoo:
    """Each connection waits for the test, which sends a quote or an error, or ends it with None."""

    def __init__(self):
        self.connections, self.while_connecting = Queue(), lambda: None

    def __call__(self, verbose):
        connection = mock.Mock(news=Queue(), sent=[])
        connection.subscribe.side_effect = lambda symbols: (connection.sent.append(('+', sorted(symbols))),
                                                            self.while_connecting())
        connection.unsubscribe.side_effect = lambda symbols: connection.sent.append(('-', sorted(symbols)))
        connection.close.side_effect = lambda: connection.news.put(None)

        def listen(handle):
            self.connections.put(connection)
            while news := connection.news.get(timeout=WATCHDOG_S):
                if isinstance(news, Exception):
                    raise news
                handle(news)
        connection.listen.side_effect = listen
        return connection

    def connected(self) -> mock.Mock:
        return self.connections.get(timeout=WATCHDOG_S)


class LiveQuoteSourceTest(unittest.TestCase):
    def setUp(self):
        self.yahoo, self.quotes = StandInYahoo(), Queue()
        self.enterContext(mock.patch.object(_live_quote_source, 'WebSocket', self.yahoo))
        self.enterContext(mock.patch.object(_live_quote_source, 'RETRY_S', .01))

    def follow(self, *symbols: str) -> LiveQuoteSource:
        source = LiveQuoteSource(self.quotes.put, set(symbols))
        source.start()
        self.addCleanup(source.join, WATCHDOG_S)
        self.addCleanup(source.stop)
        return source

    def test_the_quotes_come_back_after_the_connection_ended_or_broke(self):
        self.follow('NVDA', 'BRK-B')
        for end in (None, OSError('reset')):
            yahoo = self.yahoo.connected()
            self.assertEqual(yahoo.sent[0], ('+', ['BRK-B', 'NVDA']))
            yahoo.news.put({'id': 'NVDA'})
            self.assertEqual(self.quotes.get(timeout=WATCHDOG_S), {'id': 'NVDA'})
            yahoo.news.put(end)
        self.yahoo.connected()

    def test_only_what_changed_is_asked_for(self):
        source = self.follow('NVDA')
        yahoo = self.yahoo.connected()
        yahoo.sent.clear()
        source.follow({'NVDA', 'AAPL'})
        source.follow({'AAPL'})
        self.assertEqual(yahoo.sent, [('+', ['AAPL']), ('-', ['NVDA'])])

    def test_what_is_wanted_while_the_connection_is_made_is_asked_for(self):
        source = LiveQuoteSource(self.quotes.put, {'NVDA'})
        self.yahoo.while_connecting = lambda: source.socket or source.follow({'NVDA', 'AAPL'})
        source.start()
        self.assertIn(('+', ['AAPL', 'NVDA']), self.yahoo.connected().sent)
        source.stop()
        source.join(WATCHDOG_S)

    def test_a_broken_connection_does_not_stop_a_new_wish(self):
        source = self.follow('NVDA')
        yahoo = self.yahoo.connected()
        yahoo.subscribe.side_effect = OSError('reset')
        source.follow({'NVDA', 'AAPL'})
        yahoo.news.put(None)
        self.assertEqual(self.yahoo.connected().sent[0], ('+', ['AAPL', 'NVDA']))

    def test_nobody_waits_until_yahoo_answers_the_goodbye(self):
        source, answered, answer = self.follow('NVDA'), [], Event()
        yahoo = self.yahoo.connected()
        yahoo.close.side_effect = lambda: answered.append(answer.wait(WATCHDOG_S)) or yahoo.news.put(None)
        source.stop()
        self.assertEqual(answered, [])
        answer.set()

    def test_it_ends_when_it_is_stopped(self):
        source = self.follow('NVDA')
        self.yahoo.connected()
        source.stop()
        source.join(WATCHDOG_S)
        self.assertEqual((source.is_alive(), source.daemon), (False, True))
        self.assertTrue(self.yahoo.connections.empty())
