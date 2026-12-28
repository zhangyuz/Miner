from __future__ import annotations

from datetime import datetime, timedelta

from intel.originals import Original, Reading
from intel.store import SPECS, find, originals_as_of, record_reading, save_originals

from _intel_testdb import IntelDbTestCase

T = datetime(2026, 12, 28, 14, 0)
MINUTE = timedelta(minutes=1)


def original(text: str = 'text', minutes: int = 0, **fields) -> Original:
    return Original(**{'item_id': 'rss:1', 'source_key': 'rss:cnbc', 'title': 'title', 'text': text,
                       'fetched_at': T + minutes * MINUTE} | fields)


class ArchiveTest(IntelDbTestCase):
    def as_of(self, minutes: int, **window) -> list[str]:
        return [o.text for o in originals_as_of(self.db, T + minutes * MINUTE, **window)]

    def test_a_changed_text_is_another_version_and_changed_counts_are_not(self):
        self.assertEqual(save_originals(self.db, [original(raw={'likes': 1})]), 1)
        self.assertEqual(save_originals(self.db, [original(minutes=5, raw={'likes': 9})]), 0)
        self.assertEqual([save_originals(self.db, [original(text, minutes)])
                          for text, minutes in (('corrected', 10), ('corrected', 15), ('text', 20))], [1, 0, 1])
        self.assertEqual(save_originals(self.db, [original('text', 25, title='new headline')]), 1)
        self.assertEqual([(o.text, o.title, o.raw) for o in find(self.db, Original, {}, sort=[('fetched_at', 1)])],
                         [('text', 'title', {'likes': 1}), ('corrected', 'title', {}), ('text', 'title', {}),
                          ('text', 'new headline', {})])

    def test_only_what_was_known_at_the_moment_is_read(self):
        save_originals(self.db, [original('first', 0, published_at=T + timedelta(days=1)),
                                 original('other', 3, item_id='x:2', published_at=T - timedelta(days=9))])
        save_originals(self.db, [original('corrected', 10)])
        self.assertEqual([self.as_of(m) for m in (-1, 0, 2, 3, 9, 10)],
                         [[], ['first'], ['first'], ['first', 'other'], ['first', 'other'], ['other', 'corrected']])
        self.assertEqual(self.as_of(10, after=T + 3 * MINUTE), ['corrected'])

    def test_sources_and_parts_have_their_own_versions(self):
        save_originals(self.db, [original('a'), original('b', source_key='rss:wsj'), original('c', part='transcript')])
        self.assertEqual(save_originals(self.db, [original('a', 5), original('b', 5, source_key='rss:wsj'),
                                                  original('c', 5, part='transcript')]), 0)
        self.assertCountEqual(self.as_of(5), ['a', 'b', 'c'])

    def test_nothing_in_the_archive_can_be_changed(self):
        self.assertEqual(SPECS[Original].immutable, frozenset(Original.model_fields))


class ReadingTest(IntelDbTestCase):
    def test_a_long_pause_starts_another_span(self):
        for minutes in (0, 5, 60, 180, 185):
            record_reading(self.db, 'rss:cnbc', T + minutes * MINUTE)
        record_reading(self.db, 'rss:wsj', T + 60 * MINUTE)
        spans = find(self.db, Reading, {'source_key': 'rss:cnbc'}, sort=[('since', 1)])
        self.assertEqual([((r.since - T) / MINUTE, (r.until - T) / MINUTE) for r in spans], [(0, 60), (180, 185)])
