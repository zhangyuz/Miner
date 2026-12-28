from __future__ import annotations

import gzip
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import bson

from intel import backup
from intel.backup import KEPT_DAYS, MIRRORED, NOT_MIRRORED_NOTE, run_backup_round
from intel.config import DEFAULTS
from intel.originals import Original
from intel.store import save_originals

from _intel_testdb import IntelDbTestCase

NIGHT = datetime(2026, 12, 28, 7, 0)


class BackupTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        save_originals(self.db, [Original(item_id=f'x:{n}', source_key='x:a', text='原文', fetched_at=NIGHT)
                                 for n in range(3)])

    def run_at(self, now=NIGHT, folder=None):
        return run_backup_round(self.db, DEFAULTS, folder or self.folder, now)

    def test_every_intel_collection_can_be_read_back(self):
        self.db['ticker'].insert_one({'other': 'module'})
        self.assertEqual(self.run_at().errors, [])
        night = self.folder / '2026-12-28'
        with gzip.open(night / 'intel_original.bson.gz') as file:
            self.assertEqual([d['text'] for d in bson.decode_file_iter(file)], ['原文'] * 3)
        self.assertTrue((night / 'intel_item.bson.gz').exists())
        self.assertFalse((night / 'ticker.bson.gz').exists())

    def test_old_nights_go_except_the_first_of_a_month(self):
        for name in ('2026-11-01', '2026-11-02', 'notes'):
            (self.folder / name).mkdir()
        oldest_kept = NIGHT - timedelta(days=KEPT_DAYS)
        for at in (oldest_kept - timedelta(days=1), oldest_kept, NIGHT, NIGHT):
            self.assertTrue(self.run_at(at).ok)
        self.assertEqual({p.name for p in self.folder.iterdir()},
                         {'2026-11-01', 'notes', f'{oldest_kept:%Y-%m-%d}', '2026-12-28'})

    def test_a_damaged_copy_fails_and_replaces_nothing(self):
        self.run_at()
        kept = (self.folder / '2026-12-28' / 'intel_original.bson.gz').read_bytes()
        with mock.patch.object(backup, '_documents_in', return_value=1), \
                self.assertRaisesRegex(ValueError, 'read back'):
            self.run_at()
        self.assertEqual((self.folder / '2026-12-28' / 'intel_original.bson.gz').read_bytes(), kept)

    def test_a_crash_while_a_night_is_replaced_loses_no_copy(self):
        self.run_at()
        rename = Path.rename

        def killed_before_the_new_night(path, target):
            if path.name == 'unfinished':
                raise OSError('killed')
            return rename(path, target)
        with mock.patch.object(Path, 'rename', killed_before_the_new_night), self.assertRaises(OSError):
            self.run_at()
        self.assertTrue((self.folder / '2026-12-28' / 'intel_original.bson.gz').exists())
        (self.folder / '2026-12-28').rename(self.folder / '2026-12-28.replaced')
        self.assertTrue(self.run_at(NIGHT + timedelta(days=1)).ok)
        self.assertEqual({p.name for p in self.folder.iterdir()}, {'2026-12-28', '2026-12-29'})

    def test_a_night_that_waits_for_the_external_disk_is_told(self):
        def notes(days, mirrored):
            (self.folder / MIRRORED).write_text(mirrored)
            result = self.run_at(NIGHT + timedelta(days=days))
            self.assertTrue(result.ok)
            return result.skipped
        self.assertEqual(self.run_at().skipped, [])
        self.assertEqual(notes(1, ''), [])
        self.assertEqual(notes(2, ''), [NOT_MIRRORED_NOTE])
        self.assertEqual(notes(2, '2026-12-28'), [])
        self.assertEqual(notes(3, '2026-12-28'), [NOT_MIRRORED_NOTE])

    def test_nights_without_a_backup_are_no_missing_copies(self):
        self.run_at()
        (self.folder / MIRRORED).write_text('2026-12-28')
        self.assertEqual(self.run_at(NIGHT + timedelta(days=5)).skipped, [])

    def test_a_failed_copy_gives_its_space_back(self):
        (self.folder / '2026-02-02').write_text('a file, not a night')
        with mock.patch.object(backup, '_copy', side_effect=OSError('disk full')), self.assertRaises(OSError):
            self.run_at()
        self.assertEqual({p.name for p in self.folder.iterdir()}, {'2026-02-02'})
        self.assertTrue(self.run_at().ok)
        self.assertEqual({p.name for p in self.folder.iterdir()}, {'2026-02-02', '2026-12-28'})

    def test_without_the_mounted_folder_nothing_is_written(self):
        with self.assertRaises(FileNotFoundError):
            self.run_at(folder=self.folder / 'missing')
