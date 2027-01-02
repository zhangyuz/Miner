from __future__ import annotations

import contextlib
import email
import email.policy
import importlib
import json
import os
import pkgutil
import re
import sys
import unittest
import uuid
from collections import deque
from datetime import date, datetime, time, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from pymongo import MongoClient

import intel
import test_corpus as corpus
from detonator import DiscordSendResult
from intel.contracts import Item, Period, Source, Theme, ThemeMetric
from intel.ingest.youtube import FEED_URL, SubtitlesNotFound
from intel.process.annotation import annotate_user
from intel.process.embed import FastEmbedder
from intel.scoring.price import DAILY_COLLECTION
from intel.store import ensure_indexes, find, insert_new, save_items
from intel.store.vectors import VectorStore
from intel.tasks._lease import LocalLeases

import _intel_testdb
import _intel_testqdrant
from _clock import Clock
from _fake_llm import FakeLLM
from _intel_testdb import test_mongo_uri
from _intel_testqdrant import qdrant_test_client

RECEIVER = 'owner@example.com'
ENV = {'INTEL_DISCORD_BOT_TOKEN': 'not-a-token', 'INTEL_DISCORD_GUILD_ID': '99',
       'INTEL_DISCORD_CHANNELS': 'brief=12,youtube=13,themes=14,calls=15',
       'INTEL_MAIL_RECEIVERS': RECEIVER, 'MAIL_SENDER': 'sender@example.com', 'MAIL_SENDER_PWD': 'not-a-secret',
       'INTEL_X_ACCOUNTS': json.dumps([{'username': 'syn_account', 'cookies': {'auth_token': 'x', 'ct0': 'y'}}])}
CELERY_APP_MODULES = ('intel.app', 'intel.runtime')
GLP1 = 'th_b151cb1bfcb7'
FED_TITLE = '美联储在非例行会议上紧急降息50个基点'
VIDEO_POINT = '作者认为估值已经偏高'
DAY1, DAY2 = date(2026, 12, 8), date(2026, 12, 9)
COLLECTION_STARTED = timedelta(days=40)


def require_services() -> None:
    mongo, qdrant = test_mongo_uri(), _intel_testqdrant.test_qdrant_url()
    needs = (('INTEL_TEST_REQUIRE_MONGO', mongo, _intel_testdb._available()),
             ('INTEL_TEST_REQUIRE_QDRANT', qdrant, _intel_testqdrant._available()),
             ('', 'embedding model', any(corpus.MODELS.glob('models--*'))))
    for env, what, ready in needs:
        if not ready and env and os.environ.get(env) == '1':
            raise RuntimeError(f'{what} not available')
        if not ready:
            raise unittest.SkipTest(f'{what} not available')


def every_intel_module() -> list:
    for info in pkgutil.walk_packages(intel.__path__, 'intel.'):
        if info.name not in CELERY_APP_MODULES and not info.name.endswith('__main__'):
            importlib.import_module(info.name)
    return [m for name, m in list(sys.modules.items()) if name.startswith('intel.') and hasattr(m, 'utcnow')]


def _bar_date(bar: dict) -> str:
    return ''.join(bar['trade_date'].split(',')[:3])


class CorpusVectors:
    _table: dict[str, list[float]] = {}
    _model: FastEmbedder | None = None

    def embed(self, texts):
        missing = sorted({t for t in texts if t not in self._table})
        if missing:
            CorpusVectors._model = CorpusVectors._model or FastEmbedder()
            self._table.update(zip(missing, self._model.embed(missing)))
        return [self._table[t] for t in texts]


class AccountPool:
    async def get_account(self, username):
        return None

    async def add_account_cookies(self, username, cookies):
        return None

    async def get_all(self):
        return []

    async def delete_accounts(self, names):
        return None


class FakeX:
    def __init__(self, world):
        self.world, self.pool = world, AccountPool()

    async def _gql_items(self, _op, kv, toggles):
        if self.world.x_down:
            raise ConnectionError('X is down')
        for page in corpus._json(self.world.round['x'][kv['listId']])['pages']:
            yield page


class Smtp:
    def __init__(self, sent, clock):
        self.sent, self.clock = sent, clock

    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        pass

    def sendmail(self, sender, receivers, raw):
        msg = email.message_from_string(raw, policy=email.policy.default)
        parts = {p.get_content_subtype(): p.get_content() for p in msg.walk() if not p.is_multipart()}
        self.sent.append(SimpleNamespace(at=self.clock(), to=list(receivers), subject=str(msg['Subject']),
                                         text=parts.get('plain', ''), html=parts.get('html', '')))


