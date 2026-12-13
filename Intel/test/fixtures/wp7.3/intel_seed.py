"""Synthetic intel documents for the read-only API/MCP tests (WP7.3/7.4). No real accounts or lists.

Plain dicts in the stored shape of ``intel.contracts`` (naive UTC datetimes), so packages that must not
import ``intel`` (minerservice, MinerMCP) can insert them raw. ``Intel/test`` validates every document
against the contracts, which keeps this file honest.

Load it by path (the directory name has a dot):
    spec = importlib.util.spec_from_file_location('intel_seed', <this file>)
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta

BASE = datetime(2026, 12, 10, 14, 0)
# Searches in the tests run "now" = NOW: every item but OLD_ITEM is inside a 30-day window.
NOW = BASE + timedelta(hours=6)

TH_AI = 'th_a1a1a1a1a1a1'
TH_INS = 'th_b2b2b2b2b2b2'
TH_OLD = 'th_c3c3c3c3c3c3'
TH_DORM = 'th_d4d4d4d4d4d4'
ST_AI = 'st_111111111111'
ST_INS = 'st_222222222222'
ST_LOOSE = 'st_333333333333'

TRANSCRIPT = 'datacenter capex keeps rising and gpu supply stays tight. ' * 40   # > 600 chars


def _ann(summary: str, tickers: list[dict], **over) -> dict:
    doc = {'lang': 'en', 'market_relevant': True, 'event_type': 'guidance', 'stance': 'bullish',
           'is_fact': True, 'breaking_candidate': False, 'summary_zh': summary, 'entities': [],
           'tickers': tickers, 'model': 'fake-model', 'annotated_at': BASE + timedelta(hours=3)}
    doc.update(over)
    return doc


def _item(item_id: str, kind: str, published_at: datetime, text: str, **over) -> dict:
    doc = {'item_id': item_id, 'kind': kind, 'source_key': 'x:list-synthetic', 'author': 'analyst_a',
           'published_at': published_at, 'fetched_at': published_at + timedelta(minutes=1), 'title': '',
           'text': text, 'url': '', 'links': [], 'media': [], 'list_ids': [], 'quoted_id': None,
           'retweeted_id': None, 'reply_to_id': None, 'lang': 'en', 'tickers': [], 'story_id': None,
           'ann': None, 'ann_attempts': 0, 'ann_error': '', 'embedded_at': None, 'linked_at': None,
           'clustered_at': None, 'date_estimated': False}
    doc.update(over)
    return doc


ITEMS = [
    # Every field populated: the contract round-trip test uses this one.
    _item('x:1001', 'tweet', BASE, '$NVDA guidance raised, datacenter demand strong',
          url='https://example.com/x/1001', links=['https://example.com/a'], media=['https://example.com/m.png'],
          list_ids=['list-synthetic'], quoted_id='x:900', retweeted_id='x:901', reply_to_id='x:902',
          tickers=['NVDA'], story_id=ST_AI, ann_attempts=1, ann_error='retry once',
          embedded_at=BASE + timedelta(minutes=2), linked_at=BASE + timedelta(minutes=2),
          clustered_at=BASE + timedelta(minutes=3), date_estimated=True,
          ann=_ann('英伟达上调指引，数据中心需求强劲', [{'symbol': 'NVDA', 'source': 'cashtag', 'stance': 'bullish'}],
                   entities=['Nvidia'], breaking_candidate=True)),
    _item('x:1002', 'tweet', BASE + timedelta(minutes=30), '英伟达 算力 需求 继续 超预期 (S&P 500)',
          author='analyst_b', lang='zh', tickers=['NVDA'], story_id=ST_AI),
    _item('rss:feed-a:abc', 'news', BASE + timedelta(hours=1), 'Berkshire Hathaway insurance float grows again',
          source_key='rss:feed-a', author='', title='Berkshire float grows', url='https://example.com/news/abc',
          tickers=['BRK.B'], story_id=ST_INS,
          ann=_ann('伯克希尔保险浮存金继续增长', [], event_type='earnings', stance='neutral')),
    _item('yt:vid0001', 'video', BASE + timedelta(hours=2), TRANSCRIPT, source_key='yt:channel-synthetic',
          author='channel-synthetic', title='GPU supply update', tickers=['AMD'], story_id=ST_AI),
    _item('x:1003', 'tweet', BASE - timedelta(days=40), 'datacenter old post from last quarter'),
]
OLD_ITEM = 'x:1003'

STORIES = [
    {'story_id': ST_AI, 'first_seen': BASE, 'last_seen': BASE + timedelta(hours=2), 'item_count': 3,
     'author_count': 3, 'source_kinds': ['x_list', 'youtube'], 'breaking': True,
     'breaking_confirmed_at': BASE + timedelta(minutes=10), 'title_zh': '英伟达上调指引', 'tickers': ['NVDA', 'AMD'],
     'primary_theme_id': TH_AI, 'secondary_theme_ids': [TH_INS]},
    {'story_id': ST_INS, 'first_seen': BASE + timedelta(hours=1), 'last_seen': BASE + timedelta(hours=1),
     'item_count': 1, 'author_count': 1, 'source_kinds': ['rss'], 'breaking': False,
     'breaking_confirmed_at': None, 'title_zh': '伯克希尔浮存金', 'tickers': ['BRK.B'],
     'primary_theme_id': TH_INS, 'secondary_theme_ids': []},
    {'story_id': ST_LOOSE, 'first_seen': BASE - timedelta(hours=1), 'last_seen': BASE - timedelta(hours=1),
     'item_count': 1, 'author_count': 1, 'source_kinds': ['x_list'], 'breaking': False,
     'breaking_confirmed_at': None, 'title_zh': '', 'tickers': [], 'primary_theme_id': None,
     'secondary_theme_ids': []},
]


def _theme(theme_id: str, name_zh: str, name_en: str, last_active: datetime, **over) -> dict:
    doc = {'theme_id': theme_id, 'name_zh': name_zh, 'name_en': name_en, 'description': '', 'keywords': [],
           'basket': [], 'stage': 'nascent', 'status': 'active', 'first_seen': BASE - timedelta(days=20),
           'last_active': last_active, 'merged_into': None, 'reactivated_at': None, 'split_candidate': False,
           'lineage': []}
    doc.update(over)
    return doc


THEMES = [
    _theme(TH_AI, 'AI 算力', 'AI compute', BASE + timedelta(hours=2), description='GPU and datacenter build-out',
           keywords=['GPU', '数据中心', 'datacenter'], stage='emerging',
           basket=[{'symbol': 'NVDA', 'weight': 0.25}, {'symbol': 'AMD', 'weight': 0.2}],
           reactivated_at=BASE - timedelta(days=3), split_candidate=True,
           lineage=[{'at': BASE - timedelta(days=5), 'op': 'merge_in', 'other_id': TH_OLD}]),
    _theme(TH_INS, '保险浮存金', 'Insurance float', BASE + timedelta(hours=1), stage='mainstream',
           basket=[{'symbol': 'BRK.B', 'weight': 0.25}]),
    _theme(TH_OLD, '旧算力主题', 'Old compute theme', BASE - timedelta(days=5), stage='dormant', status='merged',
           merged_into=TH_AI,   # the ticker view must answer with the survivor TH_AI
           basket=[{'symbol': 'NVDA', 'weight': 0.25}, {'symbol': 'TSM', 'weight': 0.25}],
           lineage=[{'at': BASE - timedelta(days=5), 'op': 'merged_into', 'other_id': TH_AI}]),
    _theme(TH_DORM, '沉寂主题', 'Dormant theme', BASE - timedelta(days=10), stage='dormant', status='dormant'),
]

_FULL_METRIC = {
    'stage': 'emerging', 'mentions_w': 12.5, 'authors': 7.0, 'source_kinds': 2.0, 'diffusion': 0.4,
    'sentiment': 0.3, 'sentiment_extreme': 0.1, 'disagreement': 0.2, 'new_authors': 3.0, 'news_share': 0.05,
    'gdelt_volume': 0.001, 'age_days': 20.0, 'reactivated': False, 'attn_ratio': 1.8, 'attn_accel': 0.6,
    'attn_z30': 2.1, 'rs_spy_5d': 0.03, 'rs_spy_20d': 0.05, 'rs_change': 0.02, 'pct_above_ma20': 0.8,
    'pct_above_ma50': 0.6, 'volume_ratio': 1.4, 'rise_score': 0.72, 'fade_score': 0.1,
    'contributions': {'attn_accel': 0.3, 'rs_change': 0.2},
}
_EMPTY_METRIC = {key: ({} if key == 'contributions' else None) for key in _FULL_METRIC}

METRICS = [
    {'theme_id': TH_AI, 'period': 'day', 'ts': datetime(2026, 12, 8), **_EMPTY_METRIC},
    {'theme_id': TH_AI, 'period': 'day', 'ts': datetime(2026, 12, 9), **_EMPTY_METRIC, 'rise_score': 0.5},
    {'theme_id': TH_AI, 'period': 'day', 'ts': datetime(2026, 12, 10), **_FULL_METRIC},
    {'theme_id': TH_AI, 'period': 'hour', 'ts': datetime(2026, 12, 10, 14), **_EMPTY_METRIC},
    {'theme_id': TH_INS, 'period': 'day', 'ts': datetime(2026, 12, 10), **_EMPTY_METRIC},
]

CALLS = [
    {'theme_id': TH_AI, 'trade_date': '20261209', 'as_of': datetime(2026, 12, 9, 21), 'created_at':
     datetime(2026, 12, 9, 22, 15), 'direction': 'rise', 'score': 0.72, 'stage': 'emerging',
     'reasons': ['关注度加速', '相对强弱转强'], 'contributions': {'attn_accel': 0.3, 'rs_change': 0.2},
     'basket': [{'symbol': 'NVDA', 'weight': 0.25}, {'symbol': 'AMD', 'weight': 0.2}], 'excess_5d': 0.031,
     'excess_20d': 0.044, 'graded_5d_at': datetime(2026, 12, 16, 22), 'graded_20d_at': datetime(2027, 1, 8, 22)},
    {'theme_id': TH_INS, 'trade_date': '20261210', 'as_of': datetime(2026, 12, 10, 21), 'created_at':
     datetime(2026, 12, 10, 22, 15), 'direction': 'fade', 'score': 0.61, 'stage': 'mainstream',
     'reasons': ['情绪极端'], 'contributions': {'sentiment_extreme': 0.4},
     'basket': [{'symbol': 'BRK.B', 'weight': 0.25}], 'excess_5d': None, 'excess_20d': None,
     'graded_5d_at': None, 'graded_20d_at': None},
    {'theme_id': TH_AI, 'trade_date': '20261201', 'as_of': datetime(2026, 12, 1, 21), 'created_at':
     datetime(2026, 12, 1, 22, 15), 'direction': 'fade', 'score': 0.55, 'stage': 'nascent',
     'reasons': ['价格背离'], 'contributions': {'rs_change': -0.2},
     'basket': [{'symbol': 'NVDA', 'weight': 0.25}], 'excess_5d': -0.01, 'excess_20d': None,
     'graded_5d_at': datetime(2026, 12, 8, 22), 'graded_20d_at': None},
]

COLLECTIONS = {'intel_item': ITEMS, 'intel_story': STORIES, 'intel_theme': THEMES,
               'intel_theme_metric': METRICS, 'intel_call': CALLS}


def documents() -> dict[str, list[dict]]:
    """Deep copies, so a test that mutates or inserts them (insert adds ``_id``) leaves the module intact."""
    return copy.deepcopy(COLLECTIONS)


def insert_raw(db) -> None:
    """Insert every document as is (for packages that cannot import ``intel.store``)."""
    for name, docs in documents().items():
        db[name].insert_many(docs)
