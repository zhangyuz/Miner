from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from intel.contracts import utcnow

log = logging.getLogger(__name__)

URL_ENV, DEFAULT_URL = 'INTEL_QDRANT_URL', 'http://qdrant:6333'
TIMEOUT_S = 30
DIM = 768
READ_PAGE = 1000
_KEYWORD, _DATETIME = qm.PayloadSchemaType.KEYWORD, qm.PayloadSchemaType.DATETIME
ITEM_INDEXES = {'item_id': _KEYWORD, 'published_at': _DATETIME, 'story_id': _KEYWORD}
THEME_INDEXES = {'theme_id': _KEYWORD, 'status': _KEYWORD}


class QdrantTransport(httpx.HTTPTransport):
    """Qdrant closes a connection that is idle for 5 s and loses a request sent at that moment, so an older one is not
    used again and a request without an answer is sent once more. Every request here may be repeated.
    """

    def __init__(self):
        super().__init__(limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=2.0))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            return super().handle_request(request)
        except (httpx.RemoteProtocolError, httpx.ReadError) as exc:
            log.warning('qdrant lost %s %s, sending it again: %s', request.method, request.url.path, exc)
            return super().handle_request(request)


def _new_version() -> str:
    return utcnow().strftime('%Y%m%d%H%M%S') + f'{uuid.uuid4().int % 10**6:06d}'


def _point_id(kind: str, key: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'intel:{kind}:{key}'))


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc)


def _stamp(value: datetime) -> str:
    return value.isoformat(timespec='microseconds') + 'Z'


def _any_of(key: str, values: Sequence[str]) -> qm.FieldCondition:
    return qm.FieldCondition(key=key, match=qm.MatchAny(any=list(values)))


def unit(vec) -> np.ndarray:
    vec = np.asarray(vec, dtype=float)
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm else vec


@dataclass(frozen=True)
class ItemPoint:
    item_id: str
    vector: Sequence[float]
    published_at: datetime
    story_id: str | None = None

    def payload(self) -> dict[str, Any]:
        return {'item_id': self.item_id, 'published_at': _stamp(self.published_at), 'story_id': self.story_id}


@dataclass(frozen=True)
class Hit:
    key: str
    score: float
    payload: dict[str, Any] = field(default_factory=dict)


