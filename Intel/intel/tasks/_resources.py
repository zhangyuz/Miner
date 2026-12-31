from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import utcnow

LINKER_MAX_AGE = timedelta(hours=24)

_held: dict[str, tuple[int, datetime, Any]] = {}


def reset() -> None:
    _held.clear()


def _in_this_process(name: str, max_age: timedelta = timedelta.max) -> Any:
    pid, built_at, obj = _held.get(name, (None, datetime.min, None))
    return obj if pid == os.getpid() and utcnow() - built_at <= max_age else None


def _keep(name: str, obj: Any) -> Any:
    _held[name] = (os.getpid(), utcnow(), obj)
    return obj


def embedder(build: Callable[[], Any] | None = None) -> Any:
    from intel.process.embed import FastEmbedder  # pylint: disable=import-outside-toplevel
    return _in_this_process('embedder') or _keep('embedder', (build or FastEmbedder)())


def headlines() -> Any:
    from intel.process.alike import Headlines  # pylint: disable=import-outside-toplevel
    return _in_this_process('headlines') or _keep('headlines', Headlines(embedder()))


def vector_store(connect: Callable[[], Any] | None = None) -> Any:
    held = _in_this_process('vector_store')
    if held is not None:
        return held
    from intel.store.vectors import VectorStore  # pylint: disable=import-outside-toplevel
    store = (connect or VectorStore.connect)()
    try:
        store.ensure_collections()
    except Exception:
        store.close()
        raise
    return _keep('vector_store', store)


def drop_vector_store() -> None:
    held = _in_this_process('vector_store')
    _held.pop('vector_store', None)
    if held is not None:
        held.close()


def linker(db: Database, build: Callable[[Database], Any] | None = None) -> Any:
    fresh = _in_this_process('linker', LINKER_MAX_AGE)
    if fresh is not None:
        return fresh
    from intel.process.tickers import MIN_UNIVERSE, build_dictionary  # pylint: disable=import-outside-toplevel
    built = (build or build_dictionary)(db)
    if len(built.symbols) < MIN_UNIVERSE:
        return _in_this_process('linker') or built
    return _keep('linker', built)


def llm_client(db: Database, settings: IntelSettings) -> Any:
    from intel.llm.claude import ClaudeClient  # pylint: disable=import-outside-toplevel
    return ClaudeClient(db, settings)


def llm_client_of_a_mail(db: Database, settings: IntelSettings) -> Any:
    from intel.llm.patient import PatientClient  # pylint: disable=import-outside-toplevel
    return PatientClient(llm_client(db, settings))
