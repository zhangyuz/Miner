"""WP7.1: email delivery (breaking alerts, pre-market brief, close report). Never sends mail: the
sender is a recording fake; the LLM is FakeLLM. Snapshot inputs are derived from the WP8.1 corpus
(regenerate the expected files with INTEL_UPDATE_SNAPSHOTS=1 after an intended rendering change)."""
from __future__ import annotations

import email
import email.policy
import hashlib
import html as htmllib
import json
import os
import re
import unittest
from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path
from unittest.mock import patch

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import (Alert, AlertKind, AlertUpdate, Annotation, Item, Story, YoutubeVideo,
                             alert_id)
from intel.deliver import email as em
from intel.deliver.email import (BreakingItem, BreakingPayload, BriefInput, CallLine, ItemLine,
                                 ReasonTerm, StoryLine, ThemeLine, VideoLine)
from intel.llm.base import Outcome
from intel.llm.fake import FakeLLM
from intel.store import find, get, insert_new

from _intel_testdb import IntelDbTestCase

HERE = Path(__file__).resolve().parent
CORPUS = HERE / 'fixtures' / 'wp8.1'
SNAPSHOTS = HERE / 'fixtures' / 'wp7.1'
RECEIVERS = ['me@example.com']
S = DEFAULTS


@cache
def _key() -> dict:
    return json.loads((CORPUS / 'key.json').read_text(encoding='utf-8'))


@cache
def _ann() -> dict:
    return json.loads((CORPUS / 'llm.json').read_text(encoding='utf-8'))['annotate']


@cache
def _slots() -> dict:
    return json.loads((CORPUS / 'llm_slots.json').read_text(encoding='utf-8'))


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _url(item_id: str, author: str) -> str:
    if item_id.startswith('x:'):
        return f'https://x.com/{author}/status/{item_id[2:]}'
    return f'https://{author}/news/{item_id[4:12]}'


def _kind(item_id: str) -> str:
    return 'rss' if item_id.startswith('rss:') else 'x_account'


def fed_cut_payload(**overrides) -> BreakingPayload:
    """The WP8.1 planted breaking event (Fed emergency cut) as a breaking payload."""
    key, ann = _key(), _ann()
    story, burst = key['stories']['brk_fed_cut'], key['breaking']['burst']
    items = tuple(BreakingItem(item_id=b['item_id'], author=b['author'], source_kind=_kind(b['item_id']),
                               published_at=_at(b['published_at']), url=_url(b['item_id'], b['author']),
                               text=ann[b['item_id']]['summary_zh']) for b in burst[:4])
    tickers = sorted({t for i in story['items'] for t in key['items'][i]['tickers']})
    fields = dict(story_id='st_0123456789ab', title_zh=ann[burst[0]['item_id']]['summary_zh'],
                  first_seen=_at(story['first_seen']), author_count=len(story['authors']),
                  source_kinds=tuple(story['source_kinds']), items=items, tickers=tuple(tickers),
                  reason=_slots()['breaking_confirm'][0]['output']['reason'],
                  at=_at(burst[3]['published_at']))
    fields.update(overrides)
    return BreakingPayload(**fields)


def _story_line(name: str) -> StoryLine:
    key, ann = _key(), _ann()
    story = key['stories'][name]
    items = tuple(ItemLine(author=key['items'][i]['author'], source_kind=_kind(i),
                           published_at=_at(key['items'][i]['published_at']),
                           text=ann[i]['summary_zh'], url=_url(i, key['items'][i]['author']))
                  for i in story['items'][:3])
    return StoryLine(story_id='st_' + hashlib.sha1(name.encode()).hexdigest()[:12],
                     title=ann[story['items'][0]]['summary_zh'], first_seen=_at(story['first_seen']),
                     last_seen=_at(story['first_seen']) + timedelta(hours=3),
                     author_count=len(story['authors']), item_count=len(story['items']),
                     source_kinds=tuple(story['source_kinds']),
                     tickers=tuple(sorted({t for i in story['items'] for t in key['items'][i]['tickers']})),
                     items=items)


