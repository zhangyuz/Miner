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
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from unittest.mock import patch

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import (Alert, AlertKind, AlertUpdate, Annotation, Brief, Call, Item, Story, Theme, ThemeMetric,
                             YoutubeVideo, alert_id)
from intel.deliver import email as em
from intel.deliver.email import (BriefInput, CallLine, ItemLine,
                                 ReasonTerm, StoryLine, ThemeLine, VideoLine)
from intel.llm.base import Outcome
from intel.llm.fake import FakeLLM
from intel.scoring.daily import mark_scored
from intel.store import find, get, insert_new, save_items, set_fields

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


@dataclass(frozen=True)
class PayloadItem:
    """Exactly WP3.2's ``intel.process.breaking.PayloadItem`` fields (not imported: parallel lane)."""
    item_id: str
    kind: str
    source_key: str
    source_name: str
    author: str
    published_at: datetime
    title: str
    text: str
    url: str


@dataclass(frozen=True)
class BreakingPayload:
    """Exactly WP3.2's ``intel.process.breaking.BreakingPayload`` fields."""
    alert_id: str
    story_id: str
    kind: str
    confirmed: bool
    trigger: str
    title_zh: str
    reason_zh: str
    first_seen: datetime
    detected_at: datetime
    author_count: int
    peak_authors: int
    source_kinds: tuple[str, ...]
    tickers: tuple[str, ...]
    items: tuple[PayloadItem, ...]
    update_text: str = ''


def _payload_item(item_id: str, author: str, at: str, text: str, title: str = '') -> PayloadItem:
    news = item_id.startswith('rss:')
    return PayloadItem(item_id=item_id, kind='news' if news else 'tweet',
                       source_key='rss:syn_flash' if news else 'xlist:7000000000000000001',
                       source_name='Synthetic Flash Wire' if news else 'Synthetic Macro List',
                       author='' if news else author, published_at=_at(at), title=title, text=text,
                       url=_url(item_id, author))


