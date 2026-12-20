from unittest import TestCase
from unittest.mock import MagicMock, patch

import requests

from detonator import chunk_discord_content, send_discord_bot_messages


class DiscordNotifyTestCase(TestCase):
    def test_chunk_empty(self):
        self.assertEqual(chunk_discord_content(''), [''])

    def test_chunk_short(self):
        self.assertEqual(chunk_discord_content('hello'), ['hello'])

    def test_chunk_splits_long(self):
        text = 'a' * 5000
        parts = chunk_discord_content(text, max_len=2000)
        self.assertTrue(all(len(p) <= 2000 for p in parts))
        self.assertEqual(''.join(parts).replace('\n', ''), text)

    @patch('detonator._discord_notify.time.sleep', autospec=True)
    @patch('detonator._discord_notify.requests.post')
    def test_post_retries_on_429_then_succeeds(self, mock_post, _mock_sleep):
        responses = []
        for _ in range(2):
            r429 = MagicMock()
            r429.status_code = 429
            r429.json.return_value = {'retry_after': 0.05}
            responses.append(r429)
        r200 = MagicMock()
        r200.status_code = 200
        r200.json.return_value = {}
        responses.append(r200)
        mock_post.side_effect = responses

        r = send_discord_bot_messages(
            'hello',
            bot_token='test.token.here',
            channel_ids=['123456789012345678'],
            user_ids=[],
        )
        self.assertTrue(r.ok)
        self.assertEqual(mock_post.call_count, 3)

    @patch('detonator._discord_notify.requests.post')
    def test_send_channel_only(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {}
        mock_post.return_value = mock_resp

        r = send_discord_bot_messages(
            'hello world',
            bot_token='test.token.here',
            channel_ids=['123456789012345678'],
            user_ids=[],
        )
        self.assertTrue(r.ok)
        self.assertEqual(mock_post.call_count, 1)
        url = mock_post.call_args[0][0]
        self.assertIn('/channels/123456789012345678/messages', url)

    @patch('detonator._discord_notify.requests.post')
    def test_send_dm_opens_then_posts(self, mock_post):
        def side_effect(url, **_kwargs):
            r = MagicMock()
            if '/users/@me/channels' in url:
                r.status_code = 200
                r.json.return_value = {'id': '999888777666555444'}
            else:
                r.status_code = 200
                r.json.return_value = {}
            return r

        mock_post.side_effect = side_effect

        r = send_discord_bot_messages(
            'hi',
            bot_token='test.token.here',
            channel_ids=[],
            user_ids=['111222333444555666'],
        )
        self.assertTrue(r.ok)
        self.assertGreaterEqual(mock_post.call_count, 2)

    @patch('detonator._discord_notify.requests.post')
    def test_extra_message_fields_are_sent_with_the_content(self, mock_post):
        mock_post.return_value = MagicMock(status_code=200)
        send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'],
                                  message_fields={'allowed_mentions': {'parse': []}})
        self.assertEqual(mock_post.call_args.kwargs['json'], {'content': 'hi', 'allowed_mentions': {'parse': []}})

    @patch('detonator._discord_notify.requests.post', side_effect=requests.ConnectionError('unreachable'))
    def test_a_network_failure_is_reported_not_raised(self, _mock_post):
        r = send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'])
        self.assertEqual((r.ok, r.errors), (False, ['1: ConnectionError']))

    @patch('detonator._discord_notify.requests.post', side_effect=requests.ConnectionError('unreachable'))
    def test_a_network_failure_opening_a_dm_is_reported_not_raised(self, _mock_post):
        r = send_discord_bot_messages('hi', bot_token='t', channel_ids=[], user_ids=['1'])
        self.assertFalse(r.ok)
        self.assertIn('ConnectionError', r.errors[0])

    @patch('detonator._discord_notify.time.sleep')
    @patch('detonator._discord_notify.requests.post')
    def test_a_lost_answer_is_retried_under_the_same_nonce(self, mock_post, _sleep):
        mock_post.side_effect = [requests.ReadTimeout(), MagicMock(status_code=200)]
        self.assertTrue(send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'], once=True).ok)
        first, second = (c.kwargs['json'] for c in mock_post.call_args_list)
        self.assertEqual(first, second)
        self.assertTrue(first['enforce_nonce'])
        self.assertLessEqual(len(first['nonce']), 25)

    @patch('detonator._discord_notify.requests.post', return_value=MagicMock(status_code=200))
    def test_a_later_resend_has_the_same_nonces_and_other_messages_differ(self, mock_post):
        for text, channel in (('a' * 2500, '1'), ('a' * 2500, '1'), ('b', '1'), ('b', '2')):
            send_discord_bot_messages(text, bot_token='t', channel_ids=[channel], once=True)
        nonces = [c.kwargs['json']['nonce'] for c in mock_post.call_args_list]
        self.assertEqual(nonces[:2], nonces[2:4])
        self.assertEqual(len(set(nonces)), 4)

    @patch('detonator._discord_notify.time.sleep')
    @patch('detonator._discord_notify.requests.post', side_effect=requests.ConnectionError())
    def test_an_unreachable_discord_is_given_up_after_a_second_try(self, mock_post, _sleep):
        r = send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'], once=True)
        self.assertEqual((r.ok, mock_post.call_count), (False, 2))

    def test_send_no_token(self):
        r = send_discord_bot_messages('x', bot_token='', channel_ids=['1'])
        self.assertFalse(r.ok)
        self.assertIn('token', r.errors[0].lower())

    def test_send_no_destinations(self):
        r = send_discord_bot_messages('x', bot_token='abc', channel_ids=[], user_ids=[])
        self.assertFalse(r.ok)
