from __future__ import annotations

import hashlib
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import requests

from intel.contracts import Download, DownloadKind, Item, ItemKind
from intel.ingest import pictures
from intel.ingest._downloads import MAX_ATTEMPTS
from intel.ingest.pictures import NOT_MOVED_NOTE, run_pictures_round
from intel.store import find, get, save_items

from _intel_testdb import IntelDbTestCase

NOW = datetime(2026, 12, 28, 15, 0)
JPG, PNG = b'\xff\xd8\xff picture', b'\x89PNG\r\n\x1a\n picture'
WEBP = b'RIFF1234WEBP picture'


def media(name: str) -> str:
    return f'https://pbs.twimg.com/media/{name}'


def post(n: int, *pictures_of: str, at: datetime = NOW, **fields) -> Item:
    return Item(item_id=f'x:{n}', kind=ItemKind.TWEET, source_key='x:a', published_at=at, fetched_at=at, text='t',
                media=[media(name) for name in pictures_of], **fields)


def answer(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f'{status} answer', response=response)


class PicturesTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.web, self.asked = Path(folder.name, 'new/pictures'), {}, []

    def get(self, url: str) -> bytes:
        self.asked.append(url)
        got = self.web[url.removeprefix(media('')).removesuffix('?name=orig')]
        if isinstance(got, BaseException):
            raise got
        return got

    def run_at(self, now=NOW):
        return run_pictures_round(self.db, None, self.folder, self.get, now)

    def files(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.folder)): p.read_bytes() for p in self.folder.rglob('*') if p.is_file()}

    def test_every_picture_of_a_post_is_kept_once_in_its_original_size(self):
        self.web = {'A.jpg': JPG, 'B.png': PNG, 'C.jpg': WEBP}
        save_items(self.db, [post(1, 'A.jpg', 'B.png'), post(2, 'A.jpg'), post(3, 'C.jpg')])
        self.assertEqual([self.run_at().saved, self.run_at().saved], [3, 0])
        self.assertCountEqual(self.asked, [f'{media(name)}?name=orig' for name in self.web])
        paths = {body: f'2026-12-28/{hashlib.sha256(body).hexdigest()}.{kind}'
                 for body, kind in ((JPG, 'jpg'), (PNG, 'png'), (WEBP, 'webp'))}
        self.assertEqual(self.files(), {path: body for body, path in paths.items()})
        self.assertEqual(get(self.db, Download, url=media('A.jpg')),
                         Download(url=media('A.jpg'), kind=DownloadKind.PICTURE, attempts=1, asked_at=NOW,
                                  path=paths[JPG], size=len(JPG)))

    def test_the_newest_pictures_come_first(self):
        self.web = {name: JPG for name in ('A.jpg', 'B.jpg', 'C.jpg')}
        for n, name in enumerate(('A.jpg', 'C.jpg', 'B.jpg')):
            save_items(self.db, [post(n, name, at=NOW - timedelta(hours=n))])
        with mock.patch.object(pictures, 'PER_ROUND', 1):
            for _ in range(3):
                self.run_at()
        self.assertEqual(self.asked, [f'{media(name)}?name=orig' for name in ('A.jpg', 'C.jpg', 'B.jpg')])

    def test_only_pictures_of_posts_are_asked_for(self):
        save_items(self.db, [post(1).model_copy(update={'media': ['https://pbs.twimg.com.evil.example/media/A.jpg',
                                                                  'http://127.0.0.1/media/A.jpg']}),
                             post(2, 'OLD.jpg', at=NOW - timedelta(days=8))])
        self.assertEqual((self.run_at().saved, self.asked), (0, []))

    def test_what_is_gone_or_no_picture_is_not_asked_for_again(self):
        self.web = {'A.jpg': answer(404), 'B.jpg': b'<html>', 'C.jpg': b'RIFF1234WAVE', 'D.jpg': JPG}
        save_items(self.db, [post(1, *self.web)])
        self.assertEqual((self.run_at().saved, self.run_at(NOW + timedelta(days=6)).saved), (1, 0))
        self.assertEqual(len(self.asked), 4)
        errors = {d.url: (d.error, d.retry_at) for d in find(self.db, Download, {'error': {'$ne': ''}})}
        self.assertEqual(errors, {media('A.jpg'): ('404 answer', None), media('B.jpg'): ('not a picture', None),
                                  media('C.jpg'): ('not a picture', None)})

    def test_a_failed_download_is_tried_again_ever_later(self):
        self.web = {'A.jpg': answer(500), 'B.jpg': answer(429), 'C.jpg': answer(408),
                    'D.jpg': requests.ConnectionError('reset')}
        save_items(self.db, [post(1, *self.web)])
        self.assertEqual(self.run_at().errors, ['picture: 500 answer'])
        tried = [hour for hour in (0.9, 1, 2.9, 3, 6.9, 7, 14.9, 15, 30.9, 31, 100)
                 if self.asked.clear() or self.run_at(NOW + timedelta(hours=hour)) and len(self.asked) == 4]
        self.assertEqual((tried, len(tried) + 1), ([1, 3, 7, 15, 31], MAX_ATTEMPTS))

    def test_a_picture_that_kills_the_round_does_not_block_the_others(self):
        self.web = {'A.jpg': SystemExit()}
        save_items(self.db, [post(1, 'A.jpg')])
        with self.assertRaises(SystemExit):
            self.run_at()
        self.web['B.jpg'] = JPG
        save_items(self.db, [post(2, 'B.jpg')])
        self.assertEqual(self.run_at().saved, 1)
        self.assertEqual(get(self.db, Download, url=media('A.jpg')).error, 'not finished')

    def test_a_full_disk_fails_the_round_and_costs_no_picture(self):
        self.web = {'A.jpg': JPG}
        save_items(self.db, [post(1, 'A.jpg')])
        self.folder.mkdir(parents=True)
        self.folder.chmod(0o500)
        with self.assertRaises(PermissionError):
            self.run_at()
        self.folder.chmod(0o700)
        self.assertEqual(self.run_at(NOW + timedelta(hours=1)).saved, 1)

    def test_pictures_that_wait_two_days_for_the_external_disk_are_noted(self):
        for name, noted in (('2026-12-27/a.jpg', []), ('2026-12-26/b.part', []), ('2026-12-26/.DS_Store', []),
                            ('2026-12-26/c.jpg', [NOT_MOVED_NOTE])):
            (self.folder / name).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / name).touch()
            self.assertEqual(self.run_at().skipped, noted)

    def test_a_slow_round_leaves_the_rest_for_the_next_one(self):
        self.web = {f'{n}.jpg': JPG for n in range(9)}
        save_items(self.db, [post(1, *self.web)])
        with mock.patch.object(pictures, 'LONGEST_S', 0):
            self.assertEqual((self.run_at().saved, self.asked), (0, []))
        self.assertEqual(self.run_at().saved, 9)
