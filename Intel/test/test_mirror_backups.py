from __future__ import annotations

import importlib.util
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).parents[2] / 'Deploy/intel/mirror_backups.py'
spec = importlib.util.spec_from_file_location('mirror_backups', SCRIPT)
mirror_backups = importlib.util.module_from_spec(spec)
sys.modules['mirror_backups'] = mirror_backups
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

    def test_the_newest_nights_and_every_first_of_a_month_stay(self):
        for name in ('2026-11-01', *(f'2026-12-{day}' for day in range(14, 28))):
            self.add_night(self.disk / 'intel-nightly', name)
        for _ in range(2):
            self.mirror()
            self.assertEqual(self.nights(), {'2026-11-01', *(f'2026-12-{day}' for day in range(15, 29))})

    def test_a_night_with_a_wrong_date_costs_no_other_night(self):
        for name in ('2026-12-27', '2027-06-20'):
            self.add_night(self.source, name)
        self.mirror()
        self.assertEqual(self.nights(), {'2026-12-27', '2026-12-28', '2027-06-20'})
        self.assertEqual((self.source / 'mirrored').read_text().split(), ['2026-12-27', '2026-12-28', '2027-06-20'])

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


class PicturesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source, self.target = Path(folder.name, 'source'), Path(folder.name, 'target')
        self.add('2026-12-26/old.jpg.part', '2026-12-27/a.jpg', '2026-12-28/b.png', '2026-12-28/c.jpg.part')

    def add(self, *names):
        for name in names:
            (self.source / name).parent.mkdir(parents=True, exist_ok=True)
            (self.source / name).write_bytes(name.encode())

    def move(self, hour=8):
        mirror_backups.move_pictures(self.source, self.target, datetime(2026, 12, 28, hour))

    def left(self):
        return {str(p.relative_to(self.source)) for p in self.source.rglob('*') if p.is_file()}

    def packed(self):
        found = {}
        for path in self.target.glob('2*.tar'):
            with tarfile.open(path) as tar:
                found[path.name] = {m.name: tar.extractfile(m).read() for m in tar}
        return found

    def test_pictures_move_to_the_disk_and_one_that_is_being_written_stays(self):
        self.move()
        self.assertEqual(self.left(), {'2026-12-28/c.jpg.part'})
        self.assertEqual({p.name for p in self.source.iterdir()}, {'2026-12-27', '2026-12-28'})
        self.add('2026-12-28/d.jpg')
        self.move(hour=17)
        self.move(hour=18)
        self.assertEqual(self.packed(), {
            '2026-12-27T080000.tar': {'2026-12-27/a.jpg': b'2026-12-27/a.jpg'},
            '2026-12-28T080000.tar': {'2026-12-28/b.png': b'2026-12-28/b.png'},
            '2026-12-28T170000.tar': {'2026-12-28/d.jpg': b'2026-12-28/d.jpg'}})

    def test_a_picture_stays_until_its_copy_is_proven(self):
        def damaged(_, to, length, **__):
            to.write(b'x' * length)
        for name, broken in (('os.fsync', mock.Mock(side_effect=OSError('disk gone'))),
                             ('tarfile.TarFile.addfile', mock.Mock()), ('tarfile.copyfileobj', damaged)):
            with mock.patch(f'mirror_backups.{name}', broken), self.assertRaises((OSError, SystemExit)):
                self.move()
            self.assertEqual((self.left() >= {'2026-12-27/a.jpg', '2026-12-28/b.png'}, self.packed()), (True, {}))
        self.move()
        self.assertEqual(len(self.packed()), 2)

    def test_no_pictures_are_no_error(self):
        mirror_backups.move_pictures(self.source / 'none', self.target, datetime(2026, 12, 28))
        self.assertEqual(self.packed(), {})
