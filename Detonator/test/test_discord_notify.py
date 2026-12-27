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

    def test_a_text_of_exactly_the_limit_is_left_as_it_is(self):
        self.assertEqual(chunk_discord_content('aaaaaaa\n', max_len=8), ['aaaaaaa\n'])

    def test_a_split_prefers_a_line_end_after_the_first_quarter(self):
        self.assertEqual(chunk_discord_content('aaa\nbbbbbbbb', max_len=8), ['aaa', 'bbbbbbbb'])
        self.assertEqual(chunk_discord_content('aa\nbbbbbbbb', max_len=8), ['aa\nbbbbb', 'bbb'])

    def test_the_last_piece_keeps_its_lines_together(self):
        self.assertEqual(chunk_discord_content('a' * 8 + 'bbbb\nb', max_len=8), ['a' * 8, 'bbbb\nb'])

    def test_the_smallest_limit_is_one_character(self):
        self.assertEqual(chunk_discord_content('a\nb', max_len=1), ['a', '\n', 'b'])
        with self.assertRaises(ValueError):
            chunk_discord_content('ab', max_len=0)

    def test_a_split_keeps_a_link_whole(self):
        link = '<https://x.com/a_b/status/1>'
        for before in range(1, len(link)):
            with self.subTest(before=before):
                text = 'a' * (100 - before) + link + 'c' * 90
                parts = chunk_discord_content(text, max_len=100)
                self.assertEqual(parts[0], 'a' * (100 - before))
                self.assertEqual(''.join(parts), text)

    def test_every_later_split_keeps_a_link_whole_too(self):
        text = 'a' * 100 + 'b' * 90 + '<https://x.com/a_b/status/1>' + 'c' * 60
        self.assertEqual(chunk_discord_content(text, max_len=100),
                         ['a' * 100, 'b' * 90, '<https://x.com/a_b/status/1>' + 'c' * 60])

    def test_a_link_that_just_fits_stays(self):
        link = '<https://x.com/a_b/status/1>'
        self.assertEqual(chunk_discord_content('a' * (100 - len(link)) + link + 'c', max_len=100)[1], 'c')

    def test_a_split_keeps_an_escape_with_its_character(self):
        text = 'a' * 99 + r'\*bold\*' + 'b' * 50
        self.assertEqual(chunk_discord_content(text, max_len=100), ['a' * 99, r'\*bold\*' + 'b' * 50])
        even = 'a' * 98 + r'\\' + 'b' * 50
        self.assertEqual(chunk_discord_content(even, max_len=100), ['a' * 98 + r'\\', 'b' * 50])

    def test_a_link_longer_than_a_message_is_still_split(self):
        text = '<https://x.com/' + 'a' * 300 + '>'
        parts = chunk_discord_content(text, max_len=100)
        self.assertTrue(all(len(p) <= 100 for p in parts))
        self.assertEqual(''.join(parts), text)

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
        self.assertTrue(send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'], once='a').ok)
        first, second = (c.kwargs['json'] for c in mock_post.call_args_list)
        self.assertEqual(first, second)
        self.assertTrue(first['enforce_nonce'])
        self.assertLessEqual(len(first['nonce']), 25)

    @patch('detonator._discord_notify.requests.post', return_value=MagicMock(status_code=200))
    def test_a_message_keeps_its_nonces_when_its_text_changes_and_other_messages_differ(self, mock_post):
        for text, channel, once in (('a' * 2500, '1', 'x'), ('b' * 2500, '1', 'x'), ('b', '1', 'y'), ('b', '2', 'y')):
            send_discord_bot_messages(text, bot_token='t', channel_ids=[channel], once=once)
        nonces = [c.kwargs['json']['nonce'] for c in mock_post.call_args_list]
        self.assertEqual(nonces[:2], nonces[2:4])
        self.assertEqual(len(set(nonces)), 4)

    @patch('detonator._discord_notify.requests.post')
    def test_a_resend_goes_on_after_the_parts_that_arrived(self, mock_post):
        ok, refused = MagicMock(status_code=200), MagicMock(status_code=500)
        text = 'a' * 2000 + 'b' * 2000 + 'c' * 10
        for once, answers, posted in (('x', [ok, refused], 'ab'), ('', [ok, refused, ok], 'abc')):
            with self.subTest(once=once):
                mock_post.reset_mock()
                mock_post.side_effect = answers
                r = send_discord_bot_messages(text, bot_token='t', channel_ids=['1'], once=once)
                self.assertEqual((r.ok, r.parts_sent), (False, 1))
                self.assertEqual(self._parts(mock_post), posted)
        mock_post.reset_mock()
        mock_post.side_effect = [ok, ok]
        r = send_discord_bot_messages(text, bot_token='t', channel_ids=['1'], once='x', parts_done=1)
        self.assertEqual((r.ok, r.parts_sent, self._parts(mock_post)), (True, 3, 'bc'))

    @staticmethod
    def _parts(mock_post):
        return ''.join(c.kwargs['json']['content'][0] for c in mock_post.call_args_list)

    @patch('detonator._discord_notify.time.sleep')
    @patch('detonator._discord_notify.requests.post', side_effect=requests.ConnectionError())
    def test_an_unreachable_discord_is_given_up_after_a_second_try(self, mock_post, _sleep):
        r = send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'], once='a')
        self.assertEqual((r.ok, mock_post.call_count), (False, 2))

    @patch('detonator._discord_notify.time.sleep')
    @patch('detonator._discord_notify.requests.post')
    def test_a_rate_limit_is_waited_out_a_bounded_number_of_times(self, mock_post, sleep):
        mock_post.return_value = MagicMock(status_code=429, json=lambda: {'retry_after': 3})
        r = send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'])
        self.assertEqual((r.ok, mock_post.call_count), (False, 6))
        self.assertEqual({c.args[0] for c in sleep.call_args_list}, {3.1})

    @patch('detonator._discord_notify.requests.post', return_value=MagicMock(status_code=400, json=lambda: 'bad'))
    def test_a_refusal_is_reported_with_its_status(self, _mock_post):
        r = send_discord_bot_messages('hi', bot_token='t', channel_ids=['1'])
        self.assertEqual((r.ok, r.errors), (False, ['1: HTTP 400 bad']))

    @patch('detonator._discord_notify.requests.post', return_value=MagicMock(status_code=200))
    def test_blank_ids_are_left_out_and_a_blank_token_sends_nothing(self, mock_post):
        r = send_discord_bot_messages('hi', bot_token='t', channel_ids=['', ' ', '1'], user_ids=['', ' '])
        self.assertTrue(r.ok)
        self.assertEqual(mock_post.call_count, 1)
        self.assertFalse(send_discord_bot_messages('hi', bot_token=' ', channel_ids=['1']).ok)
        self.assertEqual(mock_post.call_count, 1)

    def test_send_no_token(self):
        r = send_discord_bot_messages('x', bot_token='', channel_ids=['1'])
        self.assertFalse(r.ok)
        self.assertIn('token', r.errors[0].lower())

    def test_send_no_destinations(self):
        r = send_discord_bot_messages('x', bot_token='abc', channel_ids=[], user_ids=[])
        self.assertFalse(r.ok)
