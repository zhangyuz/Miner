from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).parents[2] / 'Deploy/intel/mirror_backups.py'
spec = importlib.util.spec_from_file_location('mirror_backups', SCRIPT)
mirror_backups = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mirror_backups)


class MirrorTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source, self.disk = Path(folder.name, 'source'), Path(folder.name, 'disk')
        self.disk.mkdir()
        self.add_night(self.source, '2026-12-28')

    def add_night(self, folder, name):
        (folder / name).mkdir(parents=True)
        (folder / name / 'intel_item.bson.gz').write_bytes(name.encode())

    def mirror(self):
        mirror_backups.mirror(self.source, self.disk)

    def nights(self):
        return {p.name for p in (self.disk / 'intel-nightly').iterdir()}

    def test_a_missing_night_is_copied_and_noted(self):
        for name in ('unfinished', '2026-12-27.replaced'):
            self.add_night(self.source, name)
        self.mirror()
        self.assertEqual((self.disk / 'intel-nightly/2026-12-28/intel_item.bson.gz').read_bytes(), b'2026-12-28')
        self.assertEqual((self.nights(), (self.source / 'mirrored').read_text()), ({'2026-12-28'}, '2026-12-28'))

    def test_the_disk_keeps_two_weeks_before_the_newest_night_and_every_first_of_a_month(self):
        for name in ('2026-11-01', '2026-12-13', '2026-12-14'):
            self.add_night(self.disk / 'intel-nightly', name)
        self.add_night(self.source, '2026-12-20')
        for _ in range(2):
            self.mirror()
            self.assertEqual(self.nights(), {'2026-11-01', '2026-12-14', '2026-12-20', '2026-12-28'})

    def test_without_any_backup_nothing_goes(self):
        self.add_night(self.disk / 'intel-nightly', '2026-10-02')
        (self.source / '2026-12-28').rename(self.source / 'unfinished')
        with self.assertRaisesRegex(SystemExit, 'no backup'):
            self.mirror()
        self.assertEqual(self.nights(), {'2026-10-02'})

    def test_a_copy_that_the_disk_does_not_confirm_is_not_kept(self):
        with mock.patch.object(mirror_backups.os, 'fsync', side_effect=OSError('disk gone')), \
                self.assertRaises(OSError):
            self.mirror()
        self.assertEqual((self.nights(), (self.source / 'mirrored').exists()), ({'partial'}, False))

    def test_a_copy_that_differs_is_not_kept(self):
        with mock.patch.object(mirror_backups.shutil, 'copyfile', lambda _, to: to.write_bytes(b'damaged')), \
                self.assertRaisesRegex(SystemExit, 'differs'):
            self.mirror()
        self.assertEqual((self.nights(), (self.source / 'mirrored').exists()), ({'partial'}, False))
        self.mirror()
        self.assertEqual(self.nights(), {'2026-12-28'})

    def test_without_the_disk_nothing_is_written(self):
        self.disk.rmdir()
        with self.assertRaisesRegex(SystemExit, 'not there'):
            self.mirror()
        self.assertFalse(self.disk.exists())