def llm_fixtures() -> dict:
    slots = corpus._json('llm_slots.json')
    named = {s.get('theme', 'default'): s for s in slots['theme_name']}
    nuclear = [named['ai_nuclear'], {**named['ai_nuclear'], 'match': 'nuclear'}]
    return {'generate': {'theme_name': [*nuclear, named['glp1'], named['default']],
                         'brief': slots['brief'],
                         'day_summary': [{'output': {'topics': [{'topic_zh': '要闻', 'points_zh': ['合成新闻']}]}}],
                         'video_summary': [{**s, 'output': {'points_zh': [VIDEO_POINT], 'views': [], **s['output']}}
                                           for s in slots['video_summary']]}}


def _without_codes(prompt: str) -> str:
    return re.sub(r'^detected_tickers: .*$', '', prompt, flags=re.M)


class ReadingLLM(FakeLLM):
    def __init__(self, items_at):
        super().__init__(llm_fixtures())
        self._items_at, self._annotations = items_at, corpus._json('llm.json')['annotate']

    def outputs(self, purpose, prompt):
        if purpose == 'theme_assign':
            return [{'verdicts': self._verdicts(prompt)}]
        if purpose == 'digest':
            events = re.findall(r'^(\d+)\. .*?：(?:(?:\n   \d+-\d+ .*)*\n   \d+-\d+ )?(?:[\d-]{5} )?[\d:]{5} ([^；。\n]*).*((?:\n   .*)*)', prompt, re.M)
            return [{'same': [], 'events': [
                {'numbers': [n], 'category': '宏观', 'told_line': 0, 'news': '已说过' if said in told else '新事件',
                 'headline_zh': said, 'tickers': [], 'text_zh': '', 'points': []} for n, said, told in events]}]
        if purpose == 'annotate':
            published_at = datetime.fromisoformat(re.search(r'^published_at: (.*)Z$', prompt, re.M)[1])
            return [{**self._annotations[i.item_id], 'wrong_tickers': []} for i in self._items_at(published_at)
                    if _without_codes(annotate_user(i, {})) == _without_codes(prompt)]
        return super().outputs(purpose, prompt)

    @staticmethod
    def _verdicts(prompt: str) -> list[dict]:
        themes_text, stories_text = prompt.split('\nStories:\n')
        keywords = {m[1]: [k.strip().lower() for k in m[2].split(',')]
                    for m in re.finditer(r'^\[(th_\w+)\].* Keywords: (.*)$', themes_text, re.M)}
        out = []
        for block in re.split(r'^(?=\[S\d+\] candidates: )', stories_text, flags=re.M)[1:]:
            head, text = block.split('\n', 1)
            label, candidates = re.match(r'\[(S\d+)\] candidates: (.*)', head).groups()
            fits = [t for t in candidates.split(', ') if any(k in text.lower() for k in keywords[t])]
            out.append({'story': label, 'theme_id': fits[0] if fits else None, 'reason': 'keywords'})
        return out


