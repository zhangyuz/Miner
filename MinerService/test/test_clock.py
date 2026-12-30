import ast
import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import minerservice
from minerservice.utils.clock import epoch_text, utc_text

NOON = datetime(2026, 12, 28, 17, 0, tzinfo=timezone.utc)
UTC_TEXT = r'^\d{4}-\d\d-\d\dT[\d:.]+\+00:00$'


def times_without_a_zone(code: str) -> list[str]:
    def zoned(call: ast.Call) -> bool:
        given = [*call.args, *(k.value for k in call.keywords)][call.func.attr == 'fromtimestamp':]
        return call.func.attr in ('now', 'fromtimestamp') and any(ast.unparse(zone) != 'None' for zone in given)
    return [ast.unparse(n) for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and ast.unparse(n.func.value).endswith('datetime')
            and n.func.attr in ('now', 'today', 'utcnow', 'fromtimestamp', 'utcfromtimestamp') and not zoned(n)]


class ClockTest(unittest.TestCase):
    def setUp(self):
        zone = mock.patch.dict(os.environ, TZ='America/Toronto')
        zone.start()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        time.tzset()

    def test_times_are_written_in_utc_with_their_offset(self):
        self.assertRegex(utc_text(), UTC_TEXT)
        self.assertLess(abs(datetime.now(timezone.utc) - datetime.fromisoformat(utc_text())), timedelta(minutes=1))

    def test_an_epoch_in_seconds_or_milliseconds_is_the_same_moment(self):
        for epoch in (NOON.timestamp(), str(int(NOON.timestamp())), NOON.timestamp() * 1000):
            self.assertEqual(epoch_text(epoch), '2026-12-28T17:00:00+00:00')
        for unknown in (None, 0, '0', '0.0', 'soon', 'nan', float('inf'), '1e17', 10 ** 400, [], -1e30):
            self.assertLess(abs(datetime.now(timezone.utc) - datetime.fromisoformat(epoch_text(unknown))),
                            timedelta(minutes=1), unknown)

    def test_no_code_writes_a_time_without_its_zone(self):
        for path in Path(minerservice.__file__).parent.rglob('*.py'):
            self.assertEqual(times_without_a_zone(path.read_text()), [], path)
        for relapse in ('datetime.now()', 'datetime.datetime.now(\n)', 'datetime.now(tz=None)', 'datetime.utcnow()',
                        'datetime.today()', 'datetime.fromtimestamp(ts)', 'f(datetime.fromtimestamp(ts), 1)'):
            self.assertEqual(len(times_without_a_zone(relapse)), 1, relapse)
        for fine in ('datetime.now(timezone.utc)', 'datetime.fromtimestamp(ts, tz=timezone.utc)'):
            self.assertEqual(times_without_a_zone(fine), [], fine)


if __name__ == '__main__':
    unittest.main()