def fed_cut_payload(**overrides) -> BreakingPayload:
    """The WP8.1 planted breaking event (Fed emergency cut) as WP3.2 would send it."""
    key, ann = _key(), _ann()
    story, burst = key['stories']['brk_fed_cut'], key['breaking']['burst']
    items = tuple(_payload_item(b['item_id'], b['author'], b['published_at'], ann[b['item_id']]['summary_zh'],
                                story['title'] if b['item_id'].startswith('rss:') else '')
                  for b in burst[:4])
    tickers = sorted({t for i in story['items'] for t in key['items'][i]['tickers']})
    fields = dict(alert_id='breaking:st_0123456789ab', story_id='st_0123456789ab', kind='alert',
                  confirmed=True, trigger='authors', title_zh=ann[burst[0]['item_id']]['summary_zh'],
                  reason_zh=_slots()['breaking_confirm'][0]['output']['reason'],
                  first_seen=_at(story['first_seen']), detected_at=_at(burst[3]['published_at']),
                  author_count=len(story['authors']), peak_authors=5,
                  source_kinds=tuple(story['source_kinds']), tickers=tuple(tickers), items=items)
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
                         items=tuple(ItemLine(i.author or i.source_name,
                                              'rss' if i.kind == 'news' else 'x_account',
                                              i.published_at, i.title or i.text, i.url)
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
        out = em.render_breaking(fed_cut_payload(kind='update', update_text='美债收益率大跌，银行股走弱。',
                                                 detected_at=_at('2026-12-09T14:10:00')), S)
        self.assertTrue(out.subject.startswith('【突发·更新】'))
        self.assertIn('进展', out.html)
        self.assertIn('美债收益率大跌，银行股走弱。', out.text)
        self.assertIn('更新 12-09 09:10 ET', out.text)

    def test_unconfirmed(self):
        out = em.render_breaking(fed_cut_payload(confirmed=False, reason_zh=''), S)
        self.assertTrue(out.subject.startswith('【突发·未确认】'))
        self.assertIn('【突发·未确认】', _visible(out.html))
        self.assertIn('检测 12-09 08:36 ET', out.text)
        self.assertNotIn('确认 12-09', out.text)
        confirmed = em.render_breaking(fed_cut_payload(), S)
        self.assertIn('确认 12-09 08:36 ET', confirmed.text)
        self.assertNotIn('检测', confirmed.text)

    def test_update_tags_stripped(self):
        out = em.render_breaking(fed_cut_payload(
            kind='update', update_text='[authors>=8] 已有 8 位作者、11 条报道（rss, x）'), S)
        self.assertIn('进展：已有 8 位作者、11 条报道（rss, x）', out.text)
        self.assertNotIn('[authors', out.text + out.html)
        related = em.render_breaking(fed_cut_payload(
            kind='update', update_text='[related st_00000000abcd] 相关报道：银行股盘前大跌'), S)
        self.assertIn('进展：相关报道：银行股盘前大跌', related.text)
        self.assertNotIn('[related', related.text + related.html)
        self.assertNotIn('st_00000000abcd', related.text + related.html)

    def test_item_lines(self):
        text = em.render_breaking(fed_cut_payload(), S).text
        # news: feed name and its title; tweet: list name, author and the (summary) text
        self.assertIn('Synthetic Flash Wire · 新闻 · 12-09 08:33 ET: Fed emergency 50 bp cut', text)
        self.assertIn('Synthetic Macro List · syn_fedwatcher · X · 12-09 08:31 ET: 美联储', text)
        video = _payload_item('yt:vid1', 'chan', '2026-12-09T14:00:00', 'x' * 2000, '')
        video = PayloadItem(**{**video.__dict__, 'kind': 'video', 'source_name': '合成频道'})
        out = em.render_breaking(fed_cut_payload(items=(video,)), S).text
        self.assertIn('合成频道 · chan · YouTube', out)
        self.assertNotIn('x' * (S.email.text_chars + 1), out)

    def test_an_unnamed_source_that_is_the_author_is_shown_once(self):
        tweet = _payload_item('x:1', 'syn_fedwatcher', '2026-12-09T14:00:00', 'cut')
        for source_name, shown in (('x:syn_fedwatcher', 'syn_fedwatcher · X'),
                                   ('x:Syn_Fedwatcher', 'syn_fedwatcher · X'),
                                   ('Fed watcher', 'Fed watcher · syn_fedwatcher · X'),
                                   ('x:other', 'x:other · syn_fedwatcher · X')):
            with self.subTest(source_name=source_name):
                item = PayloadItem(**{**tweet.__dict__, 'source_name': source_name})
                self.assertIn(f'- {shown} · ', em.render_breaking(fed_cut_payload(items=(item,)), S).text)

    def test_close_report_snapshot(self):
        out = em.render_brief(close_report_input(), S)
        self.assertEqual(out.subject, '收盘日报 2026-12-09')
        visible = _visible(out.html)
        for heading in ('要点', '突发', '热门事件', '即将上涨', '即将向下', '活跃主题', '视频摘要', '判断记录'):
            self.assertIn(heading, visible)
        self.assertIn('（+0.31）', out.text)         # per-term reasons
        self.assertIn('Hims &amp; Hers', out.html)
        _snapshot(self, 'close.html', out.html)
        _snapshot(self, 'close.txt', out.text)

    def test_injection_escaped(self):
        item = PayloadItem('x:1', EVIL, EVIL, EVIL, EVIL, _at('2026-12-09T13:31:00'), EVIL, EVIL,
                           'javascript:alert(3)')
        data = PayloadItem('x:2', 'tweet', 'xlist:1', 'l', 'a', _at('2026-12-09T13:32:00'), '', 'ok',
                           'data:text/html,<script>alert(4)</script>')
        quoted = PayloadItem('x:3', 'news', 'rss:1', 'f', 'b', _at('2026-12-09T13:33:00'), 'ok', 'ok',
                             'https://ok.example.com/a?b="><script>')
        out = em.render_breaking(fed_cut_payload(title_zh=EVIL, reason_zh=EVIL, tickers=(EVIL,),
                                                 kind='update', update_text=EVIL,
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
                                                'vbscript:x', points=(EVIL,)),),
                              calls=(CallLine('th_000000000001', EVIL, EVIL, 1.0, '20261209'),))
        page = em.render_brief(brief, S).html
        self.assertNotIn('<script', page)
        self.assertNotIn('<img', page)
        self.assertNotIn('href=', page)

    def test_subject_has_no_line_breaks(self):
        out = em.render_breaking(fed_cut_payload(title_zh='第一行\r\nBcc: x@example.com\n第三行'), S)
        self.assertNotRegex(out.subject, r'[\r\n]')
        self.assertLessEqual(len(out.subject), S.email.subject_chars)

    def test_invisible_and_bidi_characters_stripped(self):
        self.assertEqual(em.cut('AAPL\u202e跌停', 50), 'AAPL跌停')
        hidden = ''.join(map(chr, [*range(0x202a, 0x202f), *range(0x2066, 0x206a),
                                   *range(0x200b, 0x2010), 0xfeff, *range(0x80, 0xa0)]))
        self.assertEqual(em.cut(f'a{hidden}b', 50), 'ab')
        out = em.render_breaking(fed_cut_payload(title_zh='AAPL\u202e跌停\u200b'), S)
        self.assertEqual(out.subject, '【突发】AAPL跌停')
        self.assertNotIn('\u202e', out.html + out.text)

    def test_long_title_truncated(self):
        long = '超长标题' * 200
        out = em.render_breaking(fed_cut_payload(title_zh=long, reason_zh='理' * 1000), S)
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
        settings = IntelSettings.model_validate({'email': {'max_breaking': 500, 'max_top_stories': 500,
                                                           'max_html_bytes': 20_000}})
        for videos in (None, ()):
            brief = replace_brief(breaking=(big,) * 500, top_stories=(big,) * 500, videos=videos)
            out = em.render_brief(brief, settings)
            self.assertLessEqual(len(out.html.encode()), 20_000)
            self.assertIn('内容过长，列表已截短。', out.html)

    def test_a_long_mail_loses_video_points_before_anything_else(self):
        points = tuple(f'{n} ' + '细节' * 100 for n in range(20))
        video = VideoLine('标题', '频道', '摘要', _at('2026-12-09T15:00:00'), points=points)
        brief = replace_brief(videos=(video,) * 5)
        without = em.render_brief(replace_brief(videos=(replace(video, points=()),) * 5), S)
        for room, points_left in ((5_000, True), (100, False)):
            limit = len(without.html.encode()) + room
            settings = IntelSettings.model_validate({'email': {'max_html_bytes': limit}})
            out = em.render_brief(brief, settings)
            self.assertLessEqual(len(out.html.encode()), limit)
            self.assertIn('内容过长，列表已截短。', out.html)
            self.assertEqual(out.html.count('标题'), 5)
            self.assertEqual('细节' in out.html, points_left)
            for story in (*brief.breaking, *brief.top_stories):
                self.assertIn(story.title, _visible(out.html))

    def test_a_mail_exactly_as_long_as_allowed_is_not_shortened(self):
        whole = em.render_brief(close_report_input(), S)
        settings = IntelSettings.model_validate({'email': {'max_html_bytes': len(whole.html.encode())}})
        self.assertEqual(em.render_brief(close_report_input(), settings), whole)

    def test_safe_url(self):
        self.assertEqual(em.safe_url(' https://a.example.com/x '), 'https://a.example.com/x')
        self.assertEqual(em.safe_url('HTTP://a.example.com'), 'HTTP://a.example.com')
        for bad in ('javascript:alert(1)', 'JaVaScRiPt:x', 'data:text/html,x', 'ftp://a.example.com',
                    '//a.example.com/x', 'https://', 'https://a.example.com/a b', 'https://a\n.com', '',
                    'https://a.example.com/\u3000x', 'https://a.example.com/\u00a0x',
                    'https://a.example.com/\u202ex', 'https://a.example.com/\u200bx',
                    'https://a.example.com/\x85x', 'https://a.example.com/\tx'):
            self.assertEqual(em.safe_url(bad), '', bad)


def replace_brief(**fields) -> BriefInput:
    from dataclasses import replace as _replace
    return _replace(close_report_input(), **fields)


def replace(obj, **fields):
    from dataclasses import replace as _replace
    return _replace(obj, **fields)


# ---------------------------------------------------------------- collect (test Mongo)

CLOSE_NOW = _at('2026-12-09T22:30:00')        # Wed 17:30 ET
PRE_NOW = _at('2026-12-09T13:30:00')          # Wed 08:30 ET


def _ann_of(summary: str) -> Annotation:
    return Annotation(lang='en', market_relevant=True, event_type='other', stance='neutral', is_fact=True,
                      breaking_candidate=False, summary_zh=summary, model='fake', annotated_at=PRE_NOW)


def _item(item_id: str, at: datetime, story_id: str | None, author: str = 'a', *, summary: str = '',
          url: str = '', retweet: str | None = None, kind: str = 'tweet', title: str = '',
          text: str = 'text') -> Item:
    return Item(item_id=item_id, kind=kind, source_key='xlist:1' if kind == 'tweet' else 'rss:feed',
                author=author, published_at=at, fetched_at=at, title=title, text=text, url=url,
                story_id=story_id, retweeted_id=retweet, ann=_ann_of(summary) if summary else None)