class World:
    def __init__(self):
        self.now = datetime(2026, 12, 8)
        self.round = corpus.manifest()['rounds'][0]
        self.x_down = False
        self.mails: list[SimpleNamespace] = []
        self.posts: list[SimpleNamespace] = []
        self.chained: deque = deque()
        self.llm = ReadingLLM(lambda at: find(self.db, Item, {'published_at': at}))
        self.embedder = CorpusVectors()
        self.leases = LocalLeases()
        self._cleanups = contextlib.ExitStack()

    def clock(self) -> datetime:
        return self.now

    def open(self) -> World:
        client = MongoClient(test_mongo_uri(), serverSelectionTimeoutMS=10_000)
        name = f'intel_test_{uuid.uuid4().hex}'
        self.db = client[name]
        self._cleanups.callback(client.close)
        self._cleanups.callback(client.drop_database, name)
        ensure_indexes(self.db)
        self.qdrant = qdrant_test_client()
        self.vectors = VectorStore(self.qdrant, prefix=f'test_{uuid.uuid4().hex}_')
        self._cleanups.callback(self.qdrant.close)
        self._cleanups.callback(self._drop_collections)
        self.vectors.ensure_collections()
        for patcher in self._patches():
            self._cleanups.enter_context(patcher)
        self._seed()
        return self

    def close(self) -> None:
        self._cleanups.close()

    def _drop_collections(self) -> None:
        for col in self.qdrant.get_collections().collections:
            if col.name.startswith(self.vectors.prefix):
                self.qdrant.delete_collection(col.name)

    def _patches(self) -> list:
        from intel.ingest import news, x, x_query, youtube
        from intel.tasks import _resources, _stage, media, process
        transcripts = corpus._Transcripts(corpus._json(corpus.manifest()['transcripts']))

        class Transcripts:
            def list(inner, video_id):
                transcripts.now = self.now
                return transcripts.list(video_id)

        def no_subtitles(video_id, languages):
            raise SubtitlesNotFound('no subtitles')

        async def no_wait(seconds):
            return None

        def query_table(url):
            return json.dumps([{'exports': {'queryId': x_query.PINNED, 'operationName': x_query.OPERATION}}]).encode()

        def feed(url):
            return (corpus.CORPUS / self._feeds()[url]).read_bytes()

        modules = every_intel_module()
        return [
            *(patch.object(m, 'utcnow', self.clock) for m in modules),
            patch.dict(os.environ, {**ENV, 'HF_HUB_OFFLINE': '1'}),
            patch('detonator._mail.smtplib.SMTP_SSL', Smtp(self.mails, self.clock)),
            patch('intel.deliver.discord.send_discord_bot_messages', self._discord),
            patch('intel.llm.patient.time', Clock()),
            *(patch.object(m, 'llm_client', lambda db, settings: self.llm) for m in (_resources, process)),
            *(patch.object(m, 'vector_store', lambda: self.vectors) for m in (_resources, process)),
            patch.object(_stage, 'connect_db', lambda: self.db),
            patch.object(_stage, 'default_leases', lambda: self.leases),
            patch.object(_resources, 'embedder', lambda: self.embedder),
            patch.object(_resources, 'drop_vector_store', lambda: None),
            patch.object(x, 'run_x_round', partial(x.run_x_round, api_factory=lambda path: FakeX(self), sleep=no_wait,
                                                   fetch=query_table)),
            patch.object(news, 'run_news_round', partial(news.run_news_round, fetch=feed)),
            patch.object(youtube, 'run_youtube_round', partial(youtube.run_youtube_round, feed_fetch=feed,
                                                               transcript_api=Transcripts(), ytdlp=no_subtitles)),
            patch.object(youtube, 'worth_listening', lambda *args: False),
            patch.object(process.enrich, 'apply_async', lambda **k: self.chained.append(process.enrich)),
            patch.object(process.close_report, 'apply_async', lambda **k: self.chained.append(process.close_report)),
            patch.object(media.summarize_videos, 'apply_async',
                         lambda **k: self.chained.append(media.summarize_videos)),
        ]

    def _feeds(self) -> dict[str, str]:
        rss = {corpus.sources()[f'rss:{slug}'].url: rel for slug, rel in self.round['rss'].items()}
        return rss | {FEED_URL.format(channel_id=c): rel
                      for c, rel in self.round['youtube'].items()}

    def _seed(self) -> None:
        _resources = importlib.import_module('intel.tasks._resources')
        _resources.reset()
        self._cleanups.callback(_resources.reset)
        insert_new(self.db, list(corpus.sources().values()))
        snapshot = json.loads((corpus.HERE / 'fixtures/wp2.2/universe_snapshot.json').read_text())['rows']
        names = dict(snapshot) | {r['ticker']: r['name'] for r in corpus._json(corpus.manifest()['tickers'])}
        self.db['ticker'].insert_many([{'ticker': t, 'name': n} for t, n in names.items()])
        self._seed_history()

    def _seed_history(self) -> None:
        started = self.now - COLLECTION_STARTED
        save_items(self.db, [Item(item_id='x:1', kind='tweet', source_key='xlist:7000000000000000001',
                                  author='syn_first', published_at=started, fetched_at=started, text='first',
                                  linked_at=started, embedded_at=started, clustered_at=started)])
        key = corpus.key()
        glp1 = Theme.model_validate(key['seed_themes']['glp1']['theme'])
        insert_new(self.db, [glp1])
        texts = np.array(self.embedder.embed(key['seed_themes']['glp1']['seed_texts']))
        seed = (texts / np.linalg.norm(texts, axis=1, keepdims=True)).mean(0)
        seed = (seed / np.linalg.norm(seed)).tolist()
        self.vectors.upsert_theme(GLP1, centroid=seed, seed=seed, status=glp1.status)
        hours = []
        for day in key['prior_attention']['glp1']:
            start = datetime.fromisoformat(day['date'])
            hours += [ThemeMetric(theme_id=GLP1, period=Period.HOUR, ts=start + timedelta(hours=h),
                                  mentions_w=day['authors'] / 24) for h in range(24)]
        insert_new(self.db, hours)
        self.bars = [json.loads(line) for line in
                     (corpus.CORPUS / corpus.manifest()['bars']).read_text().splitlines()]
        self.land_bars(after='', until='20261207')

    def land_bars(self, *, after: str, until: str) -> None:
        rows = [dict(b) for b in self.bars if after < _bar_date(b) <= until]
        if rows:
            self.db[DAILY_COLLECTION].insert_many(rows)

    def at(self, when: datetime) -> None:
        self.now = when

    def run(self, task) -> bool | None:
        ok = task()
        while self.chained:
            self.chained.popleft()()
        return ok

    def collect(self, rnd: dict) -> None:
        self.round = rnd
        self.at(datetime.fromisoformat(rnd['at']))
        self.collect_x()
        self.everything_but_x()

    def collect_x(self) -> None:
        from intel.tasks import ingest
        self.run(ingest.collect_x)

    def everything_but_x(self) -> None:
        from intel.tasks import ingest, process
        for task in (ingest.collect_news, ingest.collect_youtube, process.enrich, process.assign_themes,
                     process.discover_themes, process.theme_metrics):
            self.run(task)

    def replay_feeds(self) -> None:
        from intel.tasks import ingest
        for rnd in corpus.manifest()['rounds']:
            self.round = rnd
            self.collect_x()
            self.run(ingest.collect_news)
            self.run(ingest.collect_youtube)
        self.everything_but_x()

    def _discord(self, content: str, *, channel_ids, **_options) -> DiscordSendResult:
        self.posts += [SimpleNamespace(at=self.clock(), channel=c, text=content) for c in channel_ids]
        return DiscordSendResult(ok=True)

    def discord_posts(self) -> None:
        from intel.tasks import process
        self.run(process.discord_posts)

    def health_check(self) -> None:
        from intel.tasks import process
        self.run(process.check_health)

    def grade(self, day: date) -> None:
        from intel.tasks import process
        self.at(datetime.combine(day, time(22, 20)))
        self.run(process.grade_calls)

    def x_sources(self) -> list[Source]:
        return find(self.db, Source, {'kind': 'x_list'})

    def footprint(self) -> dict:
        counted = {name: self.db[name].count_documents({}) for name in
                   ('intel_item', 'intel_story', 'intel_theme', 'intel_call', 'intel_alert')}
        return {**counted, 'mails': len(self.mails), 'posts': len(self.posts),
                'cursors': {s.key: s.cursor for s in self.x_sources()}}

    def evening(self, day: date, previous: str) -> str:
        from intel.tasks import process
        today = f'{day:%Y%m%d}'
        self.land_bars(after=previous, until=today)
        close = datetime.combine(day, time(22, 15))
        for minutes, task in ((0, process.after_close), (5, process.grade_calls)):
            self.at(close + timedelta(minutes=minutes))
            self.run(task)
        self.discord_posts()
        return today

    def morning(self, day: date) -> None:
        from intel.tasks import process
        self.at(datetime.combine(day, time(13, 30)))
        self.run(process.premarket_brief)
        self.discord_posts()

    def two_days(self) -> None:
        bars_until = '20261207'
        events = [(datetime.fromisoformat(r['at']), 1, r) for r in corpus.manifest()['rounds']]
        for day in (DAY1, DAY2):
            events += [(datetime.combine(day, time(13, 30)), 0, 'morning'),
                       (datetime.combine(day, time(22, 15)), 2, 'evening')]
        for when, _, what in sorted(events, key=lambda e: e[:2]):
            if what == 'morning':
                self.morning(when.date())
            elif what == 'evening':
                bars_until = self.evening(when.date(), bars_until)
            else:
                self.collect(what)
        self.bars_until = bars_until