def _theme(name: str, stage: str, score: float, reasons: list[tuple[str, float, str]]) -> ThemeLine:
    theme = _key()['themes'][name]
    return ThemeLine(theme_id='th_' + hashlib.sha1(name.encode()).hexdigest()[:12],
                     name_zh=theme['name_zh'], name_en=theme['name_en'], stage=stage, score=score,
                     reasons=tuple(ReasonTerm(term=t, contribution=c, text=x) for t, c, x in reasons),
                     tickers=tuple(theme['basket']))


def close_report_input() -> BriefInput:
    """Day 2 close report of the WP8.1 corpus with every section filled (Wave 5 shapes)."""
    slots = _slots()
    judge = {e.get('theme'): e['output']['reason'] for e in slots['theme_judge']}
    fed = fed_cut_payload()
    fed_line = StoryLine(story_id=fed.story_id, title=fed.title_zh, first_seen=fed.first_seen,
                         last_seen=fed.first_seen + timedelta(hours=2), author_count=fed.author_count,
                         item_count=11, source_kinds=fed.source_kinds, tickers=fed.tickers,
                         items=tuple(ItemLine(i.author, i.source_kind, i.published_at, i.text, i.url)
                                     for i in fed.items[:3]))
    rising = _theme('ai_nuclear', 'emerging', 0.78,
                    [('attn_accel', 0.31, '关注度加速：近 24 小时提及是 7 日均值的 2.6 倍'),
                     ('diffusion', 0.22, '从小众账户扩散到主流媒体和中文视频'),
                     ('rs_change', 0.18, judge['ai_nuclear'])])
    fading = _theme('glp1', 'fading', 0.71,
                    [('sentiment_extreme', 0.29, '情绪一边倒（看多占 92%）'),
                     ('attn_accel', 0.24, '关注度见顶回落'), ('rs_change', 0.18, judge['glp1'])])
    videos = tuple(VideoLine(title=title, channel=channel, summary=summary, published_at=_at(at),
                             url=f'https://www.youtube.com/watch?v={vid}')
                   for vid, title, channel, at in (
                       ('synVid0002b', '核电是新的AI交易吗？Oklo、星座能源、NuScale 全解析', '合成美股频道',
                        '2026-12-09T15:00:00'),
                       ('synVid0001a', 'Why GLP-1 stocks only go up: Lilly, Viking, Hims & Hers',
                        'Synthetic Markets TV', '2026-12-08T22:00:00'))
                   for summary in [next(e['output']['summary_zh'] for e in slots['video_summary']
                                        if e.get('video_id') == vid)])
    calls = (CallLine(rising.theme_id, rising.name_zh, 'rise', 0.78, '20261209'),
             CallLine(fading.theme_id, fading.name_zh, 'fade', 0.71, '20261202', -0.034, None))
    return BriefInput(kind='close', day=date(2026, 12, 9), start=_at('2026-12-09T13:30:00'),
                      end=_at('2026-12-09T22:30:00'), breaking=(fed_line,),
                      top_stories=tuple(_story_line(n) for n in ('rs1_oklo_ppa', 'rs4_dc_power_demand',
                                                                 'rs2_nuscale_nrc', 'rs3_centrus_haleu')),
                      videos=videos, themes=(rising, fading), rising=(rising,), fading=(fading,),
                      calls=calls,
                      narrative=next(e['output']['summary_zh'] for e in slots['brief']
                                     if e.get('kind') == 'close'))


class Recorder:
    """Fake ``HtmlSend``: records calls, returns ``ok``; never touches SMTP."""

    def __init__(self, ok: bool = True, raises: bool = False):
        self.ok, self.raises, self.calls = ok, raises, []

    def __call__(self, subject, text, html, receivers):
        self.calls.append((subject, text, html, list(receivers)))
        if self.raises:
            raise RuntimeError('smtp down')
        return self.ok


def brief_llm(**kwargs) -> FakeLLM:
    return FakeLLM({'generate': {'brief': _slots()['brief']}}, **kwargs)


