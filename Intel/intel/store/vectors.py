from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from intel.contracts import utcnow

log = logging.getLogger(__name__)

ITEMS = 'intel_items'
THEMES = 'intel_themes'
THEME_VECTORS = ('centroid', 'seed')

_ITEM_INDEXES = {
    'item_id': qm.PayloadSchemaType.KEYWORD,
    'published_at': qm.PayloadSchemaType.DATETIME,
    'kind': qm.PayloadSchemaType.KEYWORD,
    'source_key': qm.PayloadSchemaType.KEYWORD,
    'tickers': qm.PayloadSchemaType.KEYWORD,
    'story_id': qm.PayloadSchemaType.KEYWORD,
    'theme_ids': qm.PayloadSchemaType.KEYWORD,
}
_THEME_INDEXES = {
    'theme_id': qm.PayloadSchemaType.KEYWORD,
    'status': qm.PayloadSchemaType.KEYWORD,
    'last_active': qm.PayloadSchemaType.DATETIME,
}
_DATETIME_FIELDS = ('published_at', 'last_active')
_MUTABLE_ITEM_FIELDS = frozenset({'story_id', 'theme_ids'})
_SCROLL_PAGE = 256


QDRANT_URL_ENV = 'INTEL_QDRANT_URL'


def qdrant_url(configured: str, environ: Mapping[str, str] | None = None) -> str:
    env = (os.environ if environ is None else environ).get(QDRANT_URL_ENV, '').strip()
    return env or configured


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


def item_point_id(item_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'intel:item:' + item_id))


def theme_point_id(theme_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, 'intel:theme:' + theme_id))


def _rfc3339(value: datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat(timespec='microseconds') + 'Z'


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _naive(value: str) -> datetime:
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc) \
        .replace(tzinfo=None)