class VectorStore:
    """The live collections are aliases, so that a rebuilt index can be switched in at once."""

    def __init__(self, client: QdrantClient, dim: int = DIM, prefix: str = '', *, version: str = ''):
        self.client, self.dim, self.prefix, self.version = client, dim, prefix, version
        suffix = f'_{version}' if version else ''
        self.items, self.themes = f'{prefix}intel_items{suffix}', f'{prefix}intel_themes{suffix}'

    @classmethod
    def connect(cls, url: str = '') -> VectorStore:
        url = url or os.environ.get(URL_ENV, '').strip() or DEFAULT_URL
        return cls(QdrantClient(url=url, timeout=TIMEOUT_S, transport=QdrantTransport()))

    def close(self) -> None:
        self.client.close()

    def _collections(self) -> tuple[tuple[str, dict[str, Any], Any], ...]:
        params = qm.VectorParams(size=self.dim, distance=qm.Distance.COSINE, on_disk=True)
        return ((self.items, ITEM_INDEXES, params), (self.themes, THEME_INDEXES, {'centroid': params, 'seed': params}))

    def ensure_collections(self) -> None:
        for name, indexes, vectors in self._collections():
            if self.client.collection_exists(name):
                info = self.client.get_collection(name)
                if info.config.params.vectors != vectors:
                    raise RuntimeError(f'Qdrant collection {name} holds vectors {info.config.params.vectors!r}, '
                                       f'expected {vectors!r}; run `python -m intel.rebuild_vectors --yes`')
                missing = set(indexes) - set(info.payload_schema or {})
            else:
                target = name if self.version else f'{name}_{_new_version()}'
                self.client.create_collection(target, vectors_config=vectors, on_disk_payload=True)
                if not self.version:
                    self._point_aliases({name: target})
                missing = set(indexes)
            for field_name in missing:
                self.client.create_payload_index(name, field_name, field_schema=indexes[field_name])

    def _point_aliases(self, targets: dict[str, str]) -> None:
        old = self._alias_targets()
        self.client.update_collection_aliases(change_aliases_operations=[
            *(qm.DeleteAliasOperation(delete_alias=qm.DeleteAlias(alias_name=alias)) for alias in targets
              if alias in old),
            *(qm.CreateAliasOperation(create_alias=qm.CreateAlias(collection_name=target, alias_name=alias))
              for alias, target in targets.items())])

    def _alias_targets(self) -> dict[str, str]:
        return {a.alias_name: a.collection_name for a in self.client.get_aliases().aliases
                if a.alias_name in (self.items, self.themes)}

    def staging(self) -> VectorStore:
        return VectorStore(self.client, self.dim, self.prefix, version=_new_version())

    def swap_in(self, staging: VectorStore) -> None:
        replaced = self._alias_targets()
        self._point_aliases({self.items: staging.items, self.themes: staging.themes})
        for target in replaced.values():
            try:
                self.client.delete_collection(target)
            except Exception:  # pylint: disable=broad-exception-caught
                log.exception('the replaced collection %s could not be deleted; delete it by hand', target)

    def is_served_by(self, staging: VectorStore) -> bool:
        return bool({staging.items, staging.themes} & set(self._alias_targets().values()))

    def drop_collections(self) -> None:
        for name in (*self._alias_targets().values(), self.items, self.themes):
            if self.client.collection_exists(name):
                self.client.delete_collection(name)

    def _check(self, vector: Sequence[float]) -> list[float]:
        if len(vector) != self.dim:
            raise ValueError(f'vector has {len(vector)} dimensions, store expects {self.dim}')
        return [float(v) for v in vector]

    def upsert_items(self, points: Sequence[ItemPoint]) -> int:
        if points:
            self.client.upsert(self.items, points=[
                qm.PointStruct(id=_point_id('item', p.item_id), vector=self._check(p.vector), payload=p.payload())
                for p in points])
        return len(points)

    def set_story(self, item_ids: Sequence[str], story_id: str) -> None:
        if item_ids:
            self.client.set_payload(self.items, payload={'story_id': story_id}, points=qm.FilterSelector(
                filter=qm.Filter(must=[_any_of('item_id', item_ids)])))

    def item_vectors(self, item_ids: Sequence[str]) -> dict[str, np.ndarray]:
        out = {}
        for start in range(0, len(item_ids), READ_PAGE):
            found = self.client.retrieve(self.items,
                                         ids=[_point_id('item', i) for i in item_ids[start:start + READ_PAGE]],
                                         with_payload=['item_id'], with_vectors=True)
            out |= {r.payload['item_id']: np.asarray(r.vector, dtype=np.float32) for r in found}
        return out

    def count_items(self) -> int:
        return self.client.count(self.items, exact=True).count

    def search_items(self, vector: Sequence[float], *, limit: int, since: datetime, until: datetime,
                     score_threshold: float, exclude_ids: Sequence[str] = ()) -> list[Hit]:
        """Only items that already belong to a story."""
        found = self.client.query_points(
            self.items, query=self._check(vector), limit=limit, with_payload=True, score_threshold=score_threshold,
            query_filter=qm.Filter(
                must=[qm.FieldCondition(key='published_at',
                                        range=qm.DatetimeRange(gte=_aware(since), lt=_aware(until)))],
                must_not=[qm.IsEmptyCondition(is_empty=qm.PayloadField(key='story_id')),
                          _any_of('item_id', exclude_ids)]))
        return [Hit(p.payload['item_id'], p.score, p.payload) for p in found.points]

    def upsert_theme(self, theme_id: str, *, centroid: Sequence[float], seed: Sequence[float], status: str) -> None:
        self.client.upsert(self.themes, points=[qm.PointStruct(
            id=_point_id('theme', theme_id), vector={'centroid': self._check(centroid), 'seed': self._check(seed)},
            payload={'theme_id': theme_id, 'status': status})])

    def theme_vector(self, theme_id: str, using: str = 'centroid') -> np.ndarray | None:
        found = self.client.retrieve(self.themes, ids=[_point_id('theme', theme_id)], with_vectors=[using])
        return np.asarray(found[0].vector[using], dtype=np.float32) if found and found[0].vector else None

    def search_themes(self, vector: Sequence[float], *, limit: int, statuses: Sequence[str],
                      score_threshold: float | None = None) -> list[Hit]:
        found = self.client.query_points(
            self.themes, query=self._check(vector), limit=limit, using='centroid', with_payload=True,
            score_threshold=score_threshold, query_filter=qm.Filter(must=[_any_of('status', statuses)]))
        return [Hit(p.payload['theme_id'], p.score, p.payload) for p in found.points]

    def delete_themes(self, theme_ids: Sequence[str]) -> None:
        if theme_ids:
            self.client.delete(self.themes, points_selector=qm.PointIdsList(
                points=[_point_id('theme', t) for t in theme_ids]))


def prune_items(store: VectorStore, days: int, now: datetime) -> int:
    old = qm.Filter(must=[qm.FieldCondition(key='published_at',
                                            range=qm.DatetimeRange(lt=_aware(now - timedelta(days=days))))])
    count = store.client.count(store.items, count_filter=old, exact=True).count
    if count:
        store.client.delete(store.items, points_selector=qm.FilterSelector(filter=old))
    return count