def _story(story_id: str, first: datetime, last: datetime, authors: int, items: int = 0, **fields) -> Story:
    return Story(story_id=story_id, first_seen=first, last_seen=last, item_count=items or authors,
                 author_count=authors, source_kinds=['x_account'], **fields)


class WindowTest(unittest.TestCase):
    def test_premarket_without_a_close_mail_starts_at_the_previous_weekdays_after_close_time(self):
        self.assertEqual(em.brief_window('premarket', S, PRE_NOW),
                         (date(2026, 12, 9), _at('2026-12-08T22:15:00'), PRE_NOW))
        monday = _at('2026-12-14T13:30:00')
        self.assertEqual(em.brief_window('premarket', S, monday)[1], _at('2026-12-11T22:15:00'))
        summer_monday = _at('2026-07-06T12:30:00')                   # 08:30 EDT
        self.assertEqual(em.brief_window('premarket', S, summer_monday),
                         (date(2026, 7, 6), _at('2026-07-03T21:15:00'), summer_monday))

    def test_dst_transition_mondays(self):
        # spring forward Sun 2026-03-08: Fri 17:15 EST = 22:15 UTC, Mon 08:30 EDT = 12:30 UTC
        spring = _at('2026-03-09T12:30:00')
        self.assertEqual(em.brief_window('premarket', S, spring),
                         (date(2026, 3, 9), _at('2026-03-06T22:15:00'), spring))
        self.assertEqual(em.brief_window('close', S, _at('2026-03-09T21:30:00'))[1], spring)
        # fall back Sun 2026-11-01: Fri 17:15 EDT = 21:15 UTC, Mon 08:30 EST = 13:30 UTC
        fall = _at('2026-11-02T13:30:00')
        self.assertEqual(em.brief_window('premarket', S, fall),
                         (date(2026, 11, 2), _at('2026-10-30T21:15:00'), fall))
        self.assertEqual(em.brief_window('close', S, _at('2026-11-02T22:30:00'))[1], fall)

    def test_close_starts_at_brief_time(self):
        self.assertEqual(em.brief_window('close', S, CLOSE_NOW),
                         (date(2026, 12, 9), _at('2026-12-09T13:30:00'), CLOSE_NOW))
        early = _at('2026-12-09T12:00:00')                          # before 08:30 ET: empty window
        self.assertEqual(em.brief_window('close', S, early)[1:], (early, early))


class CollectTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        t = _at('2026-12-09T15:00:00')
        insert_new(self.db, [
            _story('st_00000000000a', t, t + timedelta(hours=1), 5, title_zh='标题甲'),
            _story('st_00000000000b', t, t + timedelta(hours=1), 3),               # untitled
            _story('st_00000000000c', t, t, 1),                                    # one author
            _story('st_00000000000d', t - timedelta(days=2), t - timedelta(days=2), 9),   # old
            _story('st_00000000000e', t, t, 0, 0, merged_into='st_00000000000a'),  # merged
            _story('st_00000000000f', t, t, 4, breaking=True, breaking_confirmed_at=t, title_zh='突发甲'),
            _story('st_000000000010', t, t, 2, title_zh='突发乙'),                  # breaking by alert
        ])
        insert_new(self.db, [Alert(alert_id=alert_id(AlertKind.BREAKING, 'st_000000000010'),
                                   kind=AlertKind.BREAKING, ref_id='st_000000000010', created_at=t,
                                   status='sent', sent_at=t)])
        save_items(self.db, [
            _item('x:1', t, 'st_00000000000a', 'alice', summary='甲摘要', url='https://x.com/alice/status/1'),
            _item('x:2', t + timedelta(minutes=1), 'st_00000000000a', 'alice', summary='同作者'),
            _item('x:3', t + timedelta(minutes=2), 'st_00000000000a', 'bob', retweet='x:1'),
            _item('x:4', t + timedelta(minutes=3), 'st_00000000000a', 'carol', url='javascript:alert(1)',
                  text='carol text'),
            _item('x:5', t, 'st_00000000000b', 'dan', summary='乙的摘要'),
            _item('yt:vid1', t, None, '频道', kind='video', title='视频甲', url='https://www.youtube.com/watch?v=vid1'),
            _item('yt:vid2', t, None, '频道', kind='video', title='视频乙', summary='注释摘要'),
            _item('yt:vid3', t, None, '频道', kind='video', title='无摘要'),
        ])
        insert_new(self.db, [YoutubeVideo(video_id='vid1', channel_id='UCx', title='视频甲',
                                          url='https://www.youtube.com/watch?v=vid1', published_at=t,
                                          summary_zh='长摘要', summary_points=['要点一'], summarized_at=t,
                                          summary_views=[{'name': '英伟达', 'symbol': 'NVDA', 'stance': 'bullish',
                                                          'reason_zh': '订单强'}])])

    def test_close_sections(self):
        brief = em.collect_close(self.db, S, CLOSE_NOW)
        self.assertEqual((brief.kind, brief.day), ('close', date(2026, 12, 9)))
        self.assertEqual([s.title for s in brief.breaking], ['突发甲', '突发乙'])
        self.assertEqual([s.story_id for s in brief.top_stories], ['st_00000000000a', 'st_00000000000b'])
        top = brief.top_stories[0]
        self.assertEqual([(i.author, i.text, i.url) for i in top.items],
                         [('alice', '甲摘要', 'https://x.com/alice/status/1'), ('carol', 'carol text', '')])
        self.assertEqual(brief.top_stories[1].title, '乙的摘要')            # untitled: member summary
        self.assertEqual([(v.title, v.summary) for v in brief.videos], [('视频甲', '长摘要'), ('视频乙', '注释摘要')])
        self.assertIsNone(brief.themes)
        self.assertIsNone(brief.rising)
        self.assertIsNone(brief.fading)
        self.assertIsNone(brief.calls)

    def test_a_video_shows_its_points_and_the_views_on_tickers(self):
        out = em.render_brief(em.collect_close(self.db, S, CLOSE_NOW), S)
        for part in ('长摘要', '要点一', '看多 英伟达 NVDA：订单强'):
            self.assertIn(part, out.text)
            self.assertIn(part, out.html)
        self.assertIn('  · 要点一\n  · 看多 英伟达 NVDA：订单强\n', out.text)

    def test_video_list_capped(self):
        settings = IntelSettings.model_validate({'email': {'max_videos': 1}})
        self.assertEqual([v.title for v in em.collect_close(self.db, settings, CLOSE_NOW).videos], ['视频甲'])

    def test_a_capped_video_list_keeps_the_newest(self):
        t = _at('2026-12-09T15:00:00')
        settings = IntelSettings.model_validate({'email': {'max_videos': 1}})
        for hours, title in ((1, '较新的长摘要'), (2, '较新的注释')):
            at = t + timedelta(hours=hours)
            if hours == 1:
                insert_new(self.db, [YoutubeVideo(video_id='new1', channel_id='UCx', title=title, published_at=at,
                                                  url='https://www.youtube.com/watch?v=new1', summary_zh='长',
                                                  summarized_at=at)])
            else:
                item = _item('yt:new2', at, None, '频道', kind='video', title=title)
                save_items(self.db, [item.model_copy(update={'ann': _ann_of('短').model_copy(
                    update={'annotated_at': at + timedelta(hours=1)})})])
            with self.subTest(title):
                self.assertEqual([v.title for v in em.collect_close(self.db, settings, CLOSE_NOW).videos], [title])

    def test_late_summarized_video_appears_in_next_brief(self):
        published = _at('2026-12-09T21:00:00')                     # 16:00 ET, before the 17:30 cut
        item = _item('yt:late1', published, None, '频道', kind='video', title='晚到的视频')
        item = item.model_copy(update={'ann': _ann_of('晚到摘要').model_copy(
            update={'annotated_at': _at('2026-12-10T00:00:00')})})  # summarized 19:00 ET
        save_items(self.db, [item])
        close = em.collect_close(self.db, S, CLOSE_NOW)              # Dec 9 report: not yet summarized
        self.assertNotIn('晚到的视频', [v.title for v in close.videos])
        brief = em.collect_premarket(self.db, S, _at('2026-12-10T13:30:00'))
        self.assertIn(('晚到的视频', '晚到摘要'), [(v.title, v.summary) for v in brief.videos])

    def test_a_full_summary_is_listed_once_in_the_brief_after_it_was_written(self):
        published = _at('2026-12-09T20:00:00')
        insert_new(self.db, [YoutubeVideo(video_id='late2', channel_id='UCx', title='迟到的完整摘要',
                                          url='https://www.youtube.com/watch?v=late2', published_at=published,
                                          summary_zh='全文', summarized_at=_at('2026-12-10T02:00:00'))])
        item = _item('yt:late2', published, None, '频道', kind='video', title='迟到的完整摘要')
        save_items(self.db, [item.model_copy(update={'ann': _ann_of('一句话').model_copy(
            update={'annotated_at': _at('2026-12-10T15:00:00')})})])
        listed = [[v.summary for v in brief.videos if v.title == '迟到的完整摘要'] for brief in (
            em.collect_close(self.db, S, CLOSE_NOW),
            em.collect_premarket(self.db, S, _at('2026-12-10T13:30:00')),
            em.collect_close(self.db, S, CLOSE_NOW + timedelta(days=1)))]
        self.assertEqual(listed, [[], ['全文'], []])

    def test_breaking_keeps_newest_and_reads_are_bounded(self):
        stories = []
        for n, hour in enumerate((16, 17, 18)):
            t = _at(f'2026-12-09T{hour}:00:00')
            stories.append(_story(f'st_0000000001{n}0', t - timedelta(minutes=5), t - timedelta(minutes=5),
                                  3, breaking=True, breaking_confirmed_at=t, title_zh=f'突发{hour}'))
        insert_new(self.db, stories)
        settings = IntelSettings.model_validate({'email': {'max_breaking': 2}})
        calls, omitted = [], {}
        real_find = em.find

        def spy(db, model, filter, sort=None, limit=0, omit=()):
            calls.append((model.__name__, filter, limit))
            omitted[model.__name__] = list(omit)
            return real_find(db, model, filter, sort=sort, limit=limit, omit=omit)

        with patch.object(em, 'find', spy):
            brief = em.collect_close(self.db, settings, CLOSE_NOW)
        self.assertEqual([s.title for s in brief.breaking], ['突发17', '突发18'])   # newest, in time order
        reads = [(m, f, lim) for m, f, lim in calls if m in ('Story', 'Alert') and
                 ('breaking' in f or 'alert_id' in f)]
        self.assertEqual(len(reads), 2)
        for model, filter_, limit in reads:
            self.assertGreater(limit, 0, model)
        story_filter = next(f for m, f, _ in reads if m == 'Story')
        self.assertIn('last_seen', story_filter)                    # indexed bound
        alert_filter = next(f for m, f, _ in reads if m == 'Alert')
        self.assertEqual(alert_filter['alert_id'], {'$regex': '^breaking:'})   # unique-index prefix
        self.assertEqual(omitted['YoutubeVideo'], ['transcript'])

    def test_window_excludes_other_times(self):
        brief = em.collect_premarket(self.db, S, PRE_NOW)                  # window ends 13:30 UTC
        self.assertEqual((brief.breaking, brief.top_stories, brief.videos), ((), (), ()))

    def test_breaking_alert_of_merged_story_follows_survivor(self):
        t = _at('2026-12-09T16:00:00')
        insert_new(self.db, [Alert(alert_id=alert_id(AlertKind.BREAKING, 'st_00000000000e'),
                                   kind=AlertKind.BREAKING, ref_id='st_00000000000e', created_at=t)])
        brief = em.collect_close(self.db, S, CLOSE_NOW)
        self.assertIn('st_00000000000a', [s.story_id for s in brief.breaking])
        self.assertNotIn('st_00000000000a', [s.story_id for s in brief.top_stories])

    def test_a_breaking_story_folded_into_an_older_one_keeps_its_own_first_time(self):
        t = _at('2026-12-09T16:00:00')
        days_before = t - timedelta(days=2)
        insert_new(self.db, [
            _story('st_0000000000d1', days_before, t, 9, title_zh='老事件', breaking=True, breaking_confirmed_at=t),
            _story('st_0000000000d2', t - timedelta(minutes=9), t, 0, merged_into='st_0000000000d1'),
            _story('st_0000000000d3', t - timedelta(minutes=5), t, 0, merged_into='st_0000000000d1'),
            *(Alert(alert_id=alert_id(AlertKind.BREAKING, f'st_0000000000d{n}'), kind=AlertKind.BREAKING,
                    ref_id=f'st_0000000000d{n}', created_at=t + timedelta(minutes=n)) for n in (2, 3))])
        story = next(s for s in em.collect_close(self.db, S, CLOSE_NOW).breaking if s.title == '老事件')
        self.assertEqual(story.first_seen, t - timedelta(minutes=9))

    def test_top_stories_are_the_widest_then_the_longest_then_the_newest(self):
        t = _at('2026-12-09T15:00:00')
        insert_new(self.db, [_story('st_0000000000b1', t, t, 7, 7), _story('st_0000000000b2', t, t, 7, 9),
                             _story('st_0000000000b3', t, t + timedelta(hours=1), 7, 7),
                             _story('st_0000000000b4', t, t, 6, 30)])
        settings = IntelSettings.model_validate({'email': {'max_top_stories': 4}})
        self.assertEqual([s.story_id[-2:] for s in em.collect_close(self.db, settings, CLOSE_NOW).top_stories],
                         ['b2', 'b3', 'b1', 'b4'])

    def test_breaking_stories_do_not_use_up_the_places_of_the_top_stories(self):
        t = _at('2026-12-09T15:00:00')
        insert_new(self.db, [_story(f'st_0000000000c{n}', t, t, 20 + n, breaking=True, breaking_confirmed_at=t)
                             for n in range(3)])
        settings = IntelSettings.model_validate({'email': {'max_top_stories': 2}})
        self.assertEqual([s.story_id for s in em.collect_close(self.db, settings, CLOSE_NOW).top_stories],
                         ['st_00000000000a', 'st_00000000000b'])

    def test_story_evidence_starts_with_the_posts_of_the_brief_window(self):
        before, inside = _at('2026-12-08T15:00:00'), _at('2026-12-09T15:30:00')
        insert_new(self.db, [_story('st_0000000000aa', before, inside, 9, title_zh='长事件')])
        save_items(self.db, [
            _item(f'x:9{n}', at + timedelta(minutes=n), 'st_0000000000aa', who, text=who)
            for n, (at, who) in enumerate([(before, 'old1'), (before, 'old2'), (before, 'old3'),
                                           (inside, 'new1'), (inside, 'new2')])])
        story = next(s for s in em.collect_close(self.db, S, CLOSE_NOW).top_stories if s.title == '长事件')
        self.assertEqual([i.author for i in story.items], ['new1', 'new2', 'old1'])

    def test_breaking_evidence_starts_with_the_burst_not_the_chatter_before_it(self):
        burst = _at('2026-12-09T18:00:00')
        insert_new(self.db, [_story('st_0000000000ab', burst - timedelta(hours=3), burst, 4, breaking=True,
                                    breaking_confirmed_at=burst + timedelta(minutes=24), title_zh='降息')])
        save_items(self.db, [
            _item(f'x:8{n}', at, 'st_0000000000ab', who, text=who)
            for n, (at, who) in enumerate([(burst - timedelta(hours=3), 'chat1'), (burst - timedelta(hours=2), 'chat2'),
                                           (burst, 'flash'), (burst + timedelta(minutes=1), 'wire')])])
        story = next(s for s in em.collect_close(self.db, S, CLOSE_NOW).breaking if s.title == '降息')
        self.assertEqual([i.author for i in story.items], ['flash', 'wire', 'chat1'])

    def test_a_theme_called_on_its_stage_change_is_listed_below_the_list_score(self):
        day = _at('2026-12-09T00:00:00')
        low = S.scores.list_min_score - 0.05
        called, quiet = 'th_0000000000c1', 'th_0000000000c2'
        insert_new(self.db, [Theme(theme_id=t, name_zh=t, name_en=t, status='active', first_seen=day, last_active=day)
                             for t in (called, quiet)])
        insert_new(self.db, [ThemeMetric(theme_id=t, period='day', ts=day, stage='fading', fade_score=low)
                             for t in (called, quiet)])
        insert_new(self.db, [Call(theme_id=called, trade_date='20261209', as_of=CLOSE_NOW, created_at=CLOSE_NOW,
                                  direction='fade', score=low, stage='fading', reasons=['阶段变为降温'], contributions={},
                                  basket=[{'symbol': 'LLY', 'weight': 0.25}])])
        mark_scored(self.db, '20261209')
        brief = em.collect_close(self.db, S, CLOSE_NOW)
        self.assertEqual([t.theme_id for t in brief.fading], [called])
        self.assertEqual(brief.rising, ())