def _out(payload: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(payload or {})
    for name in _DATETIME_FIELDS:
        if isinstance(out.get(name), str):
            out[name] = _naive(out[name])
    return out


@dataclass(frozen=True)
class ItemPoint:
    item_id: str
    vector: Sequence[float]
    published_at: datetime
    kind: str
    source_key: str
    tickers: Sequence[str] = ()
    story_id: str | None = None
    theme_ids: Sequence[str] = ()

    def payload(self) -> dict[str, Any]:
        return {'item_id': self.item_id, 'published_at': _rfc3339(self.published_at),
                'kind': self.kind, 'source_key': self.source_key, 'tickers': list(self.tickers),
                'story_id': self.story_id, 'theme_ids': list(self.theme_ids)}


@dataclass(frozen=True)
class Hit:
    key: str
    score: float
    payload: dict[str, Any] = field(default_factory=dict)


class VectorStore:
    def __init__(self, client: QdrantClient, dim: int, prefix: str = '', *, version: str = ''):
        self.client = client
        self.dim = dim
        self.prefix = prefix
        self.version = version
        suffix = f'_{version}' if version else ''
        self.items = prefix + ITEMS + suffix
        self.themes = prefix + THEMES + suffix

    @classmethod
    def connect(cls, url: str, dim: int, timeout: int = 30) -> VectorStore:
        return cls(QdrantClient(url=url, timeout=timeout, transport=QdrantTransport()), dim)

    def _vectors_config(self, named: bool) -> qm.VectorParams | dict[str, qm.VectorParams]:
        params = qm.VectorParams(size=self.dim, distance=qm.Distance.COSINE, on_disk=True)
        return {n: params for n in THEME_VECTORS} if named else params

    def _move_to_disk(self, name: str, stored: Any, named: bool) -> None:
        vectors = stored if named else {'': stored}
        in_memory = {n: qm.VectorParamsDiff(on_disk=True) for n, v in vectors.items() if not v.on_disk}
        if in_memory:
            self.client.update_collection(
                name, vectors_config=in_memory,
                collection_params=qm.CollectionParamsDiff(on_disk_payload=True))

    def _check_schema(self, name: str, stored: Any, named: bool) -> None:
        want = self._vectors_config(named)
        if named:
            ok = isinstance(stored, dict) and set(stored) == set(want) and all(
                v.size == self.dim and v.distance == qm.Distance.COSINE for v in stored.values())
        else:
            ok = isinstance(stored, qm.VectorParams) and stored.size == self.dim and \
                stored.distance == qm.Distance.COSINE
        if not ok:
            raise RuntimeError(f'Qdrant collection {name} holds vectors {stored!r}, configured '
                               f'{want!r}; run `python -m intel.store.rebuild_vectors --yes`')

    def ensure_collections(self) -> None:
        for name, indexes, named in ((self.items, _ITEM_INDEXES, False),
                                     (self.themes, _THEME_INDEXES, True)):
            if self.client.collection_exists(name):
                info = self.client.get_collection(name)
                self._check_schema(name, info.config.params.vectors, named)
                self._move_to_disk(name, info.config.params.vectors, named)
                have = set(info.payload_schema or {})
            else:
                target = name if self.version else f'{name}_{_new_version()}'
                self.client.create_collection(target, vectors_config=self._vectors_config(named),
                                              on_disk_payload=True)
                if not self.version:
                    self.client.update_collection_aliases(change_aliases_operations=[
                        qm.CreateAliasOperation(create_alias=qm.CreateAlias(
                            collection_name=target, alias_name=name))])
                have = set()
            for field_name, schema in indexes.items():
                if field_name not in have:
                    self.client.create_payload_index(name, field_name, field_schema=schema)

    def exists(self) -> bool:
        return self.client.collection_exists(self.items)

    def _alias_targets(self) -> dict[str, str]:
        return {a.alias_name: a.collection_name for a in self.client.get_aliases().aliases
                if a.alias_name in (self.items, self.themes)}

    def staging(self) -> VectorStore:
        if self.version:
            raise ValueError('staging() is called on the live store')
        return VectorStore(self.client, self.dim, self.prefix, version=_new_version())

    def swap_in(self, staging: VectorStore) -> None:
        if self.version or not staging.version or staging.prefix != self.prefix:
            raise ValueError('swap_in(staging) is called on the live store with its staging()')
        old = self._alias_targets()
        ops: list[Any] = []
        for alias, target in ((self.items, staging.items), (self.themes, staging.themes)):
            if alias in old:
                ops.append(qm.DeleteAliasOperation(delete_alias=qm.DeleteAlias(alias_name=alias)))
            elif self.client.collection_exists(alias):
                self.client.delete_collection(alias)
            ops.append(qm.CreateAliasOperation(create_alias=qm.CreateAlias(
                collection_name=target, alias_name=alias)))
        self.client.update_collection_aliases(change_aliases_operations=ops)
        for target in old.values():
            if target not in (staging.items, staging.themes):
                try:
                    self.client.delete_collection(target)
                except Exception:  # pylint: disable=broad-exception-caught
                    log.exception('the replaced collection %s could not be deleted; delete it by hand', target)

    def is_served_by(self, staging: VectorStore) -> bool:
        return bool({staging.items, staging.themes} & set(self._alias_targets().values()))

    def drop_collections(self) -> None:
        for target in self._alias_targets().values():
            self.client.delete_collection(target)
        for name in (self.items, self.themes):
            if self.client.collection_exists(name):
                self.client.delete_collection(name)

    def _check(self, vector: Sequence[float]) -> list[float]:
        vec = [float(v) for v in vector]
        if len(vec) != self.dim:
            raise ValueError(f'vector has {len(vec)} dimensions, store expects {self.dim}')
        return vec

    def upsert_items(self, points: Sequence[ItemPoint]) -> int:
        if not points:
            return 0
        self.client.upsert(self.items, points=[
            qm.PointStruct(id=item_point_id(p.item_id), vector=self._check(p.vector),
                           payload=p.payload()) for p in points])
        return len(points)

    def set_item_payload(self, item_ids: Sequence[str], **fields: Any) -> None:
        bad = set(fields) - _MUTABLE_ITEM_FIELDS
        if bad or not fields:
            raise ValueError(f'only {sorted(_MUTABLE_ITEM_FIELDS)} can be set, got {sorted(fields)}')
        if 'theme_ids' in fields:
            fields['theme_ids'] = list(fields['theme_ids'])
        if item_ids:
            self.client.set_payload(self.items, payload=fields, points=qm.FilterSelector(
                filter=qm.Filter(must=[qm.FieldCondition(
                    key='item_id', match=qm.MatchAny(any=list(item_ids)))])))

    def item_vectors(self, item_ids: Sequence[str]) -> dict[str, list[float]]:
        if not item_ids:
            return {}
        recs = self.client.retrieve(self.items, ids=[item_point_id(i) for i in item_ids],
                                    with_payload=['item_id'], with_vectors=True)
        return {r.payload['item_id']: list(r.vector) for r in recs}

    def delete_items(self, item_ids: Sequence[str]) -> None:
        if item_ids:
            self.client.delete(self.items, points_selector=qm.PointIdsList(
                points=[item_point_id(i) for i in item_ids]))

    def delete_items_published_before(self, cutoff: datetime) -> int:
        flt = self._item_filter(until=cutoff)
        doomed = self.client.count(self.items, count_filter=flt, exact=True).count
        if doomed:
            self.client.delete(self.items, points_selector=qm.FilterSelector(filter=flt))
        return doomed

    def count_items(self) -> int:
        return self.client.count(self.items, exact=True).count

    @staticmethod
    def _item_filter(*, since: datetime | None = None, until: datetime | None = None,
                     tickers: Sequence[str] | None = None, kinds: Sequence[str] | None = None,
                     theme_id: str | None = None, with_story: bool | None = None,
                     exclude_ids: Sequence[str] = ()) -> qm.Filter | None:
        must: list[Any] = []
        must_not: list[Any] = []
        if since is not None or until is not None:
            must.append(qm.FieldCondition(key='published_at', range=qm.DatetimeRange(
                gte=_aware(since) if since else None, lt=_aware(until) if until else None)))
        if tickers:
            must.append(qm.FieldCondition(key='tickers', match=qm.MatchAny(any=list(tickers))))
        if kinds:
            must.append(qm.FieldCondition(key='kind', match=qm.MatchAny(any=list(kinds))))
        if theme_id:
            must.append(qm.FieldCondition(key='theme_ids', match=qm.MatchValue(value=theme_id)))
        if with_story is not None:
            empty = qm.IsEmptyCondition(is_empty=qm.PayloadField(key='story_id'))
            (must_not if with_story else must).append(empty)
        if exclude_ids:
            must_not.append(qm.FieldCondition(key='item_id', match=qm.MatchAny(any=list(exclude_ids))))
        if not must and not must_not:
            return None
        return qm.Filter(must=must or None, must_not=must_not or None)

    def search_items(self, vector: Sequence[float], *, limit: int,
                     since: datetime | None = None, until: datetime | None = None,
                     tickers: Sequence[str] | None = None, kinds: Sequence[str] | None = None,
                     with_story: bool | None = None, exclude_ids: Sequence[str] = (),
                     score_threshold: float | None = None) -> list[Hit]:
        res = self.client.query_points(
            self.items, query=self._check(vector), limit=limit, with_payload=True,
            score_threshold=score_threshold,
            query_filter=self._item_filter(since=since, until=until, tickers=tickers, kinds=kinds,
                                           with_story=with_story, exclude_ids=exclude_ids))
        return [Hit(p.payload['item_id'], p.score, _out(p.payload)) for p in res.points]

    def scroll_items(self, *, theme_id: str | None = None, since: datetime | None = None,
                     until: datetime | None = None, with_vectors: bool = False
                     ) -> Iterator[tuple[str, dict[str, Any], list[float] | None]]:
        flt = self._item_filter(theme_id=theme_id, since=since, until=until)
        offset = None
        while True:
            recs, offset = self.client.scroll(self.items, scroll_filter=flt, limit=_SCROLL_PAGE,
                                              offset=offset, with_payload=True,
                                              with_vectors=with_vectors)
            for r in recs:
                yield r.payload['item_id'], _out(r.payload), list(r.vector) if with_vectors else None
            if offset is None:
                return

    @staticmethod
    def _using(using: str) -> str:
        if using not in THEME_VECTORS:
            raise ValueError(f'theme vector must be one of {THEME_VECTORS}, got {using!r}')
        return using

    def upsert_theme(self, theme_id: str, *, centroid: Sequence[float], seed: Sequence[float],
                     status: str, last_active: datetime) -> None:
        self.client.upsert(self.themes, points=[qm.PointStruct(
            id=theme_point_id(theme_id),
            vector={'centroid': self._check(centroid), 'seed': self._check(seed)},
            payload={'theme_id': theme_id, 'status': status,
                     'last_active': _rfc3339(last_active)})])

    def update_theme(self, theme_id: str, *, centroid: Sequence[float] | None = None,
                     status: str | None = None, last_active: datetime | None = None) -> None:
        if centroid is not None and self.theme_vector(theme_id) is not None:
            self.client.update_vectors(self.themes, points=[qm.PointVectors(
                id=theme_point_id(theme_id), vector={'centroid': self._check(centroid)})])
        payload: dict[str, Any] = {}
        if status is not None:
            payload['status'] = status
        if last_active is not None:
            payload['last_active'] = _rfc3339(last_active)
        if payload:
            self.client.set_payload(self.themes, payload=payload, points=qm.FilterSelector(
                filter=qm.Filter(must=[qm.FieldCondition(
                    key='theme_id', match=qm.MatchValue(value=theme_id))])))

    def theme_vector(self, theme_id: str, using: str = 'centroid') -> list[float] | None:
        recs = self.client.retrieve(self.themes, ids=[theme_point_id(theme_id)],
                                    with_vectors=[self._using(using)])
        return list(recs[0].vector[using]) if recs and recs[0].vector else None

    def search_themes(self, vector: Sequence[float], *, limit: int, using: str = 'centroid',
                      statuses: Sequence[str] | None = None,
                      score_threshold: float | None = None) -> list[Hit]:
        flt = qm.Filter(must=[qm.FieldCondition(key='status', match=qm.MatchAny(any=list(statuses)))]) \
            if statuses else None
        res = self.client.query_points(self.themes, query=self._check(vector), limit=limit,
                                       using=self._using(using), query_filter=flt,
                                       with_payload=True, score_threshold=score_threshold)
        return [Hit(p.payload['theme_id'], p.score, _out(p.payload)) for p in res.points]

    def delete_themes(self, theme_ids: Sequence[str]) -> None:
        if theme_ids:
            self.client.delete(self.themes, points_selector=qm.PointIdsList(
                points=[theme_point_id(t) for t in theme_ids]))


def prune_items(store: VectorStore, *, retention_days: int, now: datetime) -> int:
    return store.delete_items_published_before(now - timedelta(days=retention_days))
