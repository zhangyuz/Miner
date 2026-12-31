from __future__ import annotations

import logging

import requests

from intel.contracts import Item
from intel.fetch import fetch, picture_type
from intel.llm.base import Picture
from intel.store import is_picture

log = logging.getLogger(__name__)

MAX_PICTURES = 4
MAX_PICTURE_BYTES = 5_000_000


def pictures_of(item: Item) -> tuple[Picture, ...]:
    """After a timeout the rest is not waited for, because the other posts of the round wait too."""
    loaded = []
    for url in filter(is_picture, item.media[:MAX_PICTURES]):
        try:
            body = fetch(f'{url}?name=medium', MAX_PICTURE_BYTES)
        except (requests.HTTPError, ValueError) as exc:
            log.info('%s: %r', url, exc)
            continue
        except Exception as exc:  # pylint: disable=broad-exception-caught
            log.warning('%s: %r', url, exc)
            break
        if kind := picture_type(body):
            loaded.append(Picture(f'image/{kind}', body))
    return tuple(loaded)