def _snapshot(test: unittest.TestCase, name: str, actual: str) -> None:
    path = SNAPSHOTS / name
    if os.environ.get('INTEL_UPDATE_SNAPSHOTS') == '1':
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(actual, encoding='utf-8')
    test.assertEqual(actual, path.read_text(encoding='utf-8'), f'snapshot {name} differs')


def _visible(html: str) -> str:
    return htmllib.unescape(re.sub(r'<[^>]+>', ' ', html))


# ---------------------------------------------------------------- config

class ConfigTest(unittest.TestCase):
    def test_email_section_present(self):
        cfg = DEFAULTS.email
        self.assertGreater(cfg.max_html_bytes, 10_000)
        self.assertLessEqual(cfg.max_html_bytes, 102_000)        # Gmail clips larger messages
        self.assertGreaterEqual(cfg.pending_resend_minutes, 1)
        self.assertEqual(cfg.tz, 'America/New_York')

    def test_unknown_tz_rejected(self):
        with self.assertRaises(ValueError):
            IntelSettings.model_validate({'email': {'tz': 'Mars/Olympus'}})


# ---------------------------------------------------------------- rendering

EVIL = '<script>alert(1)</script>"><img src=x onerror=alert(2)>&'


class RenderTest(unittest.TestCase):
    def test_breaking_snapshot(self):
        out = em.render_breaking(fed_cut_payload(), S)
        self.assertEqual(out.subject, '【突发】美联储在非例行会议上紧急降息50个基点，市场剧烈波动。')
        self.assertIn('首次 12-09 08:31 ET', out.text)                  # 13:31 UTC in ET
        self.assertIn('https://x.com/syn_fedwatcher/status/2130656458306486686', out.html)
        _snapshot(self, 'breaking.html', out.html)
        _snapshot(self, 'breaking.txt', out.text)

    def test_breaking_update(self):
        out = em.render_breaking(fed_cut_payload(update_kind='update', update_text='美债收益率大跌，银行股走弱。',
                                                 at=_at('2026-12-09T14:10:00')), S)
        self.assertTrue(out.subject.startswith('【突发·更新】'))
        self.assertIn('进展', out.html)
        self.assertIn('美债收益率大跌，银行股走弱。', out.text)
        self.assertIn('更新 12-09 09:10 ET', out.text)

    def test_close_report_snapshot(self):
        out = em.render_brief(close_report_input(), S)
        self.assertEqual(out.subject, '收盘日报 2026-12-09')
        visible = _visible(out.html)
        for heading in ('要点', '突发', '热门事件', '即将上涨', '即将向下', '活跃主题', '视频摘要', '判断记录'):
            self.assertIn(heading, visible)
        self.assertIn('attn_accel（+0.31）：关注度加速', out.text)         # per-term reasons
        self.assertIn('Hims &amp; Hers', out.html)
        _snapshot(self, 'close.html', out.html)
        _snapshot(self, 'close.txt', out.text)

    def test_injection_escaped(self):
        item = BreakingItem('x:1', EVIL, 'x_account', _at('2026-12-09T13:31:00'),
                            url='javascript:alert(3)', text=EVIL)
        data = BreakingItem('x:2', 'a', 'x_account', _at('2026-12-09T13:32:00'),
                            url='data:text/html,<script>alert(4)</script>', text='ok')
        quoted = BreakingItem('x:3', 'b', 'rss', _at('2026-12-09T13:33:00'),
                              url='https://ok.example.com/a?b="><script>', text='ok')
        out = em.render_breaking(fed_cut_payload(title_zh=EVIL, reason=EVIL, tickers=(EVIL,),
                                                 items=(item, data, quoted)), S)
        for page in (out.html,):
            self.assertNotIn('<script', page)
            self.assertNotIn('<img', page)
            self.assertNotIn('javascript:', page)
            self.assertNotIn('data:text', page)
            self.assertIn('&lt;script&gt;', page)
        self.assertIn('href="https://ok.example.com/a?b=&quot;&gt;&lt;script&gt;"', out.html)
        self.assertEqual(out.html.count('href='), 1)
        self.assertNotIn('\n', out.subject)

        brief = replace_brief(narrative=EVIL, top_stories=(), themes=None, fading=(), breaking=(StoryLine('st_000000000001', EVIL,
                              _at('2026-12-09T14:00:00'), _at('2026-12-09T15:00:00'), 3, 3,
                              (EVIL,), (EVIL,), (ItemLine(EVIL, EVIL, _at('2026-12-09T14:00:00'), EVIL,
                                                          'javascript:x'),)),),
                              rising=(ThemeLine('th_000000000001', EVIL, EVIL, EVIL, 1.0,
                                                (ReasonTerm(EVIL, EVIL, 0.5),), (EVIL,)),),
                              videos=(VideoLine(EVIL, EVIL, EVIL, _at('2026-12-09T14:00:00'),
                                                'vbscript:x'),),
                              calls=(CallLine('th_000000000001', EVIL, EVIL, 1.0, '20261209'),))
        page = em.render_brief(brief, S).html
        self.assertNotIn('<script', page)
        self.assertNotIn('<img', page)
        self.assertNotIn('href=', page)

    def test_subject_has_no_line_breaks(self):
        out = em.render_breaking(fed_cut_payload(title_zh='第一行\r\nBcc: x@example.com\n第三行'), S)
        self.assertNotRegex(out.subject, r'[\r\n]')
        self.assertLessEqual(len(out.subject), S.email.subject_chars)

    def test_long_title_truncated(self):
        long = '超长标题' * 200
        out = em.render_breaking(fed_cut_payload(title_zh=long, reason='理' * 1000), S)
        self.assertLessEqual(len(out.subject), S.email.subject_chars)
        self.assertNotIn('超长标题' * 40, out.html)
        self.assertIn('…', out.text)
        self.assertNotIn('理' * (S.email.text_chars + 1), out.text)

    def test_empty_sections(self):
        brief = BriefInput(kind='premarket', day=date(2026, 12, 9), start=_at('2026-12-08T22:30:00'),
                           end=_at('2026-12-09T13:30:00'))
        out = em.render_brief(brief, S)
        self.assertEqual(out.subject, '盘前简报 2026-12-09')
        visible = _visible(out.html)
        self.assertIn('突发', visible)
        self.assertIn('无', visible)
        for absent in ('即将上涨', '即将向下', '活跃主题', '判断记录'):     # Wave-5 sections: None
            self.assertNotIn(absent, visible)
        self.assertIn('突发：\n  无', out.text)

    def test_html_byte_cap(self):
        story = _story_line('rs1_oklo_ppa')
        big = replace(story, title='很长的标题' * 50,
                      items=tuple(replace(i, text='很长的正文' * 100) for i in story.items))
        brief = replace_brief(breaking=(big,) * 500, top_stories=(big,) * 500)
        settings = IntelSettings.model_validate({'email': {'max_breaking': 500, 'max_top_stories': 500,
                                                           'max_html_bytes': 20_000}})
        out = em.render_brief(brief, settings)
        self.assertLessEqual(len(out.html.encode()), 20_000)
        self.assertIn('内容过长，列表已截短。', out.html)

    def test_safe_url(self):
        self.assertEqual(em.safe_url(' https://a.example.com/x '), 'https://a.example.com/x')
        self.assertEqual(em.safe_url('HTTP://a.example.com'), 'HTTP://a.example.com')
        for bad in ('javascript:alert(1)', 'JaVaScRiPt:x', 'data:text/html,x', 'ftp://a.example.com',
                    '//a.example.com/x', 'https://', 'https://a.example.com/a b', 'https://a\n.com', ''):
            self.assertEqual(em.safe_url(bad), '', bad)


def replace_brief(**fields) -> BriefInput:
    from dataclasses import replace as _replace
    return _replace(close_report_input(), **fields)


def replace(obj, **fields):
    from dataclasses import replace as _replace
    return _replace(obj, **fields)