# ---------------------------------------------------------------- narrative

def _brief(kind: str = 'close', **fields) -> BriefInput:
    return BriefInput(kind=kind, day=date(2026, 12, 9), start=_at('2026-12-09T13:30:00'),
                      end=CLOSE_NOW, **fields)


class NarrativeTest(unittest.TestCase):
    def test_llm_texts_from_corpus_slots(self):
        story = (_story_line('rs1_oklo_ppa'),)
        self.assertEqual(em.narrative(_brief('close', top_stories=story), S, brief_llm()),
                         ('收盘要点：美联储紧急降息50基点；核电篮子相对强弱转正；GLP-1 篮子走弱。', Outcome.OK))
        self.assertEqual(em.narrative(_brief('premarket', top_stories=story), S, brief_llm())[0],
                         '盘前要点：AI 数据中心核电主题升温；GLP-1 减肥药主题出现降温迹象。')

    def test_prompt_carries_the_facts(self):
        llm = brief_llm()
        em.narrative(close_report_input(), S, llm)
        (purpose, prompt), = llm.requests
        self.assertEqual(purpose, 'brief')
        self.assertIn('收盘日报', prompt)
        self.assertNotIn('盘前', prompt)
        self.assertIn('一家超大规模云厂商与Oklo签署20年购电协议', prompt)
        self.assertIn('AI 数据中心核电', prompt)
        self.assertLessEqual(len(prompt), S.email.prompt_chars)

    def test_llm_down_gives_fallback(self):
        brief = _brief(top_stories=(_story_line('rs1_oklo_ppa'),))
        for llm, outcome in ((brief_llm(available=False), Outcome.UNAVAILABLE),
                             (brief_llm(over_budget=['brief']), Outcome.OVER_BUDGET),
                             (brief_llm(rate_limit_after=0), Outcome.RATE_LIMITED),
                             (brief_llm(refuse=['brief']), Outcome.REFUSED),
                             (FakeLLM(), Outcome.FAILED),
                             (FakeLLM({'generate': {'brief': [{'match': '', 'output': {'summary_zh': ' '}}]}}),
                              Outcome.FAILED)):
            text, got = em.narrative(brief, S, llm)
            self.assertEqual(got, outcome)
            self.assertEqual(text, '收盘日报：突发 0 条，热门事件 1 个。重点：一家超大规模云厂商与Oklo签署20年购电协议，为数据中心供电。')

    def test_client_exception_gives_fallback(self):
        class Broken:
            available = True

            def generate(self, *args, **kwargs):
                raise RuntimeError('sdk bug')

        brief = _brief(top_stories=(_story_line('rs1_oklo_ppa'),))
        text, outcome = em.narrative(brief, S, Broken())
        self.assertEqual((text, outcome), (em.fallback_narrative(brief), Outcome.FAILED))

    def test_long_answer_cut(self):
        llm = FakeLLM({'generate': {'brief': [{'match': '', 'output': {'summary_zh': '长' * 5000}}]}})
        text, _ = em.narrative(_brief(top_stories=(_story_line('rs1_oklo_ppa'),)), S, llm)
        self.assertEqual(len(text), S.email.narrative_chars)

    def test_empty_brief_makes_no_call(self):
        llm = brief_llm()
        self.assertEqual(em.narrative(_brief('premarket'), S, llm), ('盘前简报：窗口内没有重要事件。', None))
        self.assertEqual(llm.requests, [])

    def test_fallback_mentions_theme_lists_when_available(self):
        text = em.fallback_narrative(close_report_input())
        self.assertIn('即将上涨主题 1 个', text)
        self.assertIn('AI 数据中心核电', text)


