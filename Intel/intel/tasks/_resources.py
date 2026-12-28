from __future__ import annotations

import functools
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pymongo.database import Database

from intel.config import IntelSettings
from intel.config.defaults import EmbedCfg
from intel.contracts import utcnow


@dataclass
class _Held:
    pid: int
    key: Any
    obj: Any
    built_at: datetime


_held: dict[str, _Held] = {}


def reset() -> None:
    _held.clear()


def _current(name: str, key: Any) -> Any:
    held = _held.get(name)
    if held is None or held.pid != os.getpid() or held.key != key:
        return None
    return held


def _keep(name: str, key: Any, obj: Any, now: datetime | None = None) -> Any:
    _held[name] = _Held(os.getpid(), key, obj, now or utcnow())
    return obj


_EMBED_FIELDS_THAT_RELOAD_THE_MODEL = ('model', 'cache_dir', 'threads', 'max_tokens', 'dim')


def _fast_embedder(cfg: EmbedCfg, mem_arena: bool = False):
    # pylint: disable=import-outside-toplevel
    from fastembed import TextEmbedding
    from intel.process.embed import FastEmbedder
    return FastEmbedder(cfg, factory=functools.partial(TextEmbedding, enable_cpu_mem_arena=mem_arena))


def embedder(cfg: EmbedCfg, mem_arena: bool = False,
             factory: Callable[[EmbedCfg], Any] | None = None):
    key = (tuple(getattr(cfg, f) for f in _EMBED_FIELDS_THAT_RELOAD_THE_MODEL), mem_arena)
    held = _current('embedder', key)
    if held:
        if hasattr(held.obj, 'cfg'):
            held.obj.cfg = cfg
        return held.obj
    return _keep('embedder', key, factory(cfg) if factory else _fast_embedder(cfg, mem_arena))


def _connect(url: str, dim: int, timeout: int):
    from intel.store.vectors import VectorStore   # pylint: disable=import-outside-toplevel
    return VectorStore.connect(url, dim, timeout)


def vector_store(cfg: EmbedCfg, connect: Callable[[str, int, int], Any] | None = None):
    from intel.store.vectors import qdrant_url   # pylint: disable=import-outside-toplevel
    key = (qdrant_url(cfg.qdrant_url), cfg.dim, cfg.qdrant_timeout_s)
    held = _current('vector_store', key)
    if held:
        return held.obj
    store = (connect or _connect)(*key)
    try:
        store.ensure_collections()
    except Exception:
        _close(store)
        raise
    return _keep('vector_store', key, store)


def drop_vector_store() -> None:
    held = _held.pop('vector_store', None)
    if held is not None and held.pid == os.getpid():
        _close(held.obj)


def _close(store) -> None:
    try:
        store.client.close()
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def _build_dictionary(db: Database, cfg):
    from intel.process.tickers import build_dictionary  # pylint: disable=import-outside-toplevel
    return build_dictionary(db, cfg)


def linker(db: Database, settings: IntelSettings, now: datetime | None = None,
           build: Callable[[Database, Any], Any] | None = None):
    now = now or utcnow()
    cfg = settings.tickers
    held = _current('linker', cfg)
    max_age = timedelta(hours=settings.runtime.linker_max_age_hours)
    if held and now - held.built_at <= max_age:
        return held.obj
    built = (build or _build_dictionary)(db, cfg)
    if len(built.symbols) < cfg.min_universe:
        return held.obj if held else built
    return _keep('linker', cfg, built, now)
