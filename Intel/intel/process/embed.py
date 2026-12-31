from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Protocol

from pymongo.database import Database

from intel.contracts import Item, RoundResult, StageState, utcnow
from intel.store import find, get, set_fields, upsert
from intel.store.vectors import DIM, ItemPoint, VectorStore

log = logging.getLogger(__name__)

MODEL = 'sentence-transformers/paraphrase-multilingual-mpnet-base-v2'
CACHE_DIR_ENV, DEFAULT_CACHE_DIR = 'INTEL_EMBED_CACHE_DIR', '~/.cache/miner-intel-models'
BATCH_SIZE = 32
MAX_CHARS = 1000
MAX_TOKENS = 128
MAX_PER_ROUND = 300
REBUILD_LEASE = 'vectors_rebuild'
REBUILD_LEASE_LASTS = timedelta(hours=12)

_URL = re.compile(r'https?://\S+')
_RETWEET = re.compile(r'^RT @\w+:\s*')
_SPACE = re.compile(r'\s+')


class Embedder(Protocol):
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class FastEmbedder:
    dim = DIM

    def __init__(self) -> None:
        self._model = None

    def _load(self):
        if self._model is None:
            from fastembed import TextEmbedding  # pylint: disable=import-outside-toplevel
            cache_dir = os.environ.get(CACHE_DIR_ENV, '').strip() or DEFAULT_CACHE_DIR
            model = TextEmbedding(MODEL, cache_dir=os.path.expanduser(cache_dir), enable_cpu_mem_arena=False)
            tokenizer = model.model.tokenizer
            tokenizer.enable_truncation(max_length=MAX_TOKENS,
                                        direction=(tokenizer.truncation or {}).get('direction', 'right'))
            self._model = model
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [vec.tolist() for vec in self._load().embed(list(texts), batch_size=BATCH_SIZE)]


def _clean(text: str) -> str:
    return _SPACE.sub(' ', _URL.sub(' ', text)).strip()


def text_to_embed(item: Item) -> str:
    body, title = _clean(_RETWEET.sub('', item.text)), _clean(item.title)
    if title and not body.startswith(title):
        body = f'{title}\n{body}' if body else title
    return body[:MAX_CHARS].strip()


def write_vectors(embedder: Embedder, vectors: VectorStore, items: Sequence[Item]) -> int:
    with_text = [(item, text) for item in items if (text := text_to_embed(item))]
    if not with_text:
        return 0
    vecs = embedder.embed([text for _, text in with_text])
    return vectors.upsert_items([ItemPoint(item.item_id, vec, item.published_at, item.story_id)
                                 for (item, _), vec in zip(with_text, vecs, strict=True)])


def rebuild_running(db: Database) -> bool:
    state = get(db, StageState, name=REBUILD_LEASE)
    return state is not None and state.watermark is not None and utcnow() - state.watermark < REBUILD_LEASE_LASTS


def claim_rebuild_lease(db: Database) -> bool:
    if rebuild_running(db):
        return False
    upsert(db, StageState(name=REBUILD_LEASE, watermark=utcnow()))
    return True


def set_rebuild_lease(db: Database, renewed_at: datetime | None) -> None:
    set_fields(db, StageState, {'name': REBUILD_LEASE}, watermark=renewed_at)


def embed_pending(db: Database, embedder: Embedder, vectors: VectorStore) -> RoundResult:
    result = RoundResult()
    if rebuild_running(db):
        log.info('vector rebuild in progress; embed round skipped')
        return result
    items = find(db, Item, {'embedded_at': None}, sort=[('published_at', 1)], limit=MAX_PER_ROUND)
    for start in range(0, len(items), BATCH_SIZE):
        batch = items[start:start + BATCH_SIZE]
        try:
            result.saved += write_vectors(embedder, vectors, batch)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            result.fail(f'embed batch from {batch[0].item_id}: {type(exc).__name__}: {exc}')
            return result
        now = utcnow()
        for item in batch:
            set_fields(db, Item, {'item_id': item.item_id}, embedded_at=now)
    return result