# ---------------------------------------------------------------- sending (test Mongo, fake sender)

class SendBriefTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        t = _at('2026-12-09T15:00:00')
        insert_new(self.db, [_story('st_00000000000a', t, t, 3, title_zh='核电<b>升温</b>')])
        for day in ('20261209', '20261215'):
            mark_scored(self.db, day)

    def test_the_close_report_waits_until_the_day_is_scored(self):
        self.db.intel_state.delete_many({})
        mark_scored(self.db, '20261208')
        sender, llm = Recorder(), brief_llm()
        for now in (CLOSE_NOW, _at('2026-12-10T03:14:59')):                # 17:30 and 22:14:59 ET
            waiting = em.run_close_report(self.db, S, llm, sender, now=now, receivers=RECEIVERS)
            self.assertEqual((waiting.ok, waiting.saved, waiting.skipped), (True, 0, []))
        self.assertEqual((sender.calls, llm.requests, self._alert(), find(self.db, Brief, {})), ([], [], None, []))
        mark_scored(self.db, '20261209')
        self.assertEqual(em.run_close_report(self.db, S, llm, sender, now=_at('2026-12-10T01:46:00'),
                                             receivers=RECEIVERS).saved, 1)

    def test_an_unscored_day_is_reported_from_the_last_evening_run_on(self):
        self.db.intel_state.delete_many({})
        sender = Recorder()
        result = em.run_close_report(self.db, S, brief_llm(), sender, now=_at('2026-12-10T03:15:00'),
                                     receivers=RECEIVERS)
        self.assertEqual((result.saved, [c[0] for c in sender.calls]), (1, ['收盘日报 2026-12-09']))

    def test_the_premarket_brief_starts_where_the_close_mail_ended(self):
        sent, morning = _at('2026-12-10T01:46:00'), _at('2026-12-10T13:30:00')
        em.run_close_report(self.db, S, brief_llm(), Recorder(ok=False), now=sent, receivers=RECEIVERS)
        self.assertEqual(em.collect_premarket(self.db, S, morning).start, _at('2026-12-09T22:15:00'))
        em.run_close_report(self.db, S, brief_llm(), Recorder(), now=sent, receivers=RECEIVERS)
        self.assertEqual(em.collect_premarket(self.db, S, morning).start, sent)

    def test_the_premarket_brief_starts_at_the_first_close_mail_that_only_some_receivers_got(self):
        first, second, third = (_at(f'2026-12-10T01:{m}:00') for m in ('16', '46', '56'))
        morning = _at('2026-12-10T13:30:00')

        def only_the_first_receiver(subject, text, html, receivers):
            return receivers == RECEIVERS[:1]

        two = [*RECEIVERS, 'second@example.com']
        em.run_close_report(self.db, S, brief_llm(), Recorder(ok=False), now=first, receivers=two)
        em.run_close_report(self.db, S, brief_llm(), only_the_first_receiver, now=second, receivers=two)
        em.run_close_report(self.db, S, brief_llm(), Recorder(), now=third, receivers=two)
        self.assertEqual(self._alert().sent_at, third)
        self.assertEqual(em.collect_premarket(self.db, S, morning).start, second)

    def _alert(self, kind='close', day='2026-12-09') -> Alert | None:
        return get(self.db, Alert, alert_id=f'brief:{kind}:{day}')

    def test_close_report_sent_once_to_receivers_only(self):
        sender, llm = Recorder(), brief_llm()
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': 'me@example.com, second@example.com',
                                     'MAIL_SENDER': 'bot@example.com'}):
            result = em.run_close_report(self.db, S, llm, sender, now=CLOSE_NOW)
        self.assertTrue(result.ok)
        self.assertEqual((result.saved, result.skipped), (1, []))
        self.assertEqual([c[3] for c in sender.calls], [['me@example.com'], ['second@example.com']])
        subject, text, html, _ = sender.calls[0]
        self.assertEqual(subject, '收盘日报 2026-12-09')
        self.assertIn('收盘要点：', text)
        self.assertIn('核电&lt;b&gt;升温&lt;/b&gt;', html)
        alert = self._alert()
        self.assertEqual((alert.status, alert.sent_at, alert.channels, alert.ref_id),
                         ('sent', CLOSE_NOW, ['email'], 'close_report:2026-12-09'))
        self.assertEqual(alert.alert_id, 'brief:close:2026-12-09')
        self.assertEqual(alert.kind, AlertKind.BRIEF.value)
        self.assertEqual(alert.alert_id, alert_id(AlertKind.BRIEF, 'close:2026-12-09'))

        again = em.run_close_report(self.db, S, llm, sender, now=CLOSE_NOW + timedelta(minutes=5),
                                    receivers=RECEIVERS)
        self.assertEqual((again.ok, again.saved), (True, 0))
        self.assertEqual(len(sender.calls), 2)
        self.assertEqual(len(llm.requests), 1)                   # no LLM call once sent

    def test_catch_up_run_outside_the_slot_neither_sends_nor_claims(self):
        """Review A I1 (probe A/probe_brief.py): beat replays Monday's missed evening slot on Tuesday 08:00."""
        sender = Recorder()
        early = em.run_close_report(self.db, S, brief_llm(), sender, now=_at('2026-12-15T13:00:00'),
                                    receivers=RECEIVERS)
        self.assertEqual((early.ok, early.saved, early.skipped), (True, 0, [em.OUTSIDE_WINDOW_NOTE]))
        self.assertEqual((sender.calls, self._alert(day='2026-12-15')), ([], None))
        real = em.run_close_report(self.db, S, brief_llm(), sender, now=_at('2026-12-15T22:30:00'),
                                   receivers=RECEIVERS)
        self.assertEqual((real.saved, [c[0] for c in sender.calls]), (1, ['收盘日报 2026-12-15']))

    def test_send_window_is_the_slot_to_the_last_retry_plus_margin_on_weekdays(self):
        last = max(S.runtime.brief_retry_minutes) + S.email.send_window_margin_minutes
        cases = [('premarket', '2026-12-09T13:29:00', False), ('premarket', '2026-12-09T13:30:00', True),
                 ('premarket', (PRE_NOW + timedelta(minutes=last)).isoformat(), True),
                 ('premarket', (PRE_NOW + timedelta(minutes=last + 1)).isoformat(), False),
                 ('premarket', '2026-12-09T23:00:00', False),
                 ('premarket', '2026-12-12T13:30:00', False), ('close', '2026-12-13T22:30:00', False),
                 ('close', '2026-12-09T22:14:00', False), ('close', '2026-12-09T22:15:00', True),
                 ('close', '2026-12-10T04:59:00', True), ('close', '2026-12-10T05:00:00', False),
                 ('premarket', '2026-07-06T12:30:00', True), ('premarket', '2026-07-06T13:30:00', True)]
        for kind, now, inside in cases:
            with self.subTest(kind=kind, now=now):
                self.assertEqual(em.in_send_window(kind, S, _at(now)), inside)

    def test_manual_run_outside_the_window_does_not_claim(self):
        sender = Recorder()
        saturday = em.run_premarket_brief(self.db, S, brief_llm(), sender, now=_at('2026-12-12T13:30:00'),
                                          receivers=RECEIVERS)
        evening = em.run_premarket_brief(self.db, S, brief_llm(), sender, now=_at('2026-12-09T23:00:00'),
                                         receivers=RECEIVERS)
        self.assertEqual([(r.saved, r.skipped) for r in (saturday, evening)],
                         [(0, [em.OUTSIDE_WINDOW_NOTE])] * 2)
        self.assertEqual((sender.calls, find(self.db, Alert, {'alert_id': {'$regex': '^brief:'}})), ([], []))

    def test_premarket_and_close_are_independent(self):
        sender = Recorder()
        em.run_premarket_brief(self.db, S, brief_llm(), sender, now=PRE_NOW, receivers=RECEIVERS)
        em.run_close_report(self.db, S, brief_llm(), sender, now=CLOSE_NOW, receivers=RECEIVERS)
        em.run_premarket_brief(self.db, S, brief_llm(), sender, now=_at('2026-12-10T13:30:00'),
                               receivers=RECEIVERS)
        self.assertEqual([c[0] for c in sender.calls],
                         ['盘前简报 2026-12-09', '收盘日报 2026-12-09', '盘前简报 2026-12-10'])
        self.assertEqual(len(find(self.db, Alert, {'alert_id': {'$regex': '^brief:'}})), 3)

    def test_failed_send_is_retried_by_next_run(self):
        for failing in (Recorder(ok=False), Recorder(raises=True)):
            with self.subTest(raises=failing.raises):
                self.db.intel_alert.delete_many({})
                result = em.run_close_report(self.db, S, brief_llm(), failing, now=CLOSE_NOW,
                                             receivers=RECEIVERS)
                self.assertFalse(result.ok)
                self.assertEqual(result.errors, [em.SEND_FAILED])
                self.assertEqual(self._alert().status, 'failed')
                ok = Recorder()
                retry = em.run_close_report(self.db, S, brief_llm(), ok,
                                            now=CLOSE_NOW + timedelta(minutes=1), receivers=RECEIVERS)
                self.assertEqual((retry.ok, retry.saved, len(ok.calls)), (True, 1, 1))
                alert = self._alert()
                self.assertEqual(alert.status, 'sent')
                self.assertEqual(len(alert.updates), 2)

    def test_crash_between_claim_and_send(self):
        claimed = CLOSE_NOW - timedelta(minutes=5)
        insert_new(self.db, [Alert(alert_id='brief:close:2026-12-09', kind=em.BRIEF_ALERT_KIND,
                                   ref_id='close_report:2026-12-09', created_at=claimed,
                                   updates=[AlertUpdate(at=claimed, text='attempt via email')])])
        sender = Recorder()
        fresh = em.run_close_report(self.db, S, brief_llm(), sender, now=CLOSE_NOW, receivers=RECEIVERS)
        self.assertEqual((fresh.ok, fresh.saved, sender.calls), (True, 0, []))   # maybe still sending

        later = claimed + timedelta(minutes=S.email.pending_resend_minutes + 1)
        stale = em.run_close_report(self.db, S, brief_llm(), sender, now=later, receivers=RECEIVERS)
        self.assertEqual((stale.ok, stale.saved, len(sender.calls)), (True, 1, 1))
        self.assertEqual(self._alert().status, 'sent')

    def test_no_receivers_logs_only(self):
        sender = Recorder()
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ' , '}):
            result = em.run_premarket_brief(self.db, S, brief_llm(), sender, now=PRE_NOW)
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 1, [em.NO_RECEIVERS_NOTE]))
        self.assertEqual(sender.calls, [])
        alert = self._alert('premarket')
        self.assertEqual((alert.status, alert.channels), ('sent', ['log']))

    def test_llm_down_still_sends_fallback(self):
        sender = Recorder()
        result = em.run_close_report(self.db, S, brief_llm(rate_limit_after=0), sender, now=CLOSE_NOW,
                                     receivers=RECEIVERS)
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 1, [em.NARRATIVE_NOTE]))
        self.assertIn('收盘日报：突发 0 条，热门事件 1 个。', sender.calls[0][1])

    def test_client_exception_still_sends(self):
        class Broken:
            available = True

            def generate(self, *args, **kwargs):
                raise RuntimeError('sdk bug')

        sender = Recorder()
        result = em.run_close_report(self.db, S, Broken(), sender, now=CLOSE_NOW, receivers=RECEIVERS)
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 1, [em.NARRATIVE_NOTE]))
        self.assertEqual(len(sender.calls), 1)

    def test_without_client_uses_fallback_without_note(self):
        sender = Recorder()
        result = em.run_close_report(self.db, S, None, sender, now=CLOSE_NOW, receivers=RECEIVERS)
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 1, []))
        self.assertIn('收盘日报：', sender.calls[0][1])


