"""Embed stored items into Qdrant ``intel_items`` (spec §4.2, §5.2).

``embed_pending`` takes items whose ``embedded_at`` is null (oldest first, at most
``EmbedCfg.max_per_round``), embeds them in batches, upserts the vectors, and only then sets
``embedded_at``. A crash in between re-embeds the same items next round; deterministic point ids
make that an overwrite, not a duplicate.
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from pymongo.database import Database

from intel.config.defaults import EmbedCfg, IntelSettings
from intel.contracts import Item, RoundResult, Story, utcnow
from intel.store import find, set_fields
from intel.store.vectors import ItemPoint, VectorStore

log = logging.getLogger(__name__)

_URL = re.compile(r'https?://\S+')
_RT = re.compile(r'^RT @\w+:\s*')
_WS = re.compile(r'\s+')


class Embedder(Protocol):
    dim: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class FastEmbedder:
    """fastembed (ONNX, CPU) model named by ``EmbedCfg.model``; loaded on first use."""

    def __init__(self, cfg: EmbedCfg, factory: Callable[..., Any] | None = None):
        self.cfg = cfg
        self.dim = cfg.dim
        self._factory = factory
        self._model = None

    def _load(self):
        if self._model is None:
            factory = self._factory
            if factory is None:
                from fastembed import TextEmbedding   # heavy import, only in the worker
                factory = TextEmbedding
            model = factory(self.cfg.model, cache_dir=os.path.expanduser(self.cfg.cache_dir),
                            threads=self.cfg.threads or None)
            if model.embedding_size != self.cfg.dim:
                raise RuntimeError(f'{self.cfg.model} gives {model.embedding_size}-d vectors, '
                                   f'EmbedCfg.dim is {self.cfg.dim}')
            self._model = model
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        model = self._load()
        return [vec.tolist() for vec in model.embed(list(texts), batch_size=self.cfg.batch_size)]


def _clean(text: str) -> str:
    return _WS.sub(' ', _URL.sub(' ', text)).strip()


def item_text(item: Item, cfg: EmbedCfg) -> str:
    """The text embedded for ``item``; '' when there is nothing to embed.

    Tweets: text without the ``RT @user:`` marker. News and videos: title, newline, text (the title
    is dropped when the text already starts with it). URLs and runs of whitespace removed; cut to
    ``max_chars``; ``text_prefix`` prepended.
    """
    body = _clean(_RT.sub('', item.text))
    title = _clean(item.title)
    if title and not body.startswith(title):
        body = f'{title}\n{body}' if body else title
    body = body[:cfg.max_chars].strip()
    return cfg.text_prefix + body if body else ''


def item_point(item: Item, vector: Sequence[float], story: Story | None) -> ItemPoint:
    theme_ids: list[str] = []
    if story is not None:
        theme_ids = ([story.primary_theme_id] if story.primary_theme_id else []) + \
            list(story.secondary_theme_ids)
    return ItemPoint(item_id=item.item_id, vector=vector, published_at=item.published_at,
                     kind=item.kind, source_key=item.source_key, tickers=list(item.tickers),
                     story_id=item.story_id, theme_ids=theme_ids)


def _stories(db: Database, items: Sequence[Item]) -> dict[str, Story]:
    ids = sorted({i.story_id for i in items if i.story_id})
    return {s.story_id: s for s in find(db, Story, {'story_id': {'$in': ids}})} if ids else {}


def embed_items(db: Database, settings: IntelSettings, embedder: Embedder, vectors: VectorStore,
                items: Sequence[Item]) -> RoundResult:
    """Embed ``items`` batch by batch; stop at the first failing batch (its items stay pending)."""
    cfg = settings.embed
    result = RoundResult()
    if embedder.dim != vectors.dim:
        result.fail(f'embedder gives {embedder.dim}-d vectors, vector store expects {vectors.dim}')
        return result
    stories = _stories(db, items)
    for start in range(0, len(items), cfg.batch_size):
        batch = items[start:start + cfg.batch_size]
        texts = [item_text(item, cfg) for item in batch]
        todo = [(item, text) for item, text in zip(batch, texts) if text]
        try:
            vecs = embedder.embed([text for _, text in todo]) if todo else []
            if len(vecs) != len(todo):
                raise RuntimeError(f'embedder returned {len(vecs)} vectors for {len(todo)} texts')
            vectors.upsert_items([item_point(item, vec, stories.get(item.story_id))
                                  for (item, _), vec in zip(todo, vecs)])
            now = utcnow()
            for item in batch:
                set_fields(db, Item, {'item_id': item.item_id}, embedded_at=now)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            result.fail(f'embed batch from {batch[0].item_id}: {type(exc).__name__}: {exc}')
            return result
        result.saved += len(todo)
        for item, text in zip(batch, texts):
            if not text:
                log.info('item %s has no text to embed; marked embedded without a vector',
                         item.item_id)
    return result


def embed_pending(db: Database, settings: IntelSettings, embedder: Embedder,
                  vectors: VectorStore) -> RoundResult:
    """One round over the backlog (items with ``embedded_at`` null), oldest first."""
    items = find(db, Item, {'embedded_at': None}, sort=[('published_at', 1)],
                 limit=settings.embed.max_per_round)
    return embed_items(db, settings, embedder, vectors, items)
