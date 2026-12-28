from __future__ import annotations

from datetime import datetime, timedelta

from intel.contracts import Source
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

    def test_half_a_character_fails_no_batch(self):
        save_originals(self.db, [original('rate cut \ud83d', author='\ud83d\ude00 a'), original(item_id='rss:2')])
        self.assertEqual([(o.text, o.author) for o in find(self.db, Original, {}, sort=[('item_id', 1)])],
                         [('rate cut \ufffd', '\U0001f600 a'), ('text', '')])

    def test_nothing_in_the_archive_can_be_changed(self):
        self.assertEqual(SPECS[Original].immutable, frozenset(Original.model_fields))

    def test_of_entries_with_one_id_the_first_is_followed(self):
        with self.assertLogs('intel.store.originals', 'WARNING') as logs:
            for minutes in range(3):
                save_originals(self.db, [original('a', minutes), original('b', minutes), original('a', minutes)])
        self.assertEqual(len(logs.output), 3)
        self.assertEqual([o.text for o in find(self.db, Original, {})], ['a'])


class ReadingTest(IntelDbTestCase):
    def spans(self, minutes, **fields) -> list[tuple[float, float]]:
        source = Source(key='rss:a', kind='rss', name='a', url='https://a.example', added_at=T, **fields)
        self.db.intel_reading.delete_many({'source_key': source.key})
        for minute in minutes:
            record_reading(self.db, source, T + minute * MINUTE)
        return [((r.since - T) / MINUTE, (r.until - T) / MINUTE)
                for r in find(self.db, Reading, {'source_key': source.key}, sort=[('since', 1)])]

    def test_a_long_pause_starts_another_span(self):
        record_reading(self.db, Source(key='rss:b', kind='rss', name='b', url='https://b.example', added_at=T), T)
        self.assertEqual(self.spans((0, 5, 65, 126, 130)), [(0, 65), (126, 130)])
        self.assertEqual(self.spans((0, 61, 181, 302), fetch_minutes=60), [(0, 181), (302, 302)])

    def test_a_reading_that_skipped_something_starts_another_span(self):
        source = Source(key='xlist:1', kind='x_list', name='a', added_at=T)
        for minute, complete in ((0, True), (5, False), (10, True)):
            record_reading(self.db, source, T + minute * MINUTE, complete)
        self.assertEqual([((r.since - T) / MINUTE, (r.until - T) / MINUTE)
                          for r in find(self.db, Reading, {}, sort=[('since', 1)])], [(0, 0), (5, 10)])