class SendBreakingTest(IntelDbTestCase):
    def test_sends_to_receivers(self):
        sender = Recorder()
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': 'me@example.com'}):
            got = em.send_breaking(self.db, S, fed_cut_payload(), sender)
        self.assertEqual((got.ok, got.sent), (True, True))
        (subject, text, html, receivers), = sender.calls
        self.assertEqual(receivers, ['me@example.com'])
        self.assertEqual(subject, got.subject)
        self.assertTrue(subject.startswith('【突发】'))
        self.assertEqual(find(self.db, Alert, {}), [])          # the breaking emitter owns the claim

    def test_failure_is_reported(self):
        for sender in (Recorder(ok=False), Recorder(raises=True)):
            got = em.send_breaking(self.db, S, fed_cut_payload(), sender, receivers=RECEIVERS)
            self.assertEqual((got.ok, got.sent, got.note), (False, False, 'send failed'))

    def test_no_receivers(self):
        sender = Recorder()
        got = em.send_breaking(self.db, S, fed_cut_payload(), sender, receivers=[])
        self.assertEqual((got.ok, got.sent, got.note, sender.calls), (True, False, 'no receivers', []))

    def test_new_alert_already_emailed_is_not_resent(self):
        # keyed on payload.alert_id: after a merge the payload's story_id is the survivor's
        payload = fed_cut_payload(alert_id='breaking:st_00000000cafe', story_id='st_0123456789ab')
        t = _at('2026-12-09T13:36:00')
        insert_new(self.db, [Alert(alert_id=payload.alert_id, kind=AlertKind.BREAKING,
                                   ref_id='st_00000000cafe', created_at=t, status='failed',
                                   channels=['email'], last_error='discord: down')])
        sender = Recorder()
        got = em.send_breaking(self.db, S, payload, sender, receivers=RECEIVERS)
        self.assertEqual((got.ok, got.sent, got.note, sender.calls), (True, False, 'already sent', []))
        update = em.send_breaking(self.db, S, fed_cut_payload(kind='update', update_text='进展'),
                                  sender, receivers=RECEIVERS)
        self.assertTrue(update.sent)                             # updates: the caller deduplicates
        self.assertTrue(sender.calls[0][0].startswith('【突发·更新】'))

    def test_a_refused_receiver_is_retried_alone_and_the_first_one_still_gets_updates(self):
        payload = fed_cut_payload(alert_id='breaking:st_00000000cafe')
        insert_new(self.db, [Alert(alert_id=payload.alert_id, kind=AlertKind.BREAKING, ref_id='st_00000000cafe',
                                   created_at=_at('2026-12-09T13:36:00'))])
        both, mailed = ['a@x.com', 'b@x.com'], []

        def sender(_subject, _text, _html, receivers):
            mailed.extend(receivers)
            return receivers != ['b@x.com'] or mailed.count('b@x.com') > 1
        self.assertFalse(em.send_breaking(self.db, S, payload, sender, receivers=both).ok)
        self.assertEqual(get(self.db, Alert, alert_id=payload.alert_id).reached(), ['email'])
        early = fed_cut_payload(alert_id=payload.alert_id, kind='update', update_text='进展')
        self.assertTrue(em.send_breaking(self.db, S, early, sender, receivers=both).ok)
        self.assertEqual(mailed, ['a@x.com', 'b@x.com', 'a@x.com'])           # b has no alert to update yet
        del mailed[2:]
        self.assertTrue(em.send_breaking(self.db, S, payload, sender, receivers=both).ok)
        self.assertEqual(mailed, ['a@x.com', 'b@x.com', 'b@x.com'])
        self.assertTrue(em.send_breaking(self.db, S, early, sender, receivers=both).sent)
        self.assertEqual(mailed[3:], both)
        set_fields(self.db, Alert, {'alert_id': payload.alert_id}, channels=['email'])
        em.send_breaking(self.db, S, early, sender, receivers=[*both, 'new@x.com'])
        self.assertEqual(mailed[5:], both)                     # added later: has no alert to update

    def test_accepts_any_payload_of_the_agreed_shape(self):
        from types import SimpleNamespace
        base = fed_cut_payload()
        other = SimpleNamespace(**{f: getattr(base, f) for f in base.__dataclass_fields__})
        other.items = [SimpleNamespace(**{f: getattr(i, f) for f in i.__dataclass_fields__})
                       for i in base.items]
        sender = Recorder()
        em.send_breaking(self.db, S, other, sender, receivers=RECEIVERS)
        self.assertEqual(sender.calls[0][2], em.render_breaking(base, S).html)


