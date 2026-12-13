#!/usr/bin/env python
"""Generate the WP8.1 offline end-to-end corpus (deterministic; no clock, no network).

    python Intel/test/fixtures/wp8.1/generate.py [OUT_DIR]      # default: this directory

Everything is synthetic: invented X handles (``syn_`` prefix), list ids, YouTube channel ids and
``*.example.com`` feeds. Only public US symbols and company names are real; every price, event and
quote is fictional. Layout: ``manifest.json`` (ingest replay plan) and ``key.json`` (answer key).
Run it once per process (it appends to module-level lists).

Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
SEED = 20261208

DAY0 = datetime(2026, 12, 7)
DAY1 = datetime(2026, 12, 8)          # Tuesday
DAY2 = datetime(2026, 12, 9)          # Wednesday
DAY3 = datetime(2026, 12, 10)
SOURCES_ADDED = datetime(2026, 12, 1)

MAIN = '7000000000000000001'          # invented list ids
NICHE = '7000000000000000002'
LIST_NAMES = {MAIN: 'synthetic mainstream list', NICHE: 'synthetic niche list'}

BREAKING_WINDOW_MIN = 15             # StoryCfg.breaking_window_minutes
BREAKING_MIN_AUTHORS = 3             # StoryCfg.breaking_min_authors
PAGE_SIZE = 20
OVERLAP = 2                          # already-seen tweets on the last page of a round


def at(day: datetime, hhmm: str) -> datetime:
    h, m = hhmm.split(':')
    return day + timedelta(hours=int(h), minutes=int(m))


# ---------------------------------------------------------------- authors

# handle, display name, followers, verified, list (None: outside any list, seen only as an original)
AUTHORS: list[tuple[str, str, int, bool, str | None]] = [
    # mainstream list: large accounts, en and zh
    ('syn_macrodesk', 'Macro Desk (synthetic)', 1_850_000, True, MAIN),
    ('syn_fedwatcher', 'Fed Watcher (synthetic)', 920_000, True, MAIN),
    ('syn_bondvigil', 'Bond Vigilante (synthetic)', 410_000, True, MAIN),
    ('syn_tapereader', 'Tape Reader (synthetic)', 640_000, True, MAIN),
    ('syn_marketnora', 'Nora on Markets (synthetic)', 380_000, True, MAIN),
    ('syn_megacapjoe', 'Megacap Joe (synthetic)', 270_000, True, MAIN),
    ('syn_chartking', 'Chart King (synthetic)', 530_000, True, MAIN),
    ('syn_flowtrader', 'Flow Trader (synthetic)', 220_000, True, MAIN),
    ('syn_optionsguy', 'Options Guy (synthetic)', 310_000, True, MAIN),
    ('syn_valuehound', 'Value Hound (synthetic)', 180_000, True, MAIN),
    ('syn_wallst_amy', 'Amy on Wall St (synthetic)', 450_000, True, MAIN),
    ('syn_earningsbot', 'Earnings Feed (synthetic)', 700_000, True, MAIN),
    ('syn_energydesk', 'Energy Desk (synthetic)', 260_000, True, MAIN),
    ('syn_globalmacro', 'Global Macro (synthetic)', 330_000, True, MAIN),
    ('syn_techtrader', 'Tech Trader (synthetic)', 290_000, True, MAIN),
    ('syn_healthdesk', 'Health Desk (synthetic)', 150_000, True, MAIN),
    ('syn_meigu_lao', '美股老司机(合成)', 560_000, True, MAIN),
    ('syn_huaerjie', '华尔街观察(合成)', 830_000, True, MAIN),
    ('syn_caijing_k', '财经K线(合成)', 240_000, True, MAIN),
    ('syn_touzi_xz', '投资小站(合成)', 190_000, True, MAIN),
    ('syn_meigu_dd', '美股点点(合成)', 210_000, True, MAIN),
    ('syn_zhang_ls', '张老师谈美股(合成)', 360_000, True, MAIN),
    ('syn_hongguan', '宏观视角(合成)', 300_000, True, MAIN),
    ('syn_kejigu', '科技股日报(合成)', 170_000, True, MAIN),
    ('syn_closebell', 'Closing Bell Notes (synthetic)', 160_000, True, MAIN),
    ('syn_riskdesk', 'Risk Desk (synthetic)', 140_000, True, MAIN),
    ('syn_quantcap', 'Quant Capital (synthetic)', 125_000, True, MAIN),
    ('syn_daytrader', 'Day Trader Dan (synthetic)', 115_000, True, MAIN),
    # niche list: small accounts, specialists and hobbyists
    ('syn_gridnerd', 'Grid Nerd (synthetic)', 4_200, False, NICHE),
    ('syn_uranium_ua', 'Uranium Ana (synthetic)', 2_900, False, NICHE),
    ('syn_smr_watch', 'SMR Watch (synthetic)', 1_700, False, NICHE),
    ('syn_dc_power', '数据中心电力(合成)', 3_100, False, NICHE),
    ('syn_reactor_rx', 'Reactor Rx (synthetic)', 2_200, False, NICHE),
    ('syn_biotechbro', 'Biotech Bro (synthetic)', 18_000, False, NICHE),
    ('syn_glp1_lab', 'GLP-1 Lab (synthetic)', 9_500, False, NICHE),
    ('syn_pharmapete', 'Pharma Pete (synthetic)', 12_000, False, NICHE),
    ('syn_smallcapsam', 'Small Cap Sam (synthetic)', 7_800, False, NICHE),
    ('syn_cryptodeg', 'Crypto Degen (synthetic)', 15_000, False, NICHE),
    ('syn_devops_dan', 'DevOps Dan (synthetic)', 900, False, NICHE),
    ('syn_hwhacker', 'HW Hacker (synthetic)', 1_300, False, NICHE),
    ('syn_runner_li', '跑步的小李(合成)', 800, False, NICHE),
    ('syn_chef_wang', '王厨师(合成)', 1_100, False, NICHE),
    ('syn_hoopsfan', 'Hoops Fan (synthetic)', 2_400, False, NICHE),
    ('syn_dividendma', 'Dividend Ma (synthetic)', 6_600, False, NICHE),
    ('syn_optionsamy', 'Options Amy (synthetic)', 5_300, False, NICHE),
    ('syn_chartist_k', '图表派K(合成)', 4_700, False, NICHE),
    ('syn_xiaosan', '小散日记(合成)', 3_800, False, NICHE),
    ('syn_laoniu', '老牛看盘(合成)', 5_900, False, NICHE),
    ('syn_oilpatch', 'Oil Patch (synthetic)', 8_100, False, NICHE),
    ('syn_chinaadr', 'China ADR Watch (synthetic)', 7_200, False, NICHE),
    ('syn_bagholder', 'Bag Holder (synthetic)', 3_300, False, NICHE),
    ('syn_swingkid', 'Swing Kid (synthetic)', 2_600, False, NICHE),
    ('syn_macro_tom', 'Macro Tom (synthetic)', 6_900, False, NICHE),
    ('syn_shortseller', 'Short Seller (synthetic)', 11_000, False, NICHE),
    ('syn_gamer_zz', 'Gamer ZZ (synthetic)', 1_000, False, NICHE),
    ('syn_mom_invest', 'Mom Invests (synthetic)', 2_100, False, NICHE),
    # outside both lists: appear only as retweeted / quoted originals
    ('syn_outside_a', 'Outside A (synthetic)', 52_000, False, None),
    ('syn_outside_b', 'Outside B (synthetic)', 8_000, False, None),
    ('syn_outside_c', '圈外C(合成)', 23_000, False, None),
    ('syn_outside_d', 'Outside D (synthetic)', 3_000, False, None),
    ('syn_outside_e', 'Outside E (synthetic)', 77_000, True, None),
    ('syn_outside_f', 'Outside F (synthetic)', 1_500, False, None),
]
AUTHOR = {a[0]: a for a in AUTHORS}
USER_ID = {a[0]: str(1_700_000_000 + i) for i, a in enumerate(AUTHORS)}
LISTED = {MAIN: [a[0] for a in AUTHORS if a[4] == MAIN], NICHE: [a[0] for a in AUTHORS if a[4] == NICHE]}

# ---------------------------------------------------------------- feeds and channels

# slug -> (name, url, link host, language, flash, aggregator)
FEEDS = {
    'syn_flash': ('Synthetic Flash Wire', 'https://flash.example.com/rss.xml', 'flash.example.com',
                  'en-us', True, False),
    'syn_markets': ('Synthetic Markets Daily', 'https://markets.example.com/rss',
                    'markets.example.com', 'en-us', False, False),
    'syn_cn': ('合成财经快报', 'https://cn.example.com/rss.xml', 'cn.example.com', 'zh-cn', False, False),
    'syn_power': ('Synthetic Power Trade Press', 'https://power.example.com/feed',
                  'power.example.com', 'en-us', False, False),
    'syn_aggr': ('"site:wire.example.org" - Synthetic Aggregator', 'https://aggr.example.com/rss/search',
                 'aggr.example.com', 'en-US', False, True),
}
AGGR_PUBLISHER = ('Example Wire', 'https://www.wire.example.org')

# channel id -> (name, languages)
CHANNELS = {
    'UCsynZhMarkets00000000a1': ('合成美股频道', ['zh']),
    'UCsynEnMarkets00000000b2': ('Synthetic Markets TV', ['en']),
}
ZH_CH, EN_CH = list(CHANNELS)

# ---------------------------------------------------------------- planted themes

THEMES = {
    'ai_nuclear': {
        'direction': 'rise',
        'name_zh': 'AI 数据中心核电', 'name_en': 'Nuclear power for AI data centers',
        'keywords': ['nuclear', 'SMR', 'data center power', 'PPA', 'uranium', 'HALEU', '核电'],
        'basket': ['CEG', 'VST', 'OKLO', 'SMR', 'LEU'],
        'expected_stage': {'day1': 'nascent', 'day2': 'emerging'},
        'expected_call': 'rise',
        'story': 'Day 1: four niche X accounts and a niche trade-press feed; Day 2: mainstream X '
                 'accounts (en and zh), two mainstream feeds, the aggregator and a zh video.',
    },
    'glp1': {
        'direction': 'fade',
        'name_zh': 'GLP-1 减肥药', 'name_en': 'GLP-1 weight-loss drugs',
        'keywords': ['GLP-1', 'obesity', 'weight loss', 'orforglipron', 'Wegovy', '减肥药'],
        'basket': ['LLY', 'VKTX', 'HIMS', 'AMGN', 'MDGL'],
        'expected_stage': {'day1': 'crowded', 'day2': 'fading'},
        'expected_call': 'fade',
        'story': 'Day 1: heavy, one-sided bullish coverage on every source kind (incl. an en video '
                 'and a "most crowded trade" survey); Day 2: sparse, doubtful, pricing pressure.',
    },
}

# story ref -> (theme ref or None, event type, zh summary, entities, title)
STORIES: dict[str, dict] = {}


def story(ref, theme, event_type, summary_zh, entities, title, breaking=False):
    STORIES[ref] = dict(theme=theme, event_type=event_type, summary_zh=summary_zh,
                        entities=entities, title=title, breaking=breaking)


story('brk_fed_cut', None, 'central_bank', '美联储在非例行会议上紧急降息50个基点，市场剧烈波动。',
      ['Federal Reserve'], 'Fed emergency 50 bp cut in an unscheduled meeting', breaking=True)
story('rs1_oklo_ppa', 'ai_nuclear', 'product', '一家超大规模云厂商与Oklo签署20年购电协议，为数据中心供电。',
      ['Oklo', 'hyperscaler'], 'Hyperscaler signs 20-year PPA with Oklo')
story('rs2_nuscale_nrc', 'ai_nuclear', 'policy', '核管会提前受理NuScale提升功率的小型堆设计申请。',
      ['NuScale', 'NRC'], 'NRC accepts NuScale uprated SMR design early')
story('rs3_centrus_haleu', 'ai_nuclear', 'product', 'Centrus扩大HALEU浓缩铀合同，供应先进反应堆。',
      ['Centrus Energy', 'DOE'], 'Centrus expands HALEU enrichment contract')
story('rs4_dc_power_demand', 'ai_nuclear', 'analyst', '机构上调数据中心用电需求预测，核电与独立电力商受益。',
      ['Constellation Energy', 'Vistra'], 'Data-center power demand forecasts raised')
story('rs5_vistra_uprate', 'ai_nuclear', 'product', 'Vistra考虑为数据中心客户提升核电机组功率。',
      ['Vistra'], 'Vistra weighs nuclear uprate for a data-center customer')
story('rs6_ceg_deal', 'ai_nuclear', 'm_and_a', '星座能源与云厂商宣布核电供电大单，支持AI数据中心。',
      ['Constellation Energy', 'hyperscaler'], 'Constellation Energy announces nuclear deal for AI data centers')
story('rs7_nuclear_upgrades', 'ai_nuclear', 'analyst', '多家券商上调核电股评级，称核电是AI交易的新方向。',
      ['Oklo', 'NuScale', 'Centrus Energy', 'Vistra'], 'Brokers upgrade nuclear names: "nuclear is the AI trade"')
story('fs1_lilly_oral', 'glp1', 'product', '礼来口服GLP-1三期数据超预期，减肥药板块继续走强。',
      ['Eli Lilly', 'orforglipron'], 'Lilly oral GLP-1 phase 3 data beats')
story('fs2_viking_data', 'glp1', 'product', 'Viking Therapeutics公布减肥药中期数据，市场再传收购传闻。',
      ['Viking Therapeutics'], 'Viking Therapeutics mid-stage data, takeover chatter')
story('fs3_hims_glp1', 'glp1', 'product', 'Hims & Hers扩大GLP-1产品线，订阅用户增长。',
      ['Hims & Hers Health'], 'Hims & Hers expands GLP-1 offering')
story('fs4_amgen_madrigal', 'glp1', 'product', '安进与Madrigal的代谢类药物进展受关注。',
      ['Amgen', 'Madrigal'], 'Amgen MariTide and Madrigal updates')
story('fs5_crowded', 'glp1', 'flows', '基金经理调查显示做多GLP-1是最拥挤的交易。',
      ['fund manager survey'], 'Survey: long GLP-1 is the most crowded trade')
story('fs6_novo_price_cut', 'glp1', 'product', '诺和诺德下调Wegovy现金价格，GLP-1定价压力上升。',
      ['Novo Nordisk', 'Wegovy'], 'Novo Nordisk cuts Wegovy cash price')

# ---------------------------------------------------------------- items under construction

POSTS: list[dict] = []          # tweets (list members and outside originals)
NEWS: list[dict] = []
VIDEOS: list[dict] = []


def _ann(event_type, stance, summary_zh, entities, *, relevant=True, fact=True, breaking=False):
    return dict(market_relevant=relevant, event_type=event_type, stance=stance, is_fact=fact,
                breaking_candidate=breaking, summary_zh=summary_zh, entities=entities)


def _story_ann(ref, stance, fact=True, breaking=False):
    s = STORIES[ref]
    return _ann(s['event_type'], stance, s['summary_zh'], s['entities'], fact=fact, breaking=breaking)


def tw(when, handle, text, lang, tickers=(), *, llm=None, story_ref=None, family=None, ann=None,
       stance='neutral', fact=True, breaking=False, reply_to=None):
    """A plain tweet (or a reply). ``tickers``: what the linker must find; ``llm``: the LLM's
    ticker hints (defaults to ``tickers``)."""
    if ann is None:
        ann = _story_ann(story_ref, stance, fact, breaking) if story_ref else None
    if ann is None:
        raise ValueError(f'tweet without annotation: {text[:40]}')
    p = dict(kind='post', at=when, handle=handle, text=text, lang=lang, tickers=list(tickers),
             llm=list(tickers if llm is None else llm), story=story_ref, family=family, ann=ann,
             reply_to=reply_to, ref=None)
    POSTS.append(p)
    return p


def rt(when, handle, orig):
    p = dict(kind='retweet', at=when, handle=handle, text=f'RT @{orig["handle"]}: {orig["text"]}',
             lang=orig['lang'], tickers=list(orig['tickers']), llm=list(orig['llm']),
             story=orig['story'], family=orig['family'], ann=dict(orig['ann']), reply_to=None,
             ref=orig)
    POSTS.append(p)
    return p


def qt(when, handle, text, lang, orig, tickers=(), *, llm=None, story_ref=None, family=None,
       ann=None, stance='neutral', fact=True):
    p = tw(when, handle, text, lang, tickers, llm=llm, story_ref=story_ref, family=family,
           ann=ann, stance=stance, fact=fact)
    p['kind'], p['ref'] = 'quote', orig
    return p


def news(feed, when, title, summary, lang, tickers=(), *, llm=None, story_ref=None, family=None,
         ann=None, stance='neutral', breaking=False, slug=None, excluded=False):
    if ann is None and story_ref:
        ann = _story_ann(story_ref, stance, True, breaking)
    n = dict(feed=feed, at=when, title=title, summary=summary, lang=lang, tickers=list(tickers),
             llm=list(tickers if llm is None else llm), story=story_ref, family=family, ann=ann,
             slug=slug or f'n{len(NEWS) + 1:03d}', excluded=excluded)
    NEWS.append(n)
    return n


# ================================================================= planted: breaking (Day 2)

b1 = tw(at(DAY2, '13:31'), 'syn_fedwatcher',
        'BREAKING: Federal Reserve announces an emergency 50 bp rate cut after an unscheduled '
        'meeting this morning. Statement cites "rapidly tightening financial conditions".', 'en',
        story_ref='brk_fed_cut', stance='mixed', breaking=True)
news('syn_flash', at(DAY2, '13:33'), 'FLASH: Fed cuts rates by 50 basis points in unscheduled move',
     'The Federal Reserve lowered its policy rate by half a percentage point at an unscheduled '
     'meeting on Wednesday, citing tightening financial conditions.', 'en',
     story_ref='brk_fed_cut', stance='mixed', breaking=True, slug='fed-emergency-cut')
tw(at(DAY2, '13:34'), 'syn_macrodesk',
   'Fed just cut 50bp in an unscheduled meeting. First intermeeting cut in years. Futures '
   'whipsawing, $SPY spiked then faded. Something broke somewhere.', 'en',
   story_ref='brk_fed_cut', stance='mixed', breaking=True)
tw(at(DAY2, '13:36'), 'syn_bondvigil',
   'Emergency Fed cut: 2y yield down 30bp in minutes, curve bull-steepening hard. $TLT ripping.',
   'en', story_ref='brk_fed_cut', stance='bullish', breaking=True)
tw(at(DAY2, '13:38'), 'syn_huaerjie',
   '突发：美联储刚刚召开非例行会议，紧急降息50个基点！美债收益率暴跌，股指期货大幅震荡。', 'zh',
   story_ref='brk_fed_cut', stance='mixed', breaking=True)
tw(at(DAY2, '13:40'), 'syn_tapereader',
   'Unscheduled Fed meeting, 50bp emergency cut. Tape is chaos: bids vanish then come back. '
   'Watching banks and small caps first.', 'en', story_ref='brk_fed_cut', stance='mixed',
   breaking=True)
rt(at(DAY2, '13:52'), 'syn_meigu_lao', b1)
qt(at(DAY2, '14:10'), 'syn_chartking',
   'Emergency cut = steeper curve. Banks like $JPM and $BAC are the tell today.', 'en', b1,
   ['JPM', 'BAC'], story_ref='brk_fed_cut', stance='bullish')
news('syn_cn', at(DAY2, '14:30'), '美联储紧急降息50个基点 美股期货剧烈波动',
     '美联储周三召开非例行会议，宣布降息50个基点，理由是金融条件快速收紧。', 'zh',
     story_ref='brk_fed_cut', stance='mixed')
news('syn_markets', at(DAY2, '15:05'), "Fed's surprise half-point cut: what the emergency move means",
     'The Federal Reserve cut rates by 50 basis points between meetings. Strategists weigh what '
     'the emergency move signals about credit conditions.', 'en',
     story_ref='brk_fed_cut', stance='mixed')
tw(at(DAY2, '16:20'), 'syn_hongguan',
   '复盘美联储紧急降息：非例行会议降息50基点，上一次这样操作是在危机时期，后续要看信用利差。', 'zh',
   story_ref='brk_fed_cut', stance='mixed', fact=False)

# Flash-feed items that are NOT the breaking event: the flash rule makes each a candidate the
# breaking-confirm step must reject (routine, scheduled data).
FLASH_ROUTINE = [
    news('syn_flash', at(DAY1, '15:00'), 'Treasury keeps 4-week bill auction size unchanged at $80 billion',
         'The Treasury said it will offer 4-week bills in an unchanged amount this week.', 'en',
         family='flash_routine',
         ann=_ann('policy', 'neutral', '美国财政部维持4周期国库券拍卖规模不变。', ['Treasury'])),
    news('syn_flash', at(DAY1, '19:30'), 'EIA: crude inventories fall 2.1 million barrels',
         'U.S. crude stocks fell by 2.1 million barrels last week, the EIA said.', 'en',
         family='flash_routine',
         ann=_ann('macro_data', 'neutral', 'EIA数据显示美国原油库存减少210万桶。', ['EIA'])),
    news('syn_flash', at(DAY2, '17:30'), 'Mortgage applications rise 3% in latest week',
         'Mortgage applications increased 3% from one week earlier, an industry survey showed.', 'en',
         family='flash_routine',
         ann=_ann('macro_data', 'neutral', '最新一周美国房贷申请量上升3%。', ['MBA'])),
]

# ================================================================= planted: rising theme

# --- Day 1: niche accounts only (+ niche trade press)
r1 = tw(at(DAY1, '11:20'), 'syn_gridnerd',
        'A hyperscaler just signed a 20-year PPA with Oklo for its first powerhouses. Small '
        'reactors feeding data centers is no longer a slide deck. $OKLO', 'en', ['OKLO'],
        story_ref='rs1_oklo_ppa', stance='bullish')
tw(at(DAY1, '12:05'), 'syn_smr_watch',
   'Oklo PPA detail: 20 years, multiple powerhouses, data-center campus. Biggest SMR offtake '
   'so far. Still years from first power though.', 'en', ['OKLO'],
   story_ref='rs1_oklo_ppa', stance='mixed')
tw(at(DAY1, '13:10'), 'syn_dc_power',
   '超大规模云厂商和Oklo签了20年购电协议，小型核反应堆直接给数据中心供电，$OKLO 这个方向值得跟踪。',
   'zh', ['OKLO'], story_ref='rs1_oklo_ppa', stance='bullish')
rt(at(DAY1, '14:40'), 'syn_reactor_rx', r1)

r2 = tw(at(DAY1, '13:00'), 'syn_smr_watch',
        'NRC accepted the NuScale uprated design application weeks ahead of schedule. Licensing '
        'speed is the real bottleneck for small reactors. $SMR', 'en', ['SMR'],
        story_ref='rs2_nuscale_nrc', stance='bullish')
tw(at(DAY1, '14:15'), 'syn_uranium_ua',
   'NuScale getting its uprated SMR design accepted early is a signal the NRC is speeding up. '
   'Good for the whole advanced reactor pipeline.', 'en', ['SMR'],
   story_ref='rs2_nuscale_nrc', stance='bullish')
news('syn_power', at(DAY1, '15:10'), 'NRC dockets NuScale uprate application ahead of schedule',
     'The Nuclear Regulatory Commission accepted NuScale Power\'s application for its uprated '
     'small modular reactor design for review earlier than planned.', 'en', ['SMR'],
     story_ref='rs2_nuscale_nrc', stance='bullish')

tw(at(DAY1, '15:30'), 'syn_uranium_ua',
   'Centrus Energy expands its HALEU enrichment contract. Advanced reactors need HALEU and '
   'almost nobody in the US makes it. $LEU', 'en', ['LEU'],
   story_ref='rs3_centrus_haleu', stance='bullish')
tw(at(DAY1, '17:05'), 'syn_reactor_rx',
   'HALEU supply is the quiet constraint on the reactor buildout; the Centrus Energy contract '
   'expansion helps. $LEU $OKLO', 'en', ['LEU', 'OKLO'],
   story_ref='rs3_centrus_haleu', stance='bullish')

tw(at(DAY1, '17:20'), 'syn_dc_power',
   '又一家机构上调数据中心用电需求预测，Constellation Energy 和 Vistra 这类核电独立电力商直接受益。',
   'zh', ['CEG', 'VST'], story_ref='rs4_dc_power_demand', stance='bullish')
news('syn_power', at(DAY1, '18:00'), 'Utilities raise data-center load forecasts again',
     'Grid operators and utilities lifted their data-center electricity demand forecasts, '
     'putting nuclear generators such as Constellation Energy and Vistra in focus.', 'en',
     ['CEG', 'VST'], story_ref='rs4_dc_power_demand', stance='bullish')
tw(at(DAY1, '19:10'), 'syn_gridnerd',
   'Interconnection queues are full of data-center load. Existing nuclear fleets (Constellation '
   'Energy, Vistra) are the only firm power you can buy this decade.', 'en', ['CEG', 'VST'],
   story_ref='rs4_dc_power_demand', stance='bullish')

tw(at(DAY1, '20:15'), 'syn_gridnerd',
   'Hearing Vistra is studying a nuclear uprate to serve a data-center customer. $VST', 'en',
   ['VST'], story_ref='rs5_vistra_uprate', stance='bullish', fact=False)
tw(at(DAY1, '21:40'), 'syn_dc_power',
   '传闻维斯特拉在评估核电机组扩容，给数据中心客户供电，$VST 盘后小涨。', 'zh', ['VST'],
   story_ref='rs5_vistra_uprate', stance='bullish', fact=False)

# --- Day 2: mainstream, news, video
c1 = tw(at(DAY2, '12:10'), 'syn_marketnora',
        'Constellation Energy and a hyperscaler announce a nuclear power deal for AI data centers. '
        'This is the second big nuclear offtake in two days. $CEG', 'en', ['CEG'],
        story_ref='rs6_ceg_deal', stance='bullish')
news('syn_markets', at(DAY2, '12:30'), 'Constellation Energy strikes nuclear power deal to feed AI data centers',
     'Constellation Energy agreed to supply nuclear power to a large cloud provider\'s data '
     'centers, the latest sign that AI demand is reshaping the power market.', 'en', ['CEG'],
     story_ref='rs6_ceg_deal', stance='bullish')
tw(at(DAY2, '12:55'), 'syn_megacapjoe',
   'Every hyperscaler now wants firm nuclear power for AI. Constellation Energy deal today, Oklo '
   'yesterday. $CEG $OKLO', 'en', ['CEG', 'OKLO'], story_ref='rs6_ceg_deal', stance='bullish')
tw(at(DAY2, '13:15'), 'syn_meigu_lao',
   '星座能源（$CEG）宣布和云厂商签核电供电大单，AI数据中心缺电的逻辑越来越硬。', 'zh', ['CEG'],
   story_ref='rs6_ceg_deal', stance='bullish')
rt(at(DAY2, '14:50'), 'syn_wallst_amy', c1)
news('syn_cn', at(DAY2, '15:20'), '星座能源签下AI数据中心核电大单 核电股集体走强',
     '星座能源与一家大型云服务商达成核电供电协议，Constellation Energy 股价盘中上涨。', 'zh', ['CEG'],
     llm=['CEG'], story_ref='rs6_ceg_deal', stance='bullish')
tw(at(DAY2, '15:45'), 'syn_energydesk',
   'Constellation Energy nuclear deal with a cloud giant: long-dated fixed price, premium to '
   'market. Nuclear is being repriced as AI infrastructure.', 'en', ['CEG'],
   story_ref='rs6_ceg_deal', stance='bullish')
tw(at(DAY2, '16:30'), 'syn_valuehound',
   'Careful chasing $CEG after the data-center nuclear deal; a lot is priced in already. Still, '
   'the demand signal is real.', 'en', ['CEG'], story_ref='rs6_ceg_deal', stance='mixed',
   fact=False)
news('syn_aggr', at(DAY2, '17:10'), 'Nuclear operators rally as AI data-center deals pile up',
     '', 'en', story_ref='rs6_ceg_deal', stance='bullish')
tw(at(DAY2, '18:20'), 'syn_zhang_ls',
   '星座能源这笔核电合同说明：AI数据中心最缺的不是芯片，是稳定电力。核电板块进入主流视野。', 'zh',
   [], llm=['CEG'], story_ref='rs6_ceg_deal', stance='bullish', fact=False)

u1 = tw(at(DAY2, '14:20'), 'syn_tapereader',
        'Brokers upgrading nuclear names across the board this morning. "Nuclear is the AI trade" '
        'is the new pitch. $OKLO $SMR $LEU $VST', 'en', ['OKLO', 'SMR', 'LEU', 'VST'],
        story_ref='rs7_nuclear_upgrades', stance='bullish')
news('syn_markets', at(DAY2, '14:45'), 'Brokerage initiates nuclear power stocks at buy, calls it the next AI trade',
     'Analysts started coverage of Oklo, NuScale Power and Centrus Energy with buy ratings, '
     'arguing AI data centers need firm nuclear power.', 'en', ['OKLO', 'SMR', 'LEU'],
     story_ref='rs7_nuclear_upgrades', stance='bullish')
tw(at(DAY2, '15:25'), 'syn_flowtrader',
   'Big call buying in nuclear after the upgrades: $OKLO and $SMR calls lit up, $VST too.', 'en',
   ['OKLO', 'SMR', 'VST'], story_ref='rs7_nuclear_upgrades', stance='bullish')
tw(at(DAY2, '16:05'), 'syn_caijing_k',
   '券商集体上调核电股评级，称"核电就是新的AI交易"，$OKLO $SMR 盘中大涨。', 'zh', ['OKLO', 'SMR'],
   story_ref='rs7_nuclear_upgrades', stance='bullish')
qt(at(DAY2, '16:50'), 'syn_chartking',
   'Nuclear basket breaking out of a six-month base on volume. Relative strength just turned up.',
   'en', u1, [], llm=['OKLO', 'SMR', 'LEU', 'VST'], story_ref='rs7_nuclear_upgrades',
   stance='bullish')
tw(at(DAY2, '17:40'), 'syn_riskdesk',
   'Upgrades into a rally: nuclear names need years of execution. Not saying sell, saying size '
   'it. $OKLO', 'en', ['OKLO'], story_ref='rs7_nuclear_upgrades', stance='bearish', fact=False)
tw(at(DAY2, '19:00'), 'syn_meigu_dd',
   '核电板块今天全面走强：Oklo、NuScale、Centrus Energy 都被上调评级，资金明显在追AI电力。', 'zh',
   ['OKLO', 'SMR', 'LEU'], story_ref='rs7_nuclear_upgrades', stance='bullish')
rt(at(DAY2, '20:30'), 'syn_touzi_xz', u1)

# Day 2 continuations of Day 1 stories by mainstream accounts
tw(at(DAY2, '13:45'), 'syn_techtrader',
   'Catching up on the Oklo PPA from yesterday: 20-year contract with a hyperscaler. Small '
   'reactors are now an AI capex line item. $OKLO', 'en', ['OKLO'],
   story_ref='rs1_oklo_ppa', stance='bullish')
tw(at(DAY2, '17:15'), 'syn_huaerjie',
   '昨天Oklo和云厂商签了20年购电协议，今天星座能源又签大单，小型核电从概念走向订单。$OKLO', 'zh',
   ['OKLO'], story_ref='rs1_oklo_ppa', stance='bullish')
tw(at(DAY2, '18:45'), 'syn_globalmacro',
   'The NRC accepting the NuScale uprate early matters more than any single PPA: licensing '
   'speed sets the pace for every SMR. $SMR', 'en', ['SMR'],
   story_ref='rs2_nuscale_nrc', stance='bullish')
news('syn_power', at(DAY2, '19:30'), 'Load growth from data centers drives record nuclear contracting',
     'Nuclear operators including Constellation Energy and Vistra report record interest from '
     'data-center developers.', 'en', ['CEG', 'VST'],
     story_ref='rs4_dc_power_demand', stance='bullish')
tw(at(DAY2, '20:10'), 'syn_marketnora',
   'Vistra nuclear uprate for a data-center customer is now confirmed by two sources. $VST', 'en',
   ['VST'], story_ref='rs5_vistra_uprate', stance='bullish')

VIDEOS.append(dict(
    video_id='synVid0002b', channel=ZH_CH, at=at(DAY2, '15:00'),
    title='核电是新的AI交易吗？Oklo、星座能源、NuScale 全解析',
    description='数据中心缺电，核电股被重新定价。',
    transcript_lang='zh-Hans', generated=False, story='rs7_nuclear_upgrades',
    tickers=['OKLO', 'SMR', 'CEG', 'VST', 'LEU'], llm=['OKLO', 'SMR', 'CEG', 'VST', 'LEU'],
    ann=_ann('analyst', 'bullish', '视频分析AI数据中心用电需求推动核电股重估，点评Oklo、星座能源、NuScale等。',
             ['Oklo', 'Constellation Energy', 'NuScale'], fact=False),
    snippets=[
        '大家好，今天聊一个这两天特别热的话题：核电是不是新的AI交易。',
        '先说背景，AI数据中心的用电需求增长非常快，电网接入排队已经排到好几年以后。',
        '昨天一家超大规模云厂商和 Oklo 签了20年的购电协议。',
        '今天 Constellation Energy 又宣布了给数据中心供电的核电大单。',
        '还有 NuScale 的小型堆设计申请被核管会提前受理，审批在加速。',
        'Centrus Energy 扩大了高丰度低浓铀的合同，这是先进反应堆的燃料瓶颈。',
        'Vistra 也在评估核电机组扩容。',
        '从价格上看，这一篮子核电股相对大盘的强弱刚刚开始转正。',
        '之前半年它们一直跑输标普，现在放量突破。',
        '风险也要讲清楚：小型堆真正发电要好几年，估值已经不便宜。',
        '我的看法是，这个主题还在早期，从小圈子开始扩散到主流。',
        '感谢观看，记得订阅。',
    ]))

# ================================================================= planted: fading theme

f1 = tw(at(DAY1, '11:05'), 'syn_healthdesk',
        'Eli Lilly oral GLP-1 orforglipron phase 3: weight loss beat expectations. GLP-1 trade '
        'just keeps going. $LLY', 'en', ['LLY'], story_ref='fs1_lilly_oral', stance='bullish')
news('syn_markets', at(DAY1, '11:30'), "Lilly's oral obesity pill tops expectations in late-stage trial",
     'Eli Lilly said its oral GLP-1 drug orforglipron produced weight loss above analyst '
     'expectations in a phase 3 study.', 'en', ['LLY'], story_ref='fs1_lilly_oral',
     stance='bullish')
tw(at(DAY1, '12:00'), 'syn_biotechbro',
   'orforglipron data is a home run. Oral GLP-1 at scale = Lilly owns obesity. $LLY to the moon',
   'en', ['LLY'], story_ref='fs1_lilly_oral', stance='bullish', fact=False)
tw(at(DAY1, '12:40'), 'syn_meigu_dd',
   '礼来口服减肥药三期数据超预期，$LLY 盘前大涨，GLP-1赛道还是最强主线。', 'zh', ['LLY'],
   story_ref='fs1_lilly_oral', stance='bullish')
f1b = tw(at(DAY1, '13:20'), 'syn_wallst_amy',
         'Lilly orforglipron beat. Every PM I talk to is already long GLP-1; today they are adding. $LLY',
         'en', ['LLY'], story_ref='fs1_lilly_oral', stance='bullish')
news('syn_cn', at(DAY1, '14:00'), '礼来口服GLP-1减肥药三期数据亮眼 股价创新高',
     '礼来公布口服GLP-1药物三期试验结果，减重效果好于预期，股价盘中创历史新高。', 'zh', ['LLY'],
     story_ref='fs1_lilly_oral', stance='bullish')
tw(at(DAY1, '14:35'), 'syn_glp1_lab',
   'Pill vs injection: oral GLP-1 widens the market a lot. Eli Lilly is the clear leader. $LLY',
   'en', ['LLY'], story_ref='fs1_lilly_oral', stance='bullish')
rt(at(DAY1, '15:25'), 'syn_daytrader', f1)
tw(at(DAY1, '16:10'), 'syn_zhang_ls', '礼来这个口服数据，减肥药行情还没完，回调都是机会。$LLY', 'zh',
   ['LLY'], story_ref='fs1_lilly_oral', stance='bullish', fact=False)
tw(at(DAY1, '17:30'), 'syn_closebell',
   'Closing note: $LLY +6% on oral GLP-1 data, new all-time high. Obesity names led healthcare.',
   'en', ['LLY'], story_ref='fs1_lilly_oral', stance='bullish')

f2 = tw(at(DAY1, '12:30'), 'syn_pharmapete',
        'Viking Therapeutics mid-stage data strong again, takeover chatter back. $VKTX', 'en',
        ['VKTX'], story_ref='fs2_viking_data', stance='bullish')
tw(at(DAY1, '13:45'), 'syn_smallcapsam',
   'Viking Therapeutics is the cleanest GLP-1 takeout candidate. Loading more $VKTX', 'en',
   ['VKTX'], story_ref='fs2_viking_data', stance='bullish', fact=False)
news('syn_aggr', at(DAY1, '14:20'), 'Viking Therapeutics shares jump on obesity drug data, deal talk',
     '', 'en', ['VKTX'], story_ref='fs2_viking_data', stance='bullish')
tw(at(DAY1, '15:40'), 'syn_laoniu', 'Viking Therapeutics 减肥药数据又超预期，收购传闻再起，$VKTX 继续拿着。',
   'zh', ['VKTX'], story_ref='fs2_viking_data', stance='bullish')
qt(at(DAY1, '16:45'), 'syn_optionsguy', 'Upside calls in $VKTX trading 4x normal volume after the data.',
   'en', f2, ['VKTX'], story_ref='fs2_viking_data', stance='bullish')
tw(at(DAY1, '18:30'), 'syn_biotechbro', 'VKTX data + takeover chatter. Everyone wants obesity exposure.',
   'en', ['VKTX'], story_ref='fs2_viking_data', stance='bullish')

f3 = tw(at(DAY1, '13:05'), 'syn_techtrader',
        'Hims & Hers Health expands its GLP-1 offering, subscribers up again. $HIMS', 'en',
        ['HIMS'], story_ref='fs3_hims_glp1', stance='bullish')
tw(at(DAY1, '14:50'), 'syn_mom_invest', 'Hims & Hers Health GLP-1 subscriptions keep growing. Holding $HIMS',
   'en', ['HIMS'], story_ref='fs3_hims_glp1', stance='bullish')
tw(at(DAY1, '16:25'), 'syn_xiaosan', 'Hims & Hers Health 扩大GLP-1产品线，订阅用户继续增长，$HIMS 强势。',
   'zh', ['HIMS'], story_ref='fs3_hims_glp1', stance='bullish')
rt(at(DAY1, '17:50'), 'syn_swingkid', f3)
tw(at(DAY1, '20:05'), 'syn_bagholder', 'HIMS GLP-1 growth is insane, adding more on any dip', 'en',
   ['HIMS'], story_ref='fs3_hims_glp1', stance='bullish', fact=False)

tw(at(DAY1, '15:15'), 'syn_glp1_lab',
   'Amgen MariTide monthly dosing and Madrigal on the liver side: the whole metabolic complex is '
   'bid. $AMGN $MDGL', 'en', ['AMGN', 'MDGL'], story_ref='fs4_amgen_madrigal', stance='bullish')
tw(at(DAY1, '17:00'), 'syn_pharmapete', 'Amgen MariTide update looks fine; GLP-1 halo lifting Amgen and Madrigal.',
   'en', ['AMGN', 'MDGL'], story_ref='fs4_amgen_madrigal', stance='bullish')
news('syn_markets', at(DAY1, '18:15'), 'Amgen, Madrigal climb as investors pile into metabolic drugs',
     'Shares of Amgen and Madrigal Pharmaceuticals rose as investors extended bets on obesity and '
     'metabolic treatments.', 'en', ['AMGN', 'MDGL'], story_ref='fs4_amgen_madrigal',
     stance='bullish')
tw(at(DAY1, '19:20'), 'syn_chartist_k', '安进和 Madrigal 跟着减肥药板块一起涨，$AMGN $MDGL 都在高位。', 'zh',
   ['AMGN', 'MDGL'], story_ref='fs4_amgen_madrigal', stance='bullish')

tw(at(DAY1, '16:00'), 'syn_flowtrader',
   'Fund manager survey: "long GLP-1" is the most crowded trade for a third month. Positioning '
   'is one-sided. $LLY $VKTX $HIMS', 'en', ['LLY', 'VKTX', 'HIMS'], story_ref='fs5_crowded',
   stance='bullish')
news('syn_markets', at(DAY1, '16:30'), 'Survey: long GLP-1 drugmakers is the most crowded trade',
     'Fund managers named long positions in obesity-drug makers such as Eli Lilly the most '
     'crowded trade for a third straight month.', 'en', ['LLY'], story_ref='fs5_crowded',
     stance='bullish')
tw(at(DAY1, '18:50'), 'syn_huaerjie', '基金经理调查：做多GLP-1连续三个月是最拥挤交易，礼来、$HIMS 持仓集中。', 'zh',
   ['LLY', 'HIMS'], story_ref='fs5_crowded', stance='bullish')
tw(at(DAY1, '21:00'), 'syn_wallst_amy',
   'Nobody I know is underweight GLP-1. When the survey says most crowded, listen. $LLY', 'en',
   ['LLY'], story_ref='fs5_crowded', stance='bullish', fact=False)
VIDEOS.append(dict(
    video_id='synVid0001a', channel=EN_CH, at=at(DAY1, '16:40'),
    title='Why GLP-1 stocks only go up: Lilly, Viking, Hims & Hers',
    description='Obesity drugs are the trade of the decade. Here is why we stay long.',
    transcript_lang='en', generated=True, story='fs5_crowded',
    tickers=['LLY', 'VKTX', 'HIMS', 'AMGN'], llm=['LLY', 'VKTX', 'HIMS', 'AMGN'],
    ann=_ann('analyst', 'bullish', '视频极度看好GLP-1减肥药股，认为礼来、Viking、Hims & Hers只会上涨。',
             ['Eli Lilly', 'Viking Therapeutics', 'Hims & Hers Health'], fact=False),
    snippets=[
        'welcome back, today we talk about the trade of the decade, GLP-1 obesity drugs',
        'Eli Lilly just posted phase three data for its oral pill orforglipron and it beat',
        'Viking Therapeutics had strong mid-stage data and everyone is talking takeover',
        'Hims & Hers Health keeps adding GLP-1 subscribers every month',
        'Amgen has MariTide coming with monthly dosing',
        'yes the fund manager survey says it is the most crowded trade',
        'but crowded can stay crowded, these stocks only go up',
        'we are staying long the whole basket and adding on any dip',
        'not financial advice, see you next time',
    ]))

# --- Day 2: sparse and doubtful
n1 = tw(at(DAY2, '13:05'), 'syn_healthdesk',
        'Novo Nordisk cuts the Wegovy cash price sharply. GLP-1 pricing pressure is here. $LLY $HIMS',
        'en', ['LLY', 'HIMS'], llm=['NVO', 'LLY', 'HIMS'], story_ref='fs6_novo_price_cut',
        stance='bearish')
news('syn_markets', at(DAY2, '13:20'), 'Novo Nordisk slashes Wegovy cash price as obesity drug competition heats up',
     'Novo Nordisk lowered the cash price of Wegovy, raising questions about pricing for Eli Lilly '
     'and telehealth sellers such as Hims & Hers Health.', 'en', ['LLY', 'HIMS'],
     llm=['NVO', 'LLY', 'HIMS'], story_ref='fs6_novo_price_cut', stance='bearish')
tw(at(DAY2, '15:10'), 'syn_shortseller',
   'Wegovy price cut is the first crack in the GLP-1 story. Crowded longs, falling prices. $HIMS',
   'en', ['HIMS'], llm=['NVO', 'HIMS'], story_ref='fs6_novo_price_cut', stance='bearish',
   fact=False)
news('syn_cn', at(DAY2, '16:00'), '诺和诺德下调Wegovy现金价格 减肥药价格战升温',
     '诺和诺德宣布下调Wegovy自费价格，市场担心礼来等公司的定价压力。', 'zh', ['LLY'],
     llm=['NVO', 'LLY'], story_ref='fs6_novo_price_cut', stance='bearish')
tw(at(DAY2, '17:50'), 'syn_laoniu', '诺和诺德降价，减肥药板块今天集体走弱，礼来 也跟跌，$HIMS 跌得最多。', 'zh',
   ['LLY', 'HIMS'], llm=['NVO', 'LLY', 'HIMS'], story_ref='fs6_novo_price_cut', stance='bearish')
qt(at(DAY2, '19:40'), 'syn_riskdesk', 'Good news priced, bad news sells: GLP-1 names down on a competitor price cut.',
   'en', n1, [], llm=['LLY', 'HIMS'], story_ref='fs6_novo_price_cut', stance='bearish', fact=False)
tw(at(DAY2, '14:30'), 'syn_biotechbro', 'Still long $LLY but the oral data pop already faded. Hmm.', 'en',
   ['LLY'], story_ref='fs1_lilly_oral', stance='mixed', fact=False)
tw(at(DAY2, '18:10'), 'syn_smallcapsam', 'No takeover, no follow-through. Trimming $VKTX here.', 'en',
   ['VKTX'], story_ref='fs2_viking_data', stance='bearish', fact=False)
news('syn_aggr', at(DAY2, '20:00'), 'Obesity drug stocks slip as price war fears grow',
     '', 'en', story_ref='fs6_novo_price_cut', stance='bearish')

# ================================================================= background noise

# Family -> (event type, market relevant, lines). Each line: (lang, text template, tickers, llm
# extra, stance, zh summary). ``{T}`` slots take (cashtag-or-name text, symbol) from a pool.
CASH_POOL = ['NVDA', 'AAPL', 'MSFT', 'AMZN', 'TSLA', 'META', 'GOOGL', 'NFLX', 'AMD', 'AVGO', 'PLTR',
             'UBER', 'COIN', 'HOOD', 'ORCL', 'MU', 'INTC', 'DIS', 'BA', 'WMT']
NAME_POOL = [('Nvidia', 'NVDA'), ('Microsoft', 'MSFT'), ('Tesla', 'TSLA'), ('Netflix', 'NFLX'),
             ('Palantir', 'PLTR'), ('Broadcom', 'AVGO'), ('Walmart', 'WMT'), ('Boeing', 'BA'),
             ('Disney', 'DIS'), ('Uber', 'UBER'), ('Coinbase', 'COIN'), ('Oracle', 'ORCL')]
ZH_POOL = [('英伟达', 'NVDA'), ('特斯拉', 'TSLA'), ('微软', 'MSFT'), ('亚马逊', 'AMZN'), ('博通', 'AVGO'),
           ('甲骨文', 'ORCL'), ('奈飞', 'NFLX'), ('苹果公司', 'AAPL')]

NOISE: dict[str, dict] = {
    'session_chatter': dict(event='flows', relevant=True, lines=[
        ('en', 'Futures flat into the open, volume light. Waiting for the 10am data.', [], 'neutral',
         '开盘前期货持平，成交清淡，等待10点数据。'),
        ('en', 'Breadth is ugly under the surface even with the index green.', [], 'bearish',
         '指数上涨但市场宽度很差。'),
        ('en', 'Quiet tape. Nothing to do is also a position.', [], 'neutral', '市场清淡，观望也是一种仓位。'),
        ('zh', '今天美股开盘平淡，成交量偏低，观望为主。', [], 'neutral', '美股开盘平淡、成交偏低。'),
        ('zh', '收盘前尾盘拉升，空头回补比较明显。', [], 'bullish', '尾盘拉升，空头回补。'),
        ('en', 'Closing auction imbalance to buy, biggest in a week.', [], 'bullish', '收盘集合竞价买盘失衡为一周最大。'),
    ]),
    'megacap_cashtag': dict(event='other', relevant=True, lines=[
        ('en', '${T} holding the 50-day again. Bulls defending it every time.', ['{T}'], 'bullish',
         '{T}再次守住50日均线。'),
        ('en', 'Trimmed some ${T} into strength, still core long.', ['{T}'], 'neutral', '逢高减持部分{T}，仍为核心多头。'),
        ('en', '${T} relative weakness today is notable. Not touching it.', ['{T}'], 'bearish', '{T}今日相对走弱。'),
        ('en', 'Weekly chart on ${T} looks like a coil. Patience.', ['{T}'], 'neutral', '{T}周线收敛整理。'),
    ]),
    'megacap_name': dict(event='other', relevant=True, lines=[
        ('en', '{N} keeps grinding higher with no news. Strong hands.', ['{T}'], 'bullish', '{N}无消息持续上涨。'),
        ('en', 'Anyone else think {N} is getting expensive here?', ['{T}'], 'mixed', '质疑{N}估值偏高。'),
        ('en', '{N} at the top of my watchlist for next week.', ['{T}'], 'neutral', '{N}列入下周观察名单。'),
    ]),
    'megacap_zh': dict(event='other', relevant=True, lines=[
        ('zh', '{Z}今天走势很稳，回调就是加仓机会。', ['{T}'], 'bullish', '{Z}走势稳健。'),
        ('zh', '{Z}估值有点高了，先减一点仓位。', ['{T}'], 'bearish', '认为{Z}估值偏高，减仓。'),
        ('zh', '{Z}下周有活动，关注一下成交量变化。', ['{T}'], 'neutral', '关注{Z}下周活动及成交量。'),
    ]),
    'fed_talk': dict(event='central_bank', relevant=True, day1_only=True, lines=[
        ('en', 'Fed speaker today: "no rush" on policy changes, data dependent as always.', [], 'neutral',
         '美联储官员称政策调整不急，依赖数据。'),
        ('en', 'Two Fed officials sounding patient this week. Market pricing barely moved.', [], 'neutral',
         '本周两位美联储官员表态耐心，市场定价变化不大。'),
        ('zh', '美联储官员今天讲话偏鸽，但强调不急于行动。', [], 'neutral', '美联储官员讲话偏鸽但不急于行动。'),
    ]),
    'oil_energy': dict(event='macro_data', relevant=True, lines=[
        ('en', 'Crude bouncing off support again. OPEC headlines doing the work.', [], 'bullish', '原油在支撑位反弹。'),
        ('en', 'Exxon and Chevron lagging the oil bounce. Odd divergence.', ['XOM', 'CVX'], 'bearish',
         '埃克森美孚和雪佛龙落后于油价反弹。'),
        ('zh', '油价今天反弹，埃克森美孚跟涨有限。', ['XOM'], 'neutral', '油价反弹，埃克森美孚涨幅有限。'),
        ('en', 'Natural gas storage draw bigger than expected, front month up.', [], 'bullish', '天然气库存降幅超预期。'),
    ]),
    'crypto_collision': dict(event='other', relevant=False, lines=[
        ('en', 'gm. $SOL to 300 is programmed, alts waking up.', [], 'bullish', '加密货币闲聊：看好SOL。'),
        ('en', '$SUI and $SEI pumping, alt season feels close. Not selling a single token.', [], 'bullish',
         '加密货币闲聊：SUI、SEI上涨。'),
        ('en', '$LTC halving narrative again? This coin never dies.', [], 'neutral', '加密货币闲聊：莱特币。'),
        ('zh', '$ETH 今晚又拉了一波，币圈情绪回暖。', [], 'bullish', '以太坊上涨，币圈情绪回暖。'),
    ]),
    'code_chatter': dict(event='other', relevant=False, lines=[
        ('en', 'reminder: echo $PATH before blaming the build. it is always the path.', [], 'neutral',
         '程序员闲聊：环境变量问题。'),
        ('en', 'my script reads $HOME and $USER and still breaks on CI. send help', [], 'neutral',
         '程序员闲聊：脚本在CI上出错。'),
        ('en', 'Rewrote the board layout, swapped the SMR resistor pack, works now.', [], 'neutral',
         '硬件爱好者：更换贴片电阻后电路正常。'),
    ]),
    'prices_life': dict(event='other', relevant=False, lines=[
        ('en', 'Coffee is $5 now and rent went up $200. Inflation is personal.', [], 'neutral', '生活开销上涨的感慨。'),
        ('en', 'Paid $40 for lunch downtown. Never again.', [], 'neutral', '午餐太贵的抱怨。'),
        ('en', 'Target run done, gym next. Weekend mode.', [], 'neutral', '周末日常。'),
    ]),
    'life_zh': dict(event='other', relevant=False, lines=[
        ('zh', '今天买了一袋苹果，特别甜，推荐。', [], 'neutral', '生活闲聊：苹果很甜。'),
        ('zh', '下雪了，晨跑改成跑步机。', [], 'neutral', '生活闲聊：下雪改跑步机。'),
        ('zh', '周末做了红烧肉，家里人都说好吃。', [], 'neutral', '生活闲聊：周末做菜。'),
    ]),
    'sports': dict(event='other', relevant=False, lines=[
        ('en', 'That fourth quarter comeback was unreal. Best game of the season.', [], 'neutral', '体育闲聊：比赛逆转。'),
        ('en', 'Trade deadline rumors already? It is December.', [], 'neutral', '体育闲聊：交易传闻。'),
        ('en', 'New patch dropped, ranked is a mess again.', [], 'neutral', '游戏闲聊：版本更新。'),
    ]),
    'options_flow': dict(event='flows', relevant=True, lines=[
        ('en', 'Unusual call volume in ${T} weeklies. Someone wants upside by Friday.', ['{T}'], 'bullish',
         '{T}周期权看涨期权成交异常。'),
        ('en', 'Put skew in ${T} jumped into the close. Hedging or knowing?', ['{T}'], 'bearish', '{T}看跌期权偏度上升。'),
    ]),
    'macro_data': dict(event='macro_data', relevant=True, lines=[
        ('en', 'CPI next week: consensus 0.2% core. Whisper is lower.', [], 'neutral', '下周CPI核心预期0.2%。'),
        ('en', 'Jobless claims trending up slowly. Labor market cooling, not cracking.', [], 'neutral',
         '初请失业金人数缓慢上升，就业市场降温。'),
        ('zh', '下周CPI数据很关键，市场预期核心通胀继续回落。', [], 'neutral', '下周CPI关键，预期通胀回落。'),
    ]),
    'china_adr': dict(event='other', relevant=True, lines=[
        ('zh', '阿里巴巴和京东今天跟着港股走弱，中概股情绪一般。', [], 'bearish', '中概股走弱。'),
        ('en', '$BABA and $JD lagging, China ADRs still range-bound.', [], 'neutral', '中概股区间震荡。'),
        ('zh', '拼多多 财报前期权隐含波动率走高。', ['PDD'], 'neutral', '拼多多财报前隐含波动率上升。'),
        ('zh', '台积电 月营收数据不错，但美股盘前反应平淡。', [], 'neutral', '台积电月营收不错但反应平淡。'),
    ]),
    'earnings_other': dict(event='earnings', relevant=True, lines=[
        ('en', 'Costco comps strong again, membership renewals near record.', ['COST'], 'bullish', '好市多同店销售强劲。'),
        ('en', '${T} earnings date next week. IV already elevated.', ['{T}'], 'neutral', '{T}下周发布财报，隐含波动率偏高。'),
        ('en', 'Caterpillar dealer inventories look heavy into year end.', ['CAT'], 'bearish', '卡特彼勒经销商库存偏高。'),
    ]),
}
# zh-name templates ({Z}) and English-name templates ({N}) pick from their pools
NOISE_COUNTS = {   # how many posts each family gets (retweets / quotes / replies come on top)
    'session_chatter': 40, 'megacap_cashtag': 60, 'megacap_name': 40, 'megacap_zh': 40,
    'fed_talk': 12, 'oil_energy': 28, 'crypto_collision': 26, 'code_chatter': 15,
    'prices_life': 18, 'life_zh': 20, 'sports': 18, 'options_flow': 32, 'macro_data': 20,
    'china_adr': 24, 'earnings_other': 26,
}
NOISE_NEWS = [
    ('syn_markets', DAY1, '10:00', 'Retail sales preview: holiday spending seen steady',
     'Economists expect steady holiday spending in next week\'s retail sales report.', [], 'macro_data',
     'neutral', '零售销售前瞻：假日消费预计平稳。'),
    ('syn_markets', DAY1, '20:30', 'Walmart, Costco lead retail stocks higher',
     'Shares of Walmart and Costco Wholesale gained as investors favored defensive retailers.',
     ['WMT', 'COST'], 'other', 'bullish', '沃尔玛和好市多领涨零售股。'),
    ('syn_markets', DAY2, '21:30', 'Oil settles higher on supply worries',
     'Crude futures settled higher as traders weighed supply risks.', [], 'macro_data', 'bullish',
     '原油因供应担忧收高。'),
    ('syn_cn', DAY1, '09:00', '美股盘前： 三大股指期货小幅波动', '美股三大股指期货盘前小幅波动，投资者关注本周数据。',
     [], 'flows', 'neutral', '美股期货盘前小幅波动。'),
    ('syn_cn', DAY1, '22:00', '英伟达股价收涨 科技股整体平稳', '英伟达收涨，科技股整体走势平稳。', ['NVDA'], 'other',
     'bullish', '英伟达收涨，科技股平稳。'),
    ('syn_cn', DAY2, '10:30', '国际油价 周三小幅上涨', '国际油价周三亚洲时段小幅上涨。', [], 'macro_data', 'neutral',
     '国际油价小幅上涨。'),
    ('syn_cn', DAY2, '22:30', '美股收盘： 银行股领涨', '美股周三收盘，银行股领涨，摩根大通涨幅居前。', ['JPM'], 'flows',
     'bullish', '美股收盘银行股领涨。'),
    ('syn_power', DAY1, '13:30', 'Transmission permitting reform bill advances in committee',
     'A bill to speed up permits for interstate transmission lines advanced in committee.', [], 'policy',
     'neutral', '输电许可改革法案在委员会获得推进。'),
    ('syn_aggr', DAY1, '16:15', 'Holiday travel demand seen at record, airlines say', '', [], 'other', 'bullish',
     '航空公司称假日出行需求创纪录。'),
    ('syn_aggr', DAY2, '11:00', 'Consumer confidence edges up in early December survey', '', [], 'macro_data',
     'neutral', '12月初消费者信心小幅上升。'),
    ('syn_aggr', DAY2, '22:00', 'Streaming price hikes test subscriber loyalty', '', [], 'other', 'neutral',
     '流媒体涨价考验用户黏性。'),
    ('syn_markets', DAY1, '13:40', 'Boeing deliveries pick up in November',
     'Boeing said deliveries rose in November as production stabilized.', ['BA'], 'other', 'bullish',
     '波音11月交付量回升。'),
    ('syn_markets', DAY2, '11:10', 'Microsoft, Nvidia steady ahead of chip export rule review',
     'Shares of Microsoft and Nvidia were little changed before an expected review of export rules.',
     ['MSFT', 'NVDA'], 'policy', 'neutral', '微软和英伟达股价平稳，等待出口规则审查。'),
    ('syn_markets', DAY2, '19:50', 'Small caps jump after the rate cut as banks rally',
     'The Russell 2000 outperformed and bank shares rose after the Fed move.', [], 'flows', 'bullish',
     '降息后小盘股和银行股走强。'),
    ('syn_cn', DAY1, '16:40', '特斯拉股价震荡 市场关注交付数据', '特斯拉股价盘中震荡，投资者关注年末交付数据。', ['TSLA'],
     'other', 'neutral', '特斯拉股价震荡，关注交付数据。'),
    ('syn_cn', DAY2, '18:30', '黄金价格 创阶段新高', '受降息预期推动，国际金价创阶段新高。', [], 'macro_data', 'bullish',
     '金价创阶段新高。'),
    ('syn_power', DAY2, '12:20', 'Gas turbine backlog stretches into 2030',
     'Utilities face multi-year waits for new gas turbines, a turbine maker said.', [], 'other', 'neutral',
     '燃气轮机订单积压到2030年。'),
    ('syn_aggr', DAY1, '19:45', 'Airline stocks rise as fuel costs ease', '', [], 'other', 'bullish',
     '燃油成本下降推动航空股上涨。'),
]
# One item per feed the evening before day 1: a real feed is never empty (an empty body is a
# parse failure in ``intel.ingest.news``).
NOISE_NEWS += [
    ('syn_flash', DAY0, '21:00', 'Asian markets open mixed', 'Asian equity markets opened mixed on Tuesday.',
     [], 'flows', 'neutral', '亚洲股市开盘涨跌互现。'),
    ('syn_markets', DAY0, '22:00', 'Stocks end little changed ahead of busy data week',
     'U.S. stocks finished little changed as investors waited for inflation data.', [], 'flows',
     'neutral', '美股收盘变化不大，等待通胀数据。'),
    ('syn_cn', DAY0, '23:00', '隔夜美股 三大指数涨跌不一', '隔夜美股三大指数涨跌不一，市场等待本周通胀数据。', [], 'flows',
     'neutral', '隔夜美股涨跌不一。'),
    ('syn_power', DAY0, '20:00', 'Grid operator issues winter reliability outlook',
     'A regional grid operator said winter reserves look adequate under normal weather.', [], 'other',
     'neutral', '电网运营商发布冬季可靠性展望。'),
    ('syn_aggr', DAY0, '21:30', 'Holiday shipping volumes hit a seasonal peak', '', [], 'other', 'neutral',
     '假日运输量达到季节性高峰。'),
]
# Titles the news adapter must drop (``NewsCfg.exclude_title_patterns``): never items.
EXCLUDED_NEWS = [
    ('syn_aggr', DAY2, '09:00', 'NVDA'),
    ('syn_aggr', DAY1, '12:00', 'Oklo Inc. (OKLO) | Stock Price & Latest News'),
]
VIDEOS.append(dict(
    video_id='synVid0003c', channel=EN_CH, at=at(DAY2, '21:00'),
    title='Holiday retail check: Walmart and Costco into year end',
    description='Retail into the holidays: traffic, margins and what we are watching.',
    transcript_lang='en', generated=False, story=None, family='retail_video',
    tickers=['WMT', 'COST'], llm=['WMT', 'COST'],
    ann=_ann('other', 'neutral', '视频点评假日零售季，关注沃尔玛和好市多的客流与利润率。',
             ['Walmart', 'Costco'], fact=False),
    snippets=[
        'hi everyone, quick holiday retail check today',
        'Walmart traffic data looks solid into the holidays',
        'Costco keeps posting strong comps and renewal rates',
        'margins are the question with promotions picking up',
        'we will look at the retail sales report next week',
        'thanks for watching',
    ]))


# ---------------------------------------------------------------- noise scheduling

def _active_minutes(rng: random.Random, day: datetime) -> datetime:
    """A time weighted to the US session (11:00-23:00 UTC) with some overnight posts."""
    if rng.random() < 0.85:
        minute = rng.randint(11 * 60, 23 * 60 + 30)
    else:
        minute = rng.randint(0, 11 * 60 - 1)
    return day + timedelta(minutes=minute)


def _fill(template: str, slot: tuple[str, str] | None) -> str:
    if slot is None:
        return template
    shown, sym = slot
    return (template.replace('${T}', f'${sym}').replace('{N}', shown).replace('{Z}', shown)
            .replace('{T}', sym))


def _window_ok(family_times: list[tuple[datetime, str]], when: datetime, handle: str) -> bool:
    """At most 2 distinct authors of one family inside any 15-minute window (incl. this one)."""
    near = {h for t, h in family_times if abs((t - when).total_seconds()) < BREAKING_WINDOW_MIN * 60}
    near.add(handle)
    return len(near) < BREAKING_MIN_AUTHORS


def build_noise(rng: random.Random) -> None:
    posters = [h for h in LISTED[MAIN] + LISTED[NICHE]]
    zh_posters = [h for h in posters if any('一' <= c <= '鿿' for c in AUTHOR[h][1])]
    en_posters = [h for h in posters if h not in zh_posters]
    noise_posts: list[dict] = []
    for family, spec in NOISE.items():
        times: list[tuple[datetime, str]] = []
        lines = spec['lines']
        for k in range(NOISE_COUNTS[family]):
            lang, template, tickers, stance, summary = lines[k % len(lines)]
            slot = None
            if '${T}' in template or '{T}' in template:
                sym = CASH_POOL[(k * 7 + len(family)) % len(CASH_POOL)]
                slot = (sym, sym)
            if '{N}' in template:
                slot = NAME_POOL[(k * 5 + len(family)) % len(NAME_POOL)]
            if '{Z}' in template:
                slot = ZH_POOL[(k * 3 + len(family)) % len(ZH_POOL)]
            text = _fill(template, slot)
            # make repeats of one line distinct posts, not copies
            if k >= len(lines):
                text = f'{text} {_SUFFIX[lang][k % len(_SUFFIX[lang])]}'
            syms = [_fill(t, slot) for t in tickers]
            pool = zh_posters if lang == 'zh' else en_posters
            for _ in range(500):
                handle = pool[rng.randrange(len(pool))]
                day = DAY0 if k < 2 else (DAY1 if (k % 2 == 0 or spec.get('day1_only')) else DAY2)
                when = (day + timedelta(hours=20, minutes=rng.randint(0, 239)) if day == DAY0
                        else _active_minutes(rng, day))
                if spec.get('day1_only') and day == DAY2:
                    continue
                if _window_ok(times, when, handle) and not _near_breaking(when, family):
                    break
            else:
                raise RuntimeError(f'cannot place noise post in {family}')
            times.append((when, handle))
            p = tw(when, handle, text, lang, syms, family=family,
                   ann=_ann(spec['event'], stance, _fill(summary, slot), [] if not syms else syms,
                            relevant=spec['relevant'], fact=stance == 'neutral'))
            noise_posts.append(p)
    # retweets, quotes and replies of noise (and a few of outside accounts' posts)
    def fits(family: str, when: datetime, handle: str) -> bool:
        return when < DAY3 and not _near_breaking(when, family) and _window_ok(
            [(p['at'], p['handle']) for p in POSTS if p['family'] == family], when, handle)

    listed = LISTED[MAIN] + LISTED[NICHE]
    for i in range(50):
        orig = noise_posts[(i * 11) % len(noise_posts)]
        handle = listed[(i * 13 + 5) % len(listed)]
        when = orig['at'] + timedelta(minutes=40 + (i * 17) % 300)
        if handle != orig['handle'] and fits(orig['family'], when, handle):
            rt(when, handle, orig)
    outside = [a[0] for a in AUTHORS if a[4] is None]
    for i in range(18):
        family = ['megacap_cashtag', 'crypto_collision', 'session_chatter', 'options_flow',
                  'life_zh', 'sports'][i % 6]
        spec = NOISE[family]
        lang, template, tickers, stance, summary = spec['lines'][i % len(spec['lines'])]
        sym = CASH_POOL[(i * 3) % len(CASH_POOL)]
        slot = (sym, sym) if ('${T}' in template or '{T}' in template) else None
        when = (DAY1 if i % 2 else DAY2) + timedelta(hours=12 + i % 9, minutes=(i * 7) % 60)
        orig_at = when - timedelta(hours=6 + i % 20)
        handle = listed[(i * 7 + 3) % len(listed)]
        if not (fits(family, orig_at, outside[i % 6]) and fits(family, when, handle)):
            continue
        base = dict(kind='post', at=orig_at, handle=outside[i % 6],
                    text=f'{_fill(template, slot)} {_SUFFIX[lang][(i + 3) % len(_SUFFIX[lang])]}',
                    lang=lang, tickers=[_fill(t, slot) for t in tickers],
                    llm=[_fill(t, slot) for t in tickers], story=None, family=family,
                    ann=_ann(spec['event'], stance, _fill(summary, slot), [],
                             relevant=spec['relevant'], fact=stance == 'neutral'),
                    reply_to=None, ref=None)
        POSTS.append(base)
        if i % 3 == 0:
            qt(when, handle, _QUOTE_LINES[i % len(_QUOTE_LINES)], 'en', base, family=family,
               ann=_ann('other', 'neutral', '转发评论。', [], relevant=spec['relevant'], fact=False))
        else:
            rt(when, handle, base)
    for i in range(40):
        orig = noise_posts[(i * 19 + 3) % len(noise_posts)]
        handle = listed[(i * 11 + 9) % len(listed)]
        when = orig['at'] + timedelta(minutes=25 + (i * 23) % 200)
        if handle == orig['handle'] or not fits('replies', when, handle):
            continue
        lang = orig['lang']
        tw(when, handle, _REPLY_LINES[lang][i % len(_REPLY_LINES[lang])], lang, family='replies',
           ann=_ann('other', 'neutral', '回复闲聊。', [], relevant=False, fact=False), reply_to=orig)


_SUFFIX = {'en': ['(again)', 'Noted.', 'We will see.', 'Thoughts?', 'Watching.', 'Day trade only.',
                  'Small size.', 'Long term view.', 'Just my notes.'],
           'zh': ['（再记一笔）', '先记下。', '再看看。', '大家怎么看？', '持续观察。', '仅供参考。', '小仓位。',
                  '长期视角。']}
_QUOTE_LINES = ['This.', 'Hard disagree, but interesting.', 'Saving this one.', 'Same thing I noticed.']
_REPLY_LINES = {'en': ['Agree.', 'Source?', 'Interesting, thanks.', 'Not so sure about that.',
                       'What timeframe?'],
                'zh': ['同意。', '有出处吗？', '学习了。', '不太认同。', '时间周期是多久？']}


def _near_breaking(when: datetime, family: str) -> bool:
    """Keep macro-ish noise away from the breaking burst so it cannot join its window."""
    burst = at(DAY2, '13:31')
    return family in ('session_chatter', 'macro_data', 'fed_talk') and \
        abs((when - burst).total_seconds()) < 3600


# ---------------------------------------------------------------- ids

TWITTER_EPOCH_MS = 1288834974657


def assign_ids() -> None:
    """Snowflake ids from publish time; ties broken by a sequence number."""
    for seq, p in enumerate(sorted(POSTS, key=lambda p: (p['at'], p['handle'], p['text']))):
        ms = int((p['at'] - datetime(1970, 1, 1)).total_seconds() * 1000)
        p['id'] = str(((ms - TWITTER_EPOCH_MS) << 22) | (seq & 0x3FFFFF))


# ---------------------------------------------------------------- X GraphQL rendering

def _created(dt: datetime) -> str:
    return dt.strftime('%a %b %d %H:%M:%S +0000 %Y')


def _user(handle: str) -> dict:
    name, followers, verified = AUTHOR[handle][1], AUTHOR[handle][2], AUTHOR[handle][3]
    uid = USER_ID[handle]
    return {'__typename': 'User', 'rest_id': uid, 'is_blue_verified': verified, 'legacy': {
        'id_str': uid, 'screen_name': handle, 'name': name, 'description': 'synthetic account',
        'created_at': 'Mon Jan 04 12:00:00 +0000 2021', 'followers_count': followers,
        'friends_count': 300, 'statuses_count': 5000, 'favourites_count': 100, 'listed_count': 10,
        'media_count': 0, 'location': '', 'verified': False,
        'profile_image_url_https': f'https://pbs.example.com/{handle}.jpg'}}


def _tweet(p: dict) -> dict:
    legacy = {'id_str': p['id'], 'created_at': _created(p['at']), 'full_text': p['text'],
              'lang': p['lang'], 'reply_count': 0, 'retweet_count': 0, 'favorite_count': 0,
              'quote_count': 0, 'conversation_id_str': p['reply_to']['id'] if p['reply_to'] else p['id'],
              'user_id_str': USER_ID[p['handle']],
              'entities': {'symbols': [{'text': s} for s in p['tickers']]}}
    obj = {'__typename': 'Tweet', 'rest_id': p['id'],
           'core': {'user_results': {'result': _user(p['handle'])}}, 'legacy': legacy}
    if p['reply_to']:
        legacy['in_reply_to_status_id_str'] = p['reply_to']['id']
        legacy['in_reply_to_screen_name'] = p['reply_to']['handle']
    if p['kind'] == 'retweet':
        legacy['retweeted_status_result'] = {'result': _tweet(p['ref'])}
    if p['kind'] == 'quote':
        legacy['quoted_status_id_str'] = p['ref']['id']
        legacy['is_quote_status'] = True
        legacy['quoted_status_permalink'] = {
            'expanded': f'https://x.com/{p["ref"]["handle"]}/status/{p["ref"]["id"]}'}
        obj['quoted_status_result'] = {'result': _tweet(p['ref'])}
    return obj


def _page(posts: list[dict], bottom: str) -> dict:
    entries = [{'entryId': f'tweet-{p["id"]}', 'sortIndex': p['id'],
                'content': {'entryType': 'TimelineTimelineItem', 'itemContent': {
                    'itemType': 'TimelineTweet', 'tweet_results': {'result': _tweet(p)}}}}
               for p in posts]
    entries.append({'entryId': f'cursor-bottom-{bottom}',
                    'content': {'entryType': 'TimelineTimelineCursor', 'cursorType': 'Bottom',
                                'value': bottom}})
    return {'data': {'list': {'tweets_timeline': {'timeline': {'instructions': [
        {'type': 'TimelineAddEntries', 'entries': entries}]}}}}}


# ---------------------------------------------------------------- RSS / Atom rendering

def _rfc822(dt: datetime) -> str:
    return dt.strftime('%a, %d %b %Y %H:%M:%S +0000')


def news_link(n: dict) -> str:
    host = FEEDS[n['feed']][2]
    if FEEDS[n['feed']][5]:
        return f'https://{host}/rss/articles/{n["slug"]}?oc=5'
    return f'https://{host}/{n["at"]:%Y/%m/%d}/{n["slug"]}'


def news_item_id(n: dict) -> str:
    return 'rss:' + hashlib.sha1(news_link(n).encode()).hexdigest()


def render_feed(slug: str, entries: list[dict]) -> str:
    name, url, host, lang, _flash, aggr = FEEDS[slug]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<!-- WP8.1 synthetic feed: fictional events. -->',
           '<rss version="2.0">', '<channel>', f'<title>{escape(name)}</title>',
           f'<link>https://{host}/</link>', f'<description>{escape(name)}</description>',
           f'<language>{lang}</language>']
    for n in sorted(entries, key=lambda e: e['at'], reverse=True):
        link = news_link(n)
        title = n['title']
        out.append('<item>')
        if aggr:
            pub, href = AGGR_PUBLISHER
            out.append(f'<title>{escape(title)} - {escape(pub)}</title>')
            out.append(f'<link>{escape(link)}</link>')
            out.append(f'<guid isPermaLink="false">{escape(link)}</guid>')
            out.append(f'<pubDate>{_rfc822(n["at"])}</pubDate>')
            desc = (f'<a href="{link}" target="_blank">{escape(title)}</a>&nbsp;&nbsp;'
                    f'<font color="#6f6f6f">{escape(pub)}</font>')
            out.append(f'<description>{escape(desc)}</description>')
            out.append(f'<source url="{href}">{escape(pub)}</source>')
        else:
            out.append(f'<title>{escape(title)}</title>')
            out.append(f'<link>{escape(link)}</link>')
            out.append(f'<guid isPermaLink="true">{escape(link)}</guid>')
            out.append(f'<pubDate>{_rfc822(n["at"])}</pubDate>')
            out.append(f'<description>{escape("<p>" + n["summary"] + "</p>")}</description>')
        out.append('</item>')
    out += ['</channel>', '</rss>', '']
    return '\n'.join(out)


def video_url(v: dict) -> str:
    return f'https://www.youtube.com/watch?v={v["video_id"]}'


def render_channel(channel: str, videos: list[dict]) -> str:
    name = CHANNELS[channel][0]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<!-- WP8.1 synthetic YouTube channel feed: invented channel and videos. -->',
           '<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
           'xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">',
           f' <link rel="self" href="http://www.youtube.com/feeds/videos.xml?channel_id={channel}"/>',
           f' <id>yt:channel:{channel[2:]}</id>', f' <yt:channelId>{channel[2:]}</yt:channelId>',
           f' <title>{escape(name)}</title>',
           f' <link rel="alternate" href="https://www.youtube.com/channel/{channel}"/>',
           f' <author><name>{escape(name)}</name>'
           f'<uri>https://www.youtube.com/channel/{channel}</uri></author>',
           ' <published>2021-03-01T00:00:00+00:00</published>']
    for v in sorted(videos, key=lambda v: v['at'], reverse=True):
        stamp = v['at'].strftime('%Y-%m-%dT%H:%M:%S+00:00')
        out += [' <entry>', f'  <id>yt:video:{v["video_id"]}</id>',
                f'  <yt:videoId>{v["video_id"]}</yt:videoId>', f'  <yt:channelId>{channel}</yt:channelId>',
                f'  <title>{escape(v["title"])}</title>',
                f'  <link rel="alternate" href="{video_url(v)}"/>',
                f'  <author><name>{escape(name)}</name></author>',
                f'  <published>{stamp}</published>', f'  <updated>{stamp}</updated>',
                '  <media:group>', f'   <media:title>{escape(v["title"])}</media:title>',
                f'   <media:description>{escape(v["description"])}</media:description>',
                '  </media:group>', ' </entry>']
    out += ['</feed>', '']
    return '\n'.join(out)


# ---------------------------------------------------------------- rounds

def rounds() -> list[tuple[str, datetime]]:
    times = [DAY1 + timedelta(hours=2 * k) for k in range(25)] + [at(DAY2, '13:45')]
    return [(f'r{i:02d}', t) for i, t in enumerate(sorted(times))]


# ---------------------------------------------------------------- bars

HOLIDAYS = {date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26),
            date(2026, 12, 25), date(2027, 1, 1)}
BARS_START, BARS_END = date(2026, 6, 1), date(2027, 1, 8)


def sessions() -> list[date]:
    out, d = [], BARS_START
    while d <= BARS_END:
        if d.weekday() < 5 and d not in HOLIDAYS:
            out.append(d)
        d += timedelta(days=1)
    return out


START_PRICE = {'SPY': 650.0, 'CEG': 280.0, 'VST': 160.0, 'OKLO': 70.0, 'SMR': 25.0, 'LEU': 220.0,
               'LLY': 900.0, 'VKTX': 35.0, 'HIMS': 40.0, 'AMGN': 300.0, 'MDGL': 450.0}
BASE_VOLUME = {'SPY': 70e6, 'CEG': 3e6, 'VST': 6e6, 'OKLO': 12e6, 'SMR': 20e6, 'LEU': 1e6,
               'LLY': 3.5e6, 'VKTX': 5e6, 'HIMS': 15e6, 'AMGN': 2.5e6, 'MDGL': 0.5e6}


def _excess_drift(basket: str, d: date) -> float:
    """Daily excess drift over SPY by date (the planted price story)."""
    if basket == 'ai_nuclear':
        if d < date(2026, 11, 20):
            return -0.0015
        if d < date(2026, 12, 1):
            return 0.0
        return 0.006
    if d < date(2026, 11, 13):
        return 0.0035
    if d < date(2026, 11, 25):
        return 0.0
    return -0.005


def _volume_mult(basket: str | None, d: date) -> float:
    if basket == 'ai_nuclear' and d >= date(2026, 12, 1):
        return 1.9
    if basket == 'glp1' and date(2026, 11, 1) <= d < date(2026, 11, 25):
        return 1.5
    return 1.0


def build_bars(rng: random.Random) -> list[dict]:
    days = sessions()
    spy_r = [rng.gauss(0.0004, 0.006) for _ in days]
    docs = []
    basket_of = {s: ref for ref, th in THEMES.items() for s in th['basket']}
    for sym in ['SPY'] + [s for th in THEMES.values() for s in th['basket']]:
        basket = basket_of.get(sym)
        price = START_PRICE[sym]
        for i, d in enumerate(days):
            if sym == 'SPY':
                r = spy_r[i]
            else:
                r = 1.1 * spy_r[i] + _excess_drift(basket, d) + rng.gauss(0, 0.011)
            r = max(-0.07, min(0.07, r))
            prev = price
            price = round(prev * (1 + r), 2)
            gap = rng.gauss(0, 0.003)
            open_ = round(prev * (1 + gap), 2)
            high = round(max(open_, price) * (1 + abs(rng.gauss(0, 0.004))), 2)
            low = round(min(open_, price) * (1 - abs(rng.gauss(0, 0.004))), 2)
            volume = float(round(BASE_VOLUME[sym] * _volume_mult(basket, d) * math.exp(rng.gauss(0, 0.2))))
            docs.append({'ticker': sym, 'interval': '1d',
                         'trade_date': f'{d:%Y,%m,%d},00,00,00,000000', 'open': open_, 'high': high,
                         'low': low, 'close': price, 'volume': volume, 'dividends': 0.0,
                         'stock_splits': 0.0})
    return docs


# ticker collection rows (shape of production ``ticker``; sector labels are generic)
TICKER_ROWS = [
    ('CEG', 'Constellation Energy Corporatio', 'Utilities', 'Utilities - Renewable'),
    ('VST', 'Vistra Corp.', 'Utilities', 'Utilities - Independent Power Producers'),
    ('OKLO', 'Oklo Inc.', 'Utilities', 'Utilities - Regulated Electric'),
    ('SMR', 'NuScale Power Corporation', 'Industrials', 'Specialty Industrial Machinery'),
    ('LEU', 'Centrus Energy Corp.', 'Energy', 'Uranium'),
    ('LLY', 'Eli Lilly and Company', 'Healthcare', 'Drug Manufacturers - General'),
    ('VKTX', 'Viking Therapeutics, Inc.', 'Healthcare', 'Biotechnology'),
    ('HIMS', 'Hims & Hers Health, Inc.', 'Consumer Defensive', 'Household & Personal Products'),
    ('AMGN', 'Amgen Inc.', 'Healthcare', 'Drug Manufacturers - General'),
    ('MDGL', 'Madrigal Pharmaceuticals, Inc.', 'Healthcare', 'Biotechnology'),
]


def _key(s: str) -> str:
    return s.lower().replace(' - ', '-').replace(' & ', '-').replace(' ', '-')


def ticker_rows() -> list[dict]:
    return [{'ticker': t, 'name': n, 'sector': s, 'sectorDisp': s, 'sectorKey': _key(s),
             'industry': i, 'industryDisp': i, 'industryKey': _key(i)} for t, n, s, i in TICKER_ROWS]


# ---------------------------------------------------------------- annotations

def annotation(ann: dict, lang: str, llm: list[str]) -> dict:
    return {'lang': lang, 'market_relevant': ann['market_relevant'], 'event_type': ann['event_type'],
            'stance': ann['stance'], 'is_fact': ann['is_fact'],
            'breaking_candidate': ann['breaking_candidate'], 'summary_zh': ann['summary_zh'],
            'entities': list(dict.fromkeys(ann['entities']))[:8],
            'tickers': [{'symbol': s, 'stance': ann['stance'] if ann['stance'] != 'neutral' else None}
                        for s in dict.fromkeys(llm)]}


# ---------------------------------------------------------------- writing

def _dump(path: Path, obj, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if compact:
        text = json.dumps(obj, ensure_ascii=False, separators=(',', ':'), sort_keys=False)
    else:
        text = json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=False)
    path.write_text(text + '\n', encoding='utf-8')


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def iso(dt: datetime) -> str:
    return dt.strftime('%Y-%m-%dT%H:%M:%S')


def generate(out: Path) -> None:
    rng = random.Random(SEED)
    build_noise(rng)
    for n in NOISE_NEWS:
        feed, day, hhmm, title, summary, tickers, event, stance, zh = n
        news(feed, at(day, hhmm), title, summary, 'zh' if feed == 'syn_cn' else 'en', tickers,
             family='news_noise', ann=_ann(event, stance, zh, [], fact=True))
    for feed, day, hhmm, title in EXCLUDED_NEWS:
        news(feed, at(day, hhmm), title, '', 'en', family='excluded', excluded=True,
             ann=_ann('other', 'neutral', '-', []))
    assign_ids()
    bars = build_bars(random.Random(SEED + 1))

    # ---- sources
    sources = []
    for list_id in (MAIN, NICHE):
        sources.append({'key': f'xlist:{list_id}', 'kind': 'x_list', 'name': LIST_NAMES[list_id],
                        'url': '', 'enabled': True, 'flash': False, 'languages': [],
                        'added_at': iso(SOURCES_ADDED)})
    for slug, (name, url, _h, lang, flash, _a) in FEEDS.items():
        sources.append({'key': f'rss:{slug}', 'kind': 'rss', 'name': name, 'url': url, 'enabled': True,
                        'flash': flash, 'languages': [lang.split('-')[0].lower()],
                        'added_at': iso(SOURCES_ADDED)})
    for channel, (name, langs) in CHANNELS.items():
        sources.append({'key': f'yt:{channel}', 'kind': 'youtube', 'name': name, 'url': '',
                        'enabled': True, 'flash': False, 'languages': langs,
                        'added_at': iso(SOURCES_ADDED)})
    _dump(out / 'sources.json', sources)

    # ---- X pages per round
    manifest_rounds = []
    timelines = {lid: sorted((p for p in POSTS if AUTHOR[p['handle']][4] == lid),
                             key=lambda p: int(p['id']), reverse=True) for lid in (MAIN, NICHE)}
    rss_files: dict[tuple[str, tuple], str] = {}
    yt_files: dict[tuple[str, tuple], str] = {}
    prev = None
    for rid, rt_at in rounds():
        entry = {'id': rid, 'at': iso(rt_at), 'x': {}, 'rss': {}, 'youtube': {}}
        for lid, tl in timelines.items():
            visible = [p for p in tl if p['at'] <= rt_at]
            new = [p for p in visible if prev is None or p['at'] > prev]
            old = [p for p in visible if p not in new][:OVERLAP]
            pages = [new[i:i + PAGE_SIZE] for i in range(0, len(new), PAGE_SIZE)]
            if old:
                pages.append(old)
            rendered = [_page(pg, f'{lid}-{rid}-{k}') for k, pg in enumerate(pages)]
            path = f'x/{lid}/{rid}.json'
            _dump(out / path, {'list_id': lid, 'round': rid, 'pages': rendered}, compact=True)
            entry['x'][lid] = path
        for slug in FEEDS:
            items = [n for n in NEWS if n['feed'] == slug and n['at'] <= rt_at]
            ident = tuple(n['slug'] for n in items)
            if (slug, ident) not in rss_files:
                path = f'rss/{slug}/s{len([k for k in rss_files if k[0] == slug]):02d}.xml'
                _write(out / path, render_feed(slug, items))
                rss_files[(slug, ident)] = path
            entry['rss'][slug] = rss_files[(slug, ident)]
        for channel in CHANNELS:
            vids = [v for v in VIDEOS if v['channel'] == channel and v['at'] <= rt_at]
            ident = tuple(v['video_id'] for v in vids)
            if (channel, ident) not in yt_files:
                path = f'youtube/{channel}_s{len([k for k in yt_files if k[0] == channel]):02d}.xml'
                _write(out / path, render_channel(channel, vids))
                yt_files[(channel, ident)] = path
            entry['youtube'][channel] = yt_files[(channel, ident)]
        manifest_rounds.append(entry)
        prev = rt_at
    transcripts = {v['video_id']: {'language_code': v['transcript_lang'], 'is_generated': v['generated'],
                                   'snippets': [{'text': s, 'start': 6.0 * i, 'duration': 6.0}
                                                for i, s in enumerate(v['snippets'])]}
                   for v in VIDEOS}
    _dump(out / 'youtube/transcripts.json', transcripts)
    _dump(out / 'manifest.json', {
        'about': 'Ingest replay plan: for each round, the raw body each fake transport returns. '
                 'X: GraphQL ListLatestTweetsTimeline pages (list_timeline_raw yields them in order). '
                 'RSS: the feed body for the source url. YouTube: the channel feed body; transcripts '
                 'for youtube-transcript-api in youtube/transcripts.json. Freeze the clock '
                 '(intel.contracts.utcnow) at the round time.',
        'clock': {'first': manifest_rounds[0]['at'], 'last': manifest_rounds[-1]['at']},
        'rounds': manifest_rounds, 'transcripts': 'youtube/transcripts.json',
        'sources': 'sources.json', 'bars': 'market/ticker_daily_info.jsonl',
        'tickers': 'market/ticker.json',
        'universe': '../wp2.2/universe_snapshot.json (seed the ticker collection with it plus '
                    'market/ticker.json; link_items needs >= 500 symbols)',
        'llm': 'llm.json', 'llm_slots': 'llm_slots.json', 'key': 'key.json'})

    # ---- market data
    _dump(out / 'market/ticker.json', ticker_rows())
    (out / 'market').mkdir(parents=True, exist_ok=True)
    (out / 'market/ticker_daily_info.jsonl').write_text(
        ''.join(json.dumps(d, separators=(',', ':')) + '\n' for d in bars), encoding='utf-8')

    # ---- key + llm
    items: dict[str, dict] = {}
    annotate: dict[str, dict] = {}

    def add(item_id, **fields):
        if item_id in items:
            return
        items[item_id] = fields

    for p in sorted(POSTS, key=lambda p: int(p['id'])):
        handle_list = AUTHOR[p['handle']][4]
        role = p['kind'] if handle_list else 'original'
        add(f'x:{p["id"]}', kind='tweet', author=p['handle'], published_at=iso(p['at']),
            lang=p['lang'], role=role, story=p['story'], theme=STORIES[p['story']]['theme'] if p['story'] else None,
            family=p['family'], tickers=sorted(set(p['tickers'])), tickers_llm=sorted(set(p['llm'])),
            source_kind='x', list=handle_list,
            ref=f'x:{p["ref"]["id"]}' if p['ref'] else None,
            reply_to=f'x:{p["reply_to"]["id"]}' if p['reply_to'] else None)
        annotate[f'x:{p["id"]}'] = annotation(p['ann'], p['lang'], p['llm'])
    for n in sorted(NEWS, key=lambda n: (n['at'], n['slug'])):
        if n['excluded']:
            continue
        iid = news_item_id(n)
        host = AGGR_PUBLISHER[1].removeprefix('https://www.') if FEEDS[n['feed']][5] else FEEDS[n['feed']][2]
        add(iid, kind='news', author=host, published_at=iso(n['at']), lang=n['lang'], role='news',
            story=n['story'], theme=STORIES[n['story']]['theme'] if n['story'] else None,
            family=n['family'], tickers=sorted(set(n['tickers'])), tickers_llm=sorted(set(n['llm'])),
            source_kind='rss', feed=f'rss:{n["feed"]}', flash=FEEDS[n['feed']][4], title=n['title'])
        annotate[iid] = annotation(n['ann'], n['lang'], n['llm'])
    for v in VIDEOS:
        iid = f'yt:{v["video_id"]}'
        add(iid, kind='video', author=CHANNELS[v['channel']][0], published_at=iso(v['at']),
            lang=v['transcript_lang'].split('-')[0], role='video', story=v['story'],
            theme=STORIES[v['story']]['theme'] if v['story'] else None, family=v.get('family'),
            tickers=sorted(set(v['tickers'])), tickers_llm=sorted(set(v['llm'])),
            source_kind='youtube', channel=f'yt:{v["channel"]}')
        annotate[iid] = annotation(v['ann'], v['transcript_lang'].split('-')[0], v['llm'])

    stories_out = {}
    for ref, s in STORIES.items():
        members = [iid for iid, it in items.items() if it['story'] == ref]
        stories_out[ref] = {'title': s['title'], 'theme': s['theme'], 'breaking': s['breaking'],
                            'event_type': s['event_type'], 'items': members,
                            'authors': sorted({items[i]['author'] for i in members}),
                            'first_seen': min(items[i]['published_at'] for i in members),
                            'source_kinds': sorted({items[i]['source_kind'] for i in members})}
    brk = [iid for iid in stories_out['brk_fed_cut']['items'] if items[iid]['role'] in ('post', 'news')]
    burst = sorted((items[i]['published_at'], items[i]['author'], i) for i in brk
                   if at(DAY2, '13:30') <= datetime.fromisoformat(items[i]['published_at']) <= at(DAY2, '13:41'))
    themes_out = {}
    for ref, th in THEMES.items():
        members = [iid for iid, it in items.items() if it['theme'] == ref]
        by_day = {}
        for label, day in (('day1', DAY1), ('day2', DAY2)):
            day_items = [i for i in members if items[i]['published_at'][:10] == f'{day:%Y-%m-%d}']
            by_day[label] = {'items': len(day_items),
                             'authors': len({items[i]['author'] for i in day_items}),
                             'source_kinds': sorted({items[i]['source_kind'] for i in day_items}),
                             'stories': sorted({items[i]['story'] for i in day_items})}
        themes_out[ref] = {**th, 'stories': [s for s, v in STORIES.items() if v['theme'] == ref],
                           'items': members, 'by_day': by_day}
    flash_routine = [news_item_id(n) for n in NEWS if FEEDS[n['feed']][4] and not n['excluded']
                     and n['story'] != 'brk_fed_cut']
    title_of = {news_item_id(n): n['title'] for n in NEWS}
    excluded = [{'feed': f'rss:{f}', 'title': t, 'published_at': iso(at(d, h))}
                for f, d, h, t in EXCLUDED_NEWS]
    prior = {}
    for ref in THEMES:
        series = []
        for k in range(30, 0, -1):
            d = DAY1 - timedelta(days=k)
            if ref == 'ai_nuclear':
                count = 1 + (k % 3 == 0)
            else:
                count = 30 + (30 - k) + (k % 4) * 3
            series.append({'date': f'{d:%Y-%m-%d}', 'mentions': count})
        prior[ref] = series
    key = {
        'about': 'Answer key of the WP8.1 synthetic corpus. All handles, list ids, channel ids and '
                 'events are invented; only public US symbols and company names are real. tickers = '
                 'what intel.process.tickers must link (cashtag, bare symbol or company name) on the '
                 'WP2.2 universe snapshot + market/ticker.json; tickers_llm = the ticker hints of the '
                 'recorded annotation (may add symbols the linker cannot see, e.g. Chinese names, or '
                 'symbols outside the universe such as NVO that validation must drop).',
        'days': {'day1': f'{DAY1:%Y-%m-%d}', 'day2': f'{DAY2:%Y-%m-%d}'},
        'universe_extra': [r['ticker'] for r in ticker_rows()],
        'not_in_universe': ['NVO', 'TSM', 'BABA', 'JD', 'SPY', 'TLT', 'SOL', 'ETH', 'SUI', 'SEI'],
        'breaking': {
            'story': 'brk_fed_cut',
            'rule': {'window_minutes': BREAKING_WINDOW_MIN, 'min_authors': BREAKING_MIN_AUTHORS},
            'burst': [{'published_at': t, 'author': a, 'item_id': i} for t, a, i in burst],
            'flash_item': news_item_id(next(n for n in NEWS if n['slug'] == 'fed-emergency-cut')),
            'expected': 'exactly one story flagged breaking, one intel_alert (breaking:<story_id>)',
        },
        'flash_candidates_to_reject': flash_routine,
        'stories': stories_out,
        'themes': themes_out,
        'price_expectations': {
            'as_of': f'{DAY2:%Y%m%d}',
            'ai_nuclear': {'rs_spy_5d': '>0', 'rs_change': '>0', 'forward_excess_5d': '>0',
                           'forward_excess_20d': '>0'},
            'glp1': {'rs_spy_5d': '<0', 'rs_change': '<0', 'forward_excess_5d': '<0',
                     'forward_excess_20d': '<0'},
        },
        'prior_attention': {'about': 'Synthetic daily mention counts for the 30 days before day1, '
                                     'per planted theme, for seeding a baseline after discovery '
                                     '(optional).', **prior},
        'excluded_news': excluded,
        'items': items,
    }
    _dump(out / 'key.json', key)
    _dump(out / 'llm.json', {'annotate': annotate, 'generate': {}})
    _dump(out / 'llm_slots.json', {
        'about': 'Responses for purposes whose output schemas arrive in Wave 3. Fill llm.json '
                 '"generate" with entries {"match": <prompt substring>, "output": <schema fields>} '
                 'once WP3.2 (breaking_confirm) and WP4.2 (theme_name) define their schemas.',
        'breaking_confirm': [
            {'story': 'brk_fed_cut', 'match': 'emergency', 'verdict': {'new_event': True,
                                                                       'market_relevant': True}},
            *({'item': iid, 'match': title_of[iid][:30],
               'verdict': {'new_event': False, 'market_relevant': False}} for iid in flash_routine),
            {'default': True, 'match': '', 'verdict': {'new_event': False, 'market_relevant': False}},
        ],
        'theme_name': [
            {'theme': ref, 'match': th['keywords'][0], 'name_zh': th['name_zh'], 'name_en': th['name_en'],
             'description': th['story'], 'market_relevant': True, 'duplicate_of': None}
            for ref, th in THEMES.items()],
    })


def main(argv: list[str]) -> None:
    out = Path(argv[1]).resolve() if len(argv) > 1 else HERE
    generate(out)


if __name__ == '__main__':
    main(sys.argv)
