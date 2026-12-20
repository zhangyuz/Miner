"""Log messages are text: brackets in them are neither styling nor errors."""
import io
import logging
import unittest
from unittest.mock import patch

from detonator import get_logger
from rich.console import Console


class LogTest(unittest.TestCase):
    def test_a_message_with_a_bracketed_path_is_logged_as_it_is(self):
        logger = get_logger('LogTest')
        out = io.StringIO()
        with patch.object(logging.getLogger().handlers[0], 'console', Console(file=out, width=240)):
            logger.error('driver failed: %s', '[/home/miner/chromedriver] [bold]')
        self.assertIn('driver failed: [/home/miner/chromedriver] [bold]', out.getvalue())


if __name__ == '__main__':
    unittest.main()