class MimeTest(unittest.TestCase):
    """The real Detonator sender builds a valid multipart message from a rendered brief (SMTP mocked)."""

    @patch.dict(os.environ, {'MAIL_SENDER': 'bot@example.com', 'MAIL_SENDER_PWD': 'x'}, clear=True)
    @patch('detonator._mail.smtplib.SMTP_SSL')
    def test_rendered_brief_through_send_html_email(self, ssl_cls):
        from detonator import send_html_email
        ssl_cls.return_value.__enter__.return_value.sendmail.return_value = {}
        out = em.render_brief(close_report_input(), S)
        self.assertTrue(send_html_email(out.subject, out.text, out.html, RECEIVERS))
        _, receivers, raw = ssl_cls.return_value.__enter__.return_value.sendmail.call_args.args
        self.assertEqual(receivers, RECEIVERS)
        msg = email.message_from_string(raw, policy=email.policy.default)
        self.assertEqual(msg['Subject'], '收盘日报 2026-12-09')
        parts = {p.get_content_type(): p.get_content() for p in msg.iter_parts()}
        self.assertEqual(parts['text/html'], out.html)
        self.assertEqual(parts['text/plain'], out.text)


if __name__ == '__main__':
    unittest.main()


class EmailSenderTest(IntelDbTestCase):
    """The WP3.2 ``Sender`` adapter (``channel`` + ``send(payload) -> bool``)."""

    def test_sends_with_receivers(self):
        sender = Recorder()
        channel = em.EmailSender(self.db, S, sender, receivers=RECEIVERS)
        self.assertEqual(channel.channel, 'email')
        self.assertTrue(channel.send(fed_cut_payload()))
        self.assertEqual(sender.calls[0][3], RECEIVERS)
        self.assertFalse(em.EmailSender(self.db, S, Recorder(ok=False), receivers=RECEIVERS)
                         .send(fed_cut_payload()))

    def test_receivers_from_env(self):
        sender = Recorder()
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': 'me@example.com'}):
            channel = em.EmailSender(self.db, S, sender)
        self.assertTrue(channel.send(fed_cut_payload()))
        self.assertEqual(sender.calls[0][3], ['me@example.com'])

    def test_no_receivers_is_the_log_channel(self):
        sender = Recorder()
        with patch.dict(os.environ, {'INTEL_MAIL_RECEIVERS': ''}):
            channel = em.EmailSender(self.db, S, sender)
        self.assertEqual(channel.channel, 'log')          # never recorded as an email delivery
        self.assertTrue(channel.send(fed_cut_payload()))  # settled: no 30-minute retry loop
        self.assertEqual(sender.calls, [])
