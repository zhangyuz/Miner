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
import re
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
story('rs8_vistra_colocate', 'ai_nuclear', 'product', '一家数据中心开发商申请在Vistra的得州核电站旁建设园区。',
      ['Vistra', 'Texas'], 'Data-center developer files to co-locate next to a Vistra nuclear plant')
story('rs9_nuscale_framework', 'ai_nuclear', 'product', 'NuScale与中西部一家电力公司签署12模块电站框架协议。',
      ['NuScale'], 'NuScale signs 12-module plant framework with a Midwest utility')
story('rs10_crane_restart', 'ai_nuclear', 'product', '星座能源表示其退役反应堆重启进度提前。',
      ['Constellation Energy'], 'Constellation says its reactor restart is ahead of schedule')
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
tw(at(DAY1, '07:40'), 'syn_gridnerd',
   'Permit filing spotted: a data-center developer wants to build a campus right next to a Vistra '
   'nuclear plant in Texas, behind the meter.', 'en', ['VST'], story_ref='rs8_vistra_colocate',
   stance='bullish')
tw(at(DAY1, '08:35'), 'syn_dc_power',
   '得州有数据中心开发商申请在 Vistra 核电站旁边建园区，直接表后供电，绕开电网排队。', 'zh', ['VST'],
   story_ref='rs8_vistra_colocate', stance='bullish')
tw(at(DAY1, '08:10'), 'syn_smr_watch',
   'NuScale signed a framework agreement with a Midwest utility for a 12-module plant. Framework, '
   'not a firm order, but the first multi-module plan in the US.', 'en', ['SMR'],
   story_ref='rs9_nuscale_framework', stance='mixed')
tw(at(DAY1, '09:20'), 'syn_reactor_rx',
   'A 12-module NuScale plant framework with a Midwest utility. If it firms up, that is the SMR '
   'order book finally starting. $SMR', 'en', ['SMR'], story_ref='rs9_nuscale_framework',
   stance='bullish')
tw(at(DAY1, '09:05'), 'syn_uranium_ua',
   'Constellation Energy says the restart of its retired reactor is running ahead of schedule; '
   'fuel loading could come months early.', 'en', ['CEG'], story_ref='rs10_crane_restart',
   stance='bullish')
news('syn_power', at(DAY1, '10:40'), 'Reactor restart ahead of schedule, Constellation Energy says',
     'Constellation Energy said work to restart a retired nuclear reactor is ahead of plan, with '
     'fuel loading possible earlier than expected.', 'en', ['CEG'], story_ref='rs10_crane_restart',
     stance='bullish')
tw(at(DAY1, '10:25'), 'syn_gridnerd',
   'Restarting a retired reactor ahead of schedule is the cheapest firm power on the grid. '
   'Constellation Energy keeps executing.', 'en', ['CEG'], story_ref='rs10_crane_restart',
   stance='bullish')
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
tw(at(DAY2, '11:20'), 'syn_wallst_amy',
   'Morning call: every utility analyst is rewriting load forecasts for data centers. Nuclear '
   'names Constellation Energy and Vistra are the obvious winners.', 'en', ['CEG', 'VST'],
   story_ref='rs4_dc_power_demand', stance='bullish')
tw(at(DAY2, '12:35'), 'syn_kejigu',
   '数据中心用电预测又被上调，Constellation Energy 和 Vistra 这样的核电运营商最受益。', 'zh',
   ['CEG', 'VST'], story_ref='rs4_dc_power_demand', stance='bullish')
tw(at(DAY2, '14:00'), 'syn_closebell',
   'Midday: nuclear names leading the tape. $CEG $VST $OKLO all at highs while the index chops.',
   'en', ['CEG', 'VST', 'OKLO'], story_ref='rs6_ceg_deal', stance='bullish')
tw(at(DAY2, '15:05'), 'syn_quantcap',
   'Factor note: a nuclear basket (Constellation Energy, Vistra, Oklo, NuScale, Centrus Energy) '
   'just flipped to positive relative strength versus SPY for the first time in six months.',
   'en', ['CEG', 'VST', 'OKLO', 'SMR', 'LEU'], story_ref='rs7_nuclear_upgrades', stance='bullish')
tw(at(DAY2, '16:15'), 'syn_meigu_lao',
   'Centrus Energy 的HALEU燃料合同昨天没人关注，今天核电板块大涨后才被翻出来。$LEU', 'zh', ['LEU'],
   story_ref='rs3_centrus_haleu', stance='bullish')
tw(at(DAY2, '17:00'), 'syn_globalmacro',
   'HALEU is the choke point for advanced reactors; Centrus Energy is the only US enricher with a '
   'license for it. $LEU', 'en', ['LEU'], story_ref='rs3_centrus_haleu', stance='bullish')
tw(at(DAY2, '18:00'), 'syn_daytrader',
   'Nuclear day: $SMR $OKLO ripping on volume. Chasing is dangerous, but the trend changed.', 'en',
   ['SMR', 'OKLO'], story_ref='rs7_nuclear_upgrades', stance='bullish')
tw(at(DAY2, '19:20'), 'syn_touzi_xz',
   '核电股今天全线放量上涨，NuScale 的12模块框架协议也被市场重新定价。$SMR', 'zh', ['SMR'],
   story_ref='rs9_nuscale_framework', stance='bullish')
tw(at(DAY2, '20:50'), 'syn_techtrader',
   'The Texas co-location filing next to a Vistra plant is the template: data centers behind the '
   'meter at nuclear sites. $VST', 'en', ['VST'], story_ref='rs8_vistra_colocate', stance='bullish')
tw(at(DAY2, '21:30'), 'syn_energydesk',
   'Constellation Energy reactor restart ahead of schedule plus the new data-center deal: the '
   'company is executing on every front. $CEG', 'en', ['CEG'], story_ref='rs10_crane_restart',
   stance='bullish')
tw(at(DAY2, '22:10'), 'syn_caijing_k',
   '今天核电板块的成交量是过去三个月的两倍，资金开始从小圈子扩散到主流。$OKLO $CEG', 'zh',
   ['OKLO', 'CEG'], story_ref='rs7_nuclear_upgrades', stance='bullish')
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
    video_id='synVid0001a', channel=EN_CH, at=at(DAY1, '16:40'), transcript_from=at(DAY1, '20:30'),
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

# Every noise post is a distinct hand-written line (noise_lines.txt), used once. Families only label
# the topic: (event type, market relevant, zh label used in the recorded summary).
FAMILIES = {
    'session': ('flows', True, '盘面闲聊'), 'stock': ('other', True, '个股点评'),
    'fed': ('central_bank', True, '美联储官员表态'), 'oil': ('macro_data', True, '能源市场'),
    'crypto': ('other', False, '加密货币闲聊'), 'code': ('other', False, '程序员闲聊'),
    'life': ('other', False, '生活闲聊'), 'sports': ('other', False, '体育娱乐闲聊'),
    'options': ('flows', True, '期权异动'), 'macro': ('macro_data', True, '宏观数据'),
    'earnings': ('earnings', True, '财报前瞻'), 'sector': ('flows', True, '板块轮动'),
    'tech': ('product', False, '数码产品闲聊'),
}
DAY1_ONLY = {'fed'}                         # Fed talk stays away from the Day-2 emergency cut
NEAR_BREAKING_FAMILIES = {'session', 'macro', 'fed'}


def noise_lines() -> list[dict]:
    rows = []
    for line in (HERE / 'noise_lines.txt').read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        family, lang, tickers, stance, text = (p.strip() for p in line.split('|', 4))
        if family not in FAMILIES:
            raise ValueError(f'unknown noise family {family!r}')
        rows.append(dict(family=family, lang=lang, stance=stance, text=text,
                         tickers=[t for t in tickers.split(',') if t]))
    texts = [r['text'] for r in rows]
    if len(texts) != len(set(texts)):
        raise ValueError('noise_lines.txt repeats a line')
    return rows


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
    ('syn_cn', DAY1, '09:00', '美股盘前：三大股指期货小幅波动', '美股三大股指期货盘前小幅波动，投资者关注本周数据。',
     [], 'flows', 'neutral', '美股期货盘前小幅波动。'),
    ('syn_cn', DAY1, '22:00', '英伟达股价收涨 科技股整体平稳', '英伟达收涨，科技股整体走势平稳。', ['NVDA'], 'other',
     'bullish', '英伟达收涨，科技股平稳。'),
    ('syn_cn', DAY2, '10:30', '国际油价周三小幅上涨', '国际油价周三亚洲时段小幅上涨。', [], 'macro_data', 'neutral',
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
    ('syn_cn', DAY2, '18:30', '黄金价格创阶段新高', '受降息预期推动，国际金价创阶段新高。', [], 'macro_data', 'bullish',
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
    video_id='synVid0003c', channel=EN_CH, at=at(DAY1, '09:00'), no_transcript=True,
    title='Holiday retail check: Walmart and Costco into year end',
    description='Retail into the holidays: Walmart traffic, Costco renewals, margins and what we '
                'are watching next week.',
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
    """A time weighted to the US session (11:00-23:30 UTC) with some overnight posts."""
    if rng.random() < 0.85:
        minute = rng.randint(11 * 60, 23 * 60 + 30)
    else:
        minute = rng.randint(0, 11 * 60 - 1)
    return day + timedelta(minutes=minute)


def _window_ok(times: list[tuple[datetime, str]], when: datetime, handle: str) -> bool:
    """Fewer than ``BREAKING_MIN_AUTHORS`` distinct authors of one group inside any
    ``BREAKING_WINDOW_MIN``-minute window that contains ``when``."""
    window = timedelta(minutes=BREAKING_WINDOW_MIN)
    rows = sorted([*times, (when, handle)])
    for start, _ in rows:
        if start > when or when - start >= window:
            continue
        if len({h for t, h in rows if start <= t < start + window}) >= BREAKING_MIN_AUTHORS:
            return False
    return True


def _near_breaking(when: datetime, family: str) -> bool:
    """Keep macro-ish noise an hour away from the breaking burst."""
    return family in NEAR_BREAKING_FAMILIES and abs(when - at(DAY2, '13:31')) < timedelta(hours=1)


_ZH = re.compile(r'[一-鿿]')


def _noise_ann(row: dict, summary: str | None = None) -> dict:
    event, relevant, label = FAMILIES[row['family']]
    if summary is None:
        summary = (row['text'][:100] if row['lang'] == 'zh'
                   else f'{label}：{"、".join(row["tickers"])}' if row['tickers'] else label)
    return _ann(event, row['stance'], summary, list(row['tickers']), relevant=relevant,
                fact=row['stance'] == 'neutral')


# Distinct quote comments and replies (a reply names its parent's author first, as X shows it).
QUOTE_LINES = [
    ('en', 'Hard disagree, the setup looks the opposite to me.'),
    ('en', 'Saving this for the year-end review.'),
    ('en', 'Exactly what I flagged on Monday.'),
    ('en', 'Good thread, but the timeline is too optimistic.'),
    ('en', 'Would love to see the data behind this.'),
    ('zh', '这个观点有意思，但我持保留意见。'),
    ('en', 'Counterpoint: the same was said last December.'),
    ('zh', '收藏了，年底复盘再看。'),
    ('en', 'The comments under this are better than the post.'),
    ('en', 'This aged well already.'),
    ('zh', '说得对，我上周也提过类似的看法。'),
    ('en', 'Pinning this, the most useful take today.'),
    ('en', 'Not sure the market cares yet.'),
    ('zh', '数据呢？想看看原始来源。'),
    ('en', 'Bookmarking for the next time someone asks me about this.'),
    ('en', 'Respectfully, the chart says otherwise.'),
]
REPLY_LINES = {
    'en': ['what is your stop on this?', 'did you see the volume on that candle?', 'source for the numbers?',
           'how big is the position?', 'which expiry are you looking at?', 'is that pre or post market?',
           'agree on direction, not on timing', 'my broker shows a different print',
           'any thoughts on the competitors?', 'that matches what I saw in the channel checks',
           'how does this compare to last year?', 'what would change your mind?',
           'great call last week btw', 'is this already in the guidance?', 'what is the catalyst calendar?',
           'the weekly chart disagrees', 'are you hedged?', 'buyback math does not add up for me',
           'curious how you size these', 'management said the opposite on the call',
           'lol same', 'I bought too early, as usual', 'that is a lot of leverage',
           'how are you thinking about rates here?', 'nice write-up, thanks',
           'which data provider is that from?', 'this is why I stay diversified',
           'patience pays on this one', 'had the same experience last year',
           'can you share the screener settings?', 'how long is your holding period?',
           'the street is underestimating this', 'I think the street already knows'],
    'zh': ['止损设在哪里？', '成交量看了吗？', '数据出处是哪里？', '仓位多大？', '看哪个到期日的期权？',
           '方向认同，时间点不认同', '同行业其他公司怎么看？', '跟去年比怎么样？', '什么情况会让你改变看法？',
           '上周那次判断很准', '已经在指引里了吗？', '周线图不太支持', '有对冲吗？', '管理层电话会说法相反',
           '我又买早了', '杠杆有点高', '利率怎么看？', '写得好，谢谢分享', '持有周期多长？', '耐心持有就好'],
}


def build_noise(rng: random.Random) -> None:
    listed = LISTED[MAIN] + LISTED[NICHE]
    zh_posters = [h for h in listed if _ZH.search(AUTHOR[h][1])]
    en_posters = [h for h in listed if h not in zh_posters]
    outside = [a[0] for a in AUTHORS if a[4] is None]
    groups: dict[int, list[tuple[datetime, str]]] = {}
    rows = noise_lines()
    order = list(range(len(rows)))
    rng.shuffle(order)
    posts: list[dict] = []
    for rank, n in enumerate(order):
        row = rows[n]
        pool = zh_posters if row['lang'] == 'zh' else en_posters
        handle = pool[rng.randrange(len(pool))]
        if rank < 16:                              # the evening before day 1: no list is ever empty
            when = DAY0 + timedelta(hours=20, minutes=rng.randint(0, 239))
        else:
            for _ in range(100):
                day = DAY1 if (row['family'] in DAY1_ONLY or rng.random() < 0.5) else DAY2
                when = _active_minutes(rng, day)
                if not _near_breaking(when, row['family']):
                    break
        group = f'noise:{n:03d}'
        if rank % 17 == 5:                         # an outside account's post, seen via a retweet/quote
            handle = outside[rank % len(outside)]
        p = tw(when, handle, row['text'], row['lang'], row['tickers'], family=row['family'],
               ann=_noise_ann(row))
        p['group'] = group
        groups[group] = [(when, handle)]
        posts.append(p)

    def fits(group: str, when: datetime, handle: str) -> bool:
        return (DAY0 <= when < DAY3 and not _near_breaking(when, POSTS_BY_GROUP_FAMILY[group])
                and _window_ok(groups[group], when, handle))

    POSTS_BY_GROUP_FAMILY = {p['group']: p['family'] for p in posts}
    # every outside post gets a retweet or a quote from a listed account (else nobody sees it)
    q = 0
    for p in posts:
        if AUTHOR[p['handle']][4] is not None:
            continue
        for k in range(20):
            handle = listed[rng.randrange(len(listed))]
            when = p['at'] + timedelta(minutes=30 + 20 * k)
            if fits(p['group'], when, handle):
                break
        if q % 3 == 0:
            lang, text = QUOTE_LINES[q % len(QUOTE_LINES)]
            c = qt(when, handle, text, lang, p, family=p['family'],
                   ann=_ann('other', 'neutral', '转发评论：' + text[:40], [], relevant=False, fact=False))
        else:
            c = rt(when, handle, p)
        q += 1
        c['group'] = p['group']
        groups[p['group']].append((when, handle))
    # retweets of listed noise posts
    listed_posts = [p for p in posts if AUTHOR[p['handle']][4] is not None]
    for k in range(110):
        p = listed_posts[(k * 37) % len(listed_posts)]
        handle = listed[rng.randrange(len(listed))]
        when = p['at'] + timedelta(minutes=rng.randint(20, 360))
        if handle != p['handle'] and fits(p['group'], when, handle):
            c = rt(when, handle, p)
            c['group'] = p['group']
            groups[p['group']].append((when, handle))
    # quotes with a distinct comment
    for k in range(len(QUOTE_LINES)):
        p = listed_posts[(k * 53 + 11) % len(listed_posts)]
        handle = listed[rng.randrange(len(listed))]
        when = p['at'] + timedelta(minutes=rng.randint(30, 300))
        if handle != p['handle'] and fits(p['group'], when, handle):
            lang, text = QUOTE_LINES[k]
            c = qt(when, handle, text, lang, p, family=p['family'],
                   ann=_ann('other', 'mixed', '转发评论：' + text[:40], [], relevant=False, fact=False))
            c['group'] = p['group']
            groups[p['group']].append((when, handle))
    # replies: '@parent ' + a distinct line in the parent's language
    used = {'en': 0, 'zh': 0}
    for k in range(80):
        p = listed_posts[(k * 29 + 7) % len(listed_posts)]
        lang = p['lang']
        if used[lang] >= len(REPLY_LINES[lang]):
            continue
        pool = zh_posters if lang == 'zh' else en_posters
        handle = pool[rng.randrange(len(pool))]
        when = p['at'] + timedelta(minutes=rng.randint(10, 240))
        if handle == p['handle'] or not fits(p['group'], when, handle):
            continue
        text = f'@{p["handle"]} {REPLY_LINES[lang][used[lang]]}'
        used[lang] += 1
        c = tw(when, handle, text, lang, family=p['family'], reply_to=p,
               ann=_ann('other', 'neutral', '回复：' + text.split(' ', 1)[1][:40], [], relevant=False,
                        fact=False))
        c['group'] = p['group']
        groups[p['group']].append((when, handle))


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


def _user(handle: str, v2: bool = False) -> dict:
    """A user result: classic ``legacy`` layout, or the 2026-05+ layout (``legacy`` null, fields
    in core / avatar / relationship_counts / tweet_counts / profile_bio / verification)."""
    name, followers, verified = AUTHOR[handle][1], AUTHOR[handle][2], AUTHOR[handle][3]
    uid = USER_ID[handle]
    created = 'Mon Jan 04 12:00:00 +0000 2021'
    image = f'https://pbs.example.com/{handle}.jpg'
    if v2:
        return {'__typename': 'User', 'rest_id': uid, 'legacy': None, 'is_blue_verified': verified,
                'core': {'screen_name': handle, 'name': name, 'created_at': created},
                'avatar': {'image_url': image},
                'relationship_counts': {'followers': followers, 'following': 300},
                'tweet_counts': {'tweets': 5000, 'media_tweets': 0},
                'profile_bio': {'description': 'synthetic account'},
                'verification': {'verified': False}}
    return {'__typename': 'User', 'rest_id': uid, 'is_blue_verified': verified, 'legacy': {
        'id_str': uid, 'screen_name': handle, 'name': name, 'description': 'synthetic account',
        'created_at': created, 'followers_count': followers,
        'friends_count': 300, 'statuses_count': 5000, 'favourites_count': 100, 'listed_count': 10,
        'media_count': 0, 'location': '', 'verified': False, 'profile_image_url_https': image}}


_CASHTAG_TEXT = re.compile(r'(?<![A-Za-z0-9_$])\$([A-Za-z][A-Za-z0-9]{0,5})(?![A-Za-z0-9_])')


def _symbols(text: str) -> list[dict]:
    """``entities.symbols`` as X sends them: every ``$word`` in the text (crypto and code too)."""
    return [{'text': m.group(1), 'indices': [m.start(), m.end()]} for m in _CASHTAG_TEXT.finditer(text)]


def _tweet(p: dict, v2: bool = False) -> dict:
    fields = {'id_str': p['id'], 'created_at': _created(p['at']), 'full_text': p['text'],
              'lang': p['lang'], 'reply_count': 0, 'retweet_count': 0, 'favorite_count': 0,
              'quote_count': 0,
              'conversation_id_str': p['reply_to']['id'] if p['reply_to'] else p['id'],
              'user_id_str': USER_ID[p['handle']], 'entities': {'symbols': _symbols(p['text'])}}
    obj = {'__typename': 'Tweet', 'rest_id': p['id'],
           'core': {'user_results': {'result': _user(p['handle'], v2)}}}
    if p['reply_to']:
        fields['in_reply_to_status_id_str'] = p['reply_to']['id']
        fields['in_reply_to_screen_name'] = p['reply_to']['handle']
    if p['kind'] == 'retweet':
        fields['retweeted_status_result'] = {'result': _tweet(p['ref'], v2)}
    if p['kind'] == 'quote':
        fields['quoted_status_id_str'] = p['ref']['id']
        fields['is_quote_status'] = True
        fields['quoted_status_permalink'] = {
            'expanded': f'https://x.com/{p["ref"]["handle"]}/status/{p["ref"]["id"]}'}
        obj['quoted_status_result'] = {'result': _tweet(p['ref'], v2)}
    if v2:
        obj.update(fields)
        obj['legacy'] = None
    else:
        obj['legacy'] = fields
    return obj


def _page(posts: list[dict], bottom: str, v2: bool = False) -> dict:
    entries = [{'entryId': f'tweet-{p["id"]}', 'sortIndex': p['id'],
                'content': {'entryType': 'TimelineTimelineItem', 'itemContent': {
                    'itemType': 'TimelineTweet', 'tweet_results': {'result': _tweet(p, v2)}}}}
               for p in posts]
    entries.append({'entryId': f'cursor-bottom-{bottom}',
                    'content': {'entryType': 'TimelineTimelineCursor', 'cursorType': 'Bottom',
                                'value': bottom}})
    return {'data': {'list': {'tweets_timeline': {'timeline': {'instructions': [
        {'type': 'TimelineAddEntries', 'entries': entries}]}}}}}


# ---------------------------------------------------------------- RSS / Atom rendering

# pubDate zone per feed (the instant is the same; feeds write local offsets or GMT)
FEED_TZ = {'syn_flash': (0, '+0000'), 'syn_markets': (-5, '-0500'), 'syn_cn': (8, '+0800'),
           'syn_power': (0, 'GMT'), 'syn_aggr': (0, 'GMT')}


def _rfc822(dt: datetime, slug: str) -> str:
    hours, zone = FEED_TZ[slug]
    return (dt + timedelta(hours=hours)).strftime('%a, %d %b %Y %H:%M:%S ') + zone


def news_guid(n: dict) -> str:
    """Aggregator entries carry an opaque article token (Google News style); others their URL."""
    if FEEDS[n['feed']][5]:
        return 'CBMi' + hashlib.sha1(f'wp81-{n["slug"]}'.encode()).hexdigest()[:36]
    return news_link(n)


def news_link(n: dict) -> str:
    host = FEEDS[n['feed']][2]
    if FEEDS[n['feed']][5]:
        return f'https://{host}/rss/articles/{news_guid(n)}?oc=5'
    return f'https://{host}/{n["at"]:%Y/%m/%d}/{n["slug"]}'


def news_item_id(n: dict) -> str:
    return 'rss:' + hashlib.sha1(news_guid(n).encode()).hexdigest()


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
            out.append(f'<guid isPermaLink="false">{news_guid(n)}</guid>')
            out.append(f'<pubDate>{_rfc822(n["at"], slug)}</pubDate>')
            desc = (f'<a href="{link}" target="_blank">{escape(title)}</a>&nbsp;&nbsp;'
                    f'<font color="#6f6f6f">{escape(pub)}</font>')
            out.append(f'<description>{escape(desc)}</description>')
            out.append(f'<source url="{href}">{escape(pub)}</source>')
        else:
            out.append(f'<title>{escape(title)}</title>')
            out.append(f'<link>{escape(link)}</link>')
            out.append(f'<guid isPermaLink="true">{escape(link)}</guid>')
            out.append(f'<pubDate>{_rfc822(n["at"], slug)}</pubDate>')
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
    times = [DAY1 + timedelta(hours=2 * k) for k in range(25)] + \
        [at(DAY2, '13:35'), at(DAY2, '13:39'), at(DAY2, '13:45')]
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


CALL_DAY_SHOCK = 0.045        # look-ahead trap: the call date's own move (see price_expectations)


def _excess_drift(basket: str, d: date) -> float:
    """Daily excess drift over SPY by date (the planted price story)."""
    if d == DAY2.date():
        return CALL_DAY_SHOCK if basket == 'ai_nuclear' else -CALL_DAY_SHOCK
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


# ``ticker`` rows in the production field layout. Names as that collection stores them (cut at 31
# characters, e.g. CEG); sector / industry labels written by hand, not copied from production.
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
    for r, (rid, rt_at) in enumerate(rounds()):
        entry = {'id': rid, 'at': iso(rt_at), 'x': {}, 'rss': {}, 'youtube': {}}
        for lid, tl in timelines.items():
            visible = [p for p in tl if p['at'] <= rt_at]
            new = [p for p in visible if prev is None or p['at'] > prev]
            old = [p for p in visible if p not in new][:OVERLAP]
            pages = [new[i:i + PAGE_SIZE] for i in range(0, len(new), PAGE_SIZE)]
            layout = {'v2': lid == MAIN and r % 3 == 1, 'overlap': 'none'}
            if old:
                if pages and r % 2 == 0 and len(pages[-1]) + len(old) <= PAGE_SIZE:
                    pages[-1] = pages[-1] + old           # new and seen tweets on one page
                    layout['overlap'] = 'mixed'
                else:
                    pages.append(old)
                    layout['overlap'] = 'separate'
            rendered = [_page(pg, f'{lid}-{rid}-{k}', layout['v2']) for k, pg in enumerate(pages)]
            path = f'x/{lid}/{rid}.json'
            _dump(out / path, {'list_id': lid, 'round': rid, 'layout': layout, 'pages': rendered},
                  compact=True)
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
    transcripts = {}
    for v in VIDEOS:
        transcripts[v['video_id']] = {
            'language_code': v['transcript_lang'], 'is_generated': v['generated'],
            'available_from': iso(v['transcript_from']) if v.get('transcript_from') else None,
            'snippets': None if v.get('no_transcript') else
            [{'text': s, 'start': 6.0 * i, 'duration': 6.0} for i, s in enumerate(v['snippets'])]}
    _dump(out / 'youtube/transcripts.json', transcripts)
    _dump(out / 'manifest.json', {
        'about': 'Ingest replay plan: for each round, the raw body each fake transport returns. '
                 'X: GraphQL ListLatestTweetsTimeline pages (list_timeline_raw yields them in order; '
                 'layout.v2 = tweets and users in the 2026-05+ legacy=null shape, layout.overlap = '
                 'already-seen tweets on their own last page or mixed onto the last new page). '
                 'RSS: the feed body for the source url. YouTube: the channel feed body; transcripts '
                 'in youtube/transcripts.json. Freeze the clock (intel.contracts.utcnow and the '
                 'youtube round now) at the round time.',
        'notes': {
            'x_stale': 'Rounds are up to 2 h apart, more than health.stale_minutes.x (30 min): '
                       'replaying them as they are would mark X stale between rounds. Acceptance '
                       'line 10 (X down 31 min -> one alert, back -> one recovery) needs finer '
                       'simulated steps around a round, e.g. re-serve the previous round every few '
                       'minutes.',
            'youtube': 'transcripts.json: available_from = first time youtube-transcript-api returns '
                       'the transcript (NoTranscriptFound before); snippets null = never (the API '
                       'and the yt-dlp fallback both find nothing; the video becomes no_transcript '
                       'after youtube.min_attempts attempts and youtube.give_up_hours). Expected '
                       'states per round: key.json youtube.',
            'breaking_rounds': 'r-rounds at Day 2 13:35 and 13:39 fall inside the breaking burst '
                               '(13:31-13:40): the rule sees 2, then 4, then all 5 X authors.',
        },
        'clock': {'first': manifest_rounds[0]['at'], 'last': manifest_rounds[-1]['at']},
        'rounds': manifest_rounds, 'transcripts': 'youtube/transcripts.json',
        'sources': 'sources.json', 'bars': 'market/ticker_daily_info.jsonl',
        'tickers': 'market/ticker.json',
        'universe': '../wp2.2/universe_snapshot.json (seed the ticker collection with it plus '
                    'market/ticker.json; link_items needs >= 500 symbols)',
        'llm': 'llm.json', 'llm_slots': 'llm_slots.json', 'key': 'key.json'})

    # ---- market data
    _dump(out / 'market/ticker.json', ticker_rows())
    (out / 'market/ticker_daily_info.jsonl').write_text(
        ''.join(json.dumps(d, separators=(',', ':')) + '\n' for d in bars), encoding='utf-8')

    # ---- key + llm
    items: dict[str, dict] = {}
    annotate: dict[str, dict] = {}

    def add(item_id, **fields):
        if item_id not in items:
            items[item_id] = fields

    for p in sorted(POSTS, key=lambda p: int(p['id'])):
        handle_list = AUTHOR[p['handle']][4]
        add(f'x:{p["id"]}', kind='tweet', author=p['handle'], published_at=iso(p['at']),
            lang=p['lang'], role=p['kind'] if handle_list else 'original', story=p['story'],
            theme=STORIES[p['story']]['theme'] if p['story'] else None, family=p['family'],
            group=p['story'] or p.get('group'), tickers=sorted(set(p['tickers'])),
            tickers_llm=sorted(set(p['llm'])), source_kind='x', list=handle_list,
            ref=f'x:{p["ref"]["id"]}' if p['ref'] else None,
            reply_to=f'x:{p["reply_to"]["id"]}' if p['reply_to'] else None)
        annotate[f'x:{p["id"]}'] = annotation(p['ann'], p['lang'], p['llm'])
    for n in sorted(NEWS, key=lambda n: (n['at'], n['slug'])):
        if n['excluded']:
            continue
        iid = news_item_id(n)
        host = (AGGR_PUBLISHER[1].removeprefix('https://www.') if FEEDS[n['feed']][5]
                else FEEDS[n['feed']][2])
        add(iid, kind='news', author=host, published_at=iso(n['at']), lang=n['lang'], role='news',
            story=n['story'], theme=STORIES[n['story']]['theme'] if n['story'] else None,
            family=n['family'], group=n['story'] or f'news:{n["slug"]}',
            tickers=sorted(set(n['tickers'])), tickers_llm=sorted(set(n['llm'])),
            source_kind='rss', feed=f'rss:{n["feed"]}', flash=FEEDS[n['feed']][4], title=n['title'])
        annotate[iid] = annotation(n['ann'], n['lang'], n['llm'])
    youtube_states = {}
    round_list = rounds()
    for v in VIDEOS:
        iid = f'yt:{v["video_id"]}'
        ann_lang = v['transcript_lang'].split('-')[0]
        add(iid, kind='video', author=CHANNELS[v['channel']][0], published_at=iso(v['at']),
            lang='' if v.get('no_transcript') else ann_lang, ann_lang=ann_lang, role='video',
            story=v['story'], theme=STORIES[v['story']]['theme'] if v['story'] else None,
            family=v.get('family'), group=v['story'] or f'video:{v["video_id"]}',
            tickers=sorted(set(v['tickers'])), tickers_llm=sorted(set(v['llm'])),
            source_kind='youtube', channel=f'yt:{v["channel"]}')
        annotate[iid] = annotation(v['ann'], ann_lang, v['llm'])
        youtube_states[v['video_id']] = _video_states(v, round_list)

    stories_out = {}
    for ref, st in STORIES.items():
        members = [iid for iid, it in items.items() if it['story'] == ref]
        stories_out[ref] = {'title': st['title'], 'theme': st['theme'], 'breaking': st['breaking'],
                            'event_type': st['event_type'], 'items': members,
                            'authors': sorted({items[i]['author'] for i in members}),
                            'first_seen': min(items[i]['published_at'] for i in members),
                            'source_kinds': sorted({items[i]['source_kind'] for i in members})}
    brk = [iid for iid in stories_out['brk_fed_cut']['items'] if items[iid]['role'] in ('post', 'news')]
    burst = sorted((items[i]['published_at'], items[i]['author'], i) for i in brk
                   if at(DAY2, '13:30') <= datetime.fromisoformat(items[i]['published_at'])
                   <= at(DAY2, '13:41'))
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
    excluded = [{'feed': f'rss:{f}', 'title': t, 'published_at': iso(at(d, h)),
                 'why': 'one printable-ASCII token: NewsCfg.exclude_title_patterns'}
                for f, d, h, t in EXCLUDED_NEWS]
    prior = {'unit': 'distinct authors per day (all source kinds) mentioning the theme',
             'about': 'Synthetic history for the 30 days before day1, for seeding a baseline '
                      '(glp1: its seeded theme; ai_nuclear: background noise before discovery).'}
    glp1_day1 = themes_out['glp1']['by_day']['day1']['authors']
    for ref in THEMES:
        series = []
        for k in range(30, 0, -1):
            d = DAY1 - timedelta(days=k)
            if ref == 'ai_nuclear':
                count = (0, 1, 1, 2, 1)[k % 5]                        # about one a day
            else:                                                   # high plateau, <= day 1
                count = round(glp1_day1 * (0.6 + 0.4 * (30 - k) / 29) - (k % 3))
            series.append({'date': f'{d:%Y-%m-%d}', 'authors': count})
        prior[ref] = series
    cursors = {lid: str(max(int(p['id']) for p in tl)) for lid, tl in timelines.items()}
    key = {
        'about': 'Answer key of the WP8.1 synthetic corpus. All handles, list ids, channel ids and '
                 'events are invented; only public US symbols and company names are real. tickers = '
                 'what intel.process.tickers must link (cashtag, bare symbol or company name) on the '
                 'WP2.2 universe snapshot + market/ticker.json; tickers_llm = the ticker hints of the '
                 'recorded annotation (may add symbols the linker cannot see, e.g. Chinese names, or '
                 'symbols outside the universe such as NVO that validation must drop). group = the '
                 'planted story, or the noise post a retweet / quote / reply belongs to.',
        'days': {'day1': f'{DAY1:%Y-%m-%d}', 'day2': f'{DAY2:%Y-%m-%d}'},
        'universe_extra': [r['ticker'] for r in ticker_rows()],
        'not_in_universe': ['NVO', 'TSM', 'BABA', 'JD', 'BIDU', 'NIO', 'XPEV', 'SPY', 'TLT', 'SOL',
                            'ETH'],
        'crypto_collisions_in_universe': ['SUI', 'SEI', 'LTC'],
        'x_final_cursors': {f'xlist:{lid}': c for lid, c in cursors.items()},
        'youtube': youtube_states,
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
        'seed_themes': seed_themes(),
        'search': SEARCH_EXPECTATIONS,
        'price_expectations': price_expectations(bars),
        'prior_attention': prior,
        'excluded_news': excluded,
        'items': items,
    }
    _dump(out / 'key.json', key)
    _dump(out / 'llm.json', {'annotate': annotate, 'generate': {}})
    _dump(out / 'llm_slots.json', llm_slots(flash_routine, title_of))


# ---------------------------------------------------------------- key helpers

def _video_states(v: dict, round_list: list[tuple[str, datetime]]) -> dict:
    """When the YouTube collector (defaults: min_attempts 3, give_up_hours 24) finalises ``v``."""
    attempts = 0
    for rid, when in round_list:
        if when < v['at']:
            continue
        attempts += 1
        if v.get('no_transcript'):
            if attempts >= 3 and when - v['at'] >= timedelta(hours=24):
                return {'status': 'no_transcript', 'first_round': rid, 'attempts': attempts}
        elif when >= (v.get('transcript_from') or v['at']):
            return {'status': 'transcribed', 'first_round': rid, 'attempts': attempts}
    return {'status': 'pending', 'first_round': None, 'attempts': attempts}


GLP1_THEME_ID = 'th_' + hashlib.sha1(b'wp81-seed-glp1').hexdigest()[:12]


def seed_themes() -> dict:
    """Themes that exist before day 1 (seed them, then run assignment): the fading theme must be
    assigned to an old crowded theme, not discovered as a new nascent one."""
    th = THEMES['glp1']
    first_seen = DAY1 - timedelta(days=75)
    return {'glp1': {
        'theme': {'theme_id': GLP1_THEME_ID, 'name_zh': th['name_zh'], 'name_en': th['name_en'],
                  'description': 'Obesity / GLP-1 drug makers and sellers; long-running, crowded.',
                  'keywords': th['keywords'],
                  'basket': [{'symbol': s, 'weight': 0.2} for s in th['basket']],
                  'stage': 'crowded', 'status': 'active', 'first_seen': iso(first_seen),
                  'last_active': iso(DAY1 - timedelta(hours=2)), 'merged_into': None,
                  'reactivated_at': None, 'split_candidate': False, 'lineage': []},
        'seed_texts': [
            'Eli Lilly obesity drug sales keep beating; GLP-1 weight-loss demand is far above supply.',
            'GLP-1 weight-loss drugs are the most crowded long among fund managers.',
            'Viking Therapeutics obesity data fuels takeover speculation across GLP-1 names.',
            'Hims & Hers Health adds GLP-1 weight-loss subscriptions as telehealth demand grows.',
            'Amgen and Madrigal rally with the GLP-1 obesity drug trade.',
            '礼来减肥药销售继续超预期，GLP-1赛道是最拥挤的交易之一。',
            '减肥药概念股持续走强，Viking 和 Hims & Hers 跟涨。',
        ],
        'expected': 'day-1 and day-2 glp1 stories are assigned to this theme (no new GLP-1 theme is '
                    'discovered); stage crowded -> fading; one fade call on day 2.',
    }}


SEARCH_EXPECTATIONS = [
    {'q': 'orforglipron', 'story': 'fs1_lilly_oral', 'theme': 'glp1'},
    {'q': 'Oklo PPA', 'story': 'rs1_oklo_ppa', 'theme': 'ai_nuclear'},
    {'q': 'HALEU', 'story': 'rs3_centrus_haleu', 'theme': 'ai_nuclear'},
    {'q': 'Wegovy price cut', 'story': 'fs6_novo_price_cut', 'theme': 'glp1'},
    {'q': '紧急降息', 'story': 'brk_fed_cut', 'theme': None},
    {'q': '核电 数据中心', 'story': None, 'theme': 'ai_nuclear'},
    {'ticker': 'OKLO', 'theme': 'ai_nuclear'},
    {'ticker': 'HIMS', 'theme': 'glp1'},
]


def _closes(bars: list[dict]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for d in bars:
        out.setdefault(d['ticker'], {})[d['trade_date'][:10].replace(',', '')] = d['close']
    return out


def price_expectations(bars: list[dict]) -> dict:
    """Signs at the call date (day 2) and exact forward excess returns (equal weights, as the
    0.2-weight baskets give) from the call-date close; ``with_call_day`` is what a grader that
    wrongly starts at the previous close (look-ahead into the call day) would get."""
    closes = _closes(bars)
    days = [f'{d:%Y%m%d}' for d in sessions()]
    t0 = days.index(f'{DAY2:%Y%m%d}')

    def excess(basket, start, end):
        ret = sum(closes[s][days[end]] / closes[s][days[start]] - 1 for s in basket) / len(basket)
        return round(ret - (closes['SPY'][days[end]] / closes['SPY'][days[start]] - 1), 6)

    out = {'as_of': days[t0], 'call_day_trap': 'the call date itself has a +/-4.5% excess move '
           '(rising up, fading down); grading must start at its close'}
    for ref, th in THEMES.items():
        sign = '>0' if th['direction'] == 'rise' else '<0'
        out[ref] = {'rs_spy_5d': sign, 'rs_change': sign,
                    **{f'forward_excess_{h}d': excess(th['basket'], t0, t0 + h) for h in (5, 20)},
                    **{f'with_call_day_{h}d': excess(th['basket'], t0 - 1, t0 + h) for h in (5, 20)},
                    'end_dates': {f'{h}d': days[t0 + h] for h in (5, 20)}}
    return out


def llm_slots(flash_routine: list[str], title_of: dict[str, str]) -> dict:
    """Intended outputs for every LLM purpose besides annotation. Output field names follow the
    obvious schema; adapt them once WP3.2 / WP4.2 / WP5 / WP7 define the real schemas, then move
    the entries into llm.json "generate". Matches are distinctive substrings of item text."""
    return {
        'about': llm_slots.__doc__.replace('\n    ', ' '),
        'breaking_confirm': [
            {'story': 'brk_fed_cut', 'match': 'unscheduled',
             'output': {'new_event': True, 'market_relevant': True,
                        'reason': '非例行会议紧急降息50基点，首次报道，影响全市场。'}},
            *({'item': iid, 'match': title_of[iid][:30],
               'output': {'new_event': False, 'market_relevant': False,
                          'reason': '例行数据或常规公告，不是突发事件。'}} for iid in flash_routine),
            {'default': True, 'match': '', 'output': {'new_event': False, 'market_relevant': False,
                                                      'reason': '默认：非突发。'}},
        ],
        'theme_name': [
            {'theme': 'ai_nuclear', 'match': 'HALEU', 'output': {
                'name_zh': THEMES['ai_nuclear']['name_zh'], 'name_en': THEMES['ai_nuclear']['name_en'],
                'description': 'AI 数据中心对稳定电力的需求推动核电、小型堆和浓缩铀公司重估。',
                'market_relevant': True, 'duplicate_of': None}},
            {'theme': 'glp1', 'case': 'duplicate check: a GLP-1 cluster must map to the seeded theme',
             'match': 'orforglipron', 'output': {
                 'name_zh': THEMES['glp1']['name_zh'], 'name_en': THEMES['glp1']['name_en'],
                 'description': 'GLP-1 减肥药相关公司。', 'market_relevant': True,
                 'duplicate_of': GLP1_THEME_ID}},
            {'default': True, 'match': '', 'output': {
                'name_zh': '杂项', 'name_en': 'Miscellaneous', 'description': '无明确主题。',
                'market_relevant': False, 'duplicate_of': None}},
        ],
        # WP4.1 ambiguous-band assignment (ThemeJudgeOut: verdicts [{story, theme_id|null, reason}]).
        # Story ids are only known at replay time, so the corpus records the no-decision default;
        # WP8.2 adds matched entries once it knows the ids.
        'theme_assign': [
            {'default': True, 'match': '', 'output': {'verdicts': []}},
        ],
        'theme_judge': [
            {'theme': 'ai_nuclear', 'match': 'Oklo PPA', 'output': {
                'stage': 'emerging', 'direction': 'rise',
                'reason': '从小众账户扩散到主流媒体和视频，篮子相对强弱刚转正。'}},
            {'theme': 'glp1', 'match': 'Wegovy', 'output': {
                'stage': 'fading', 'direction': 'fade',
                'reason': '情绪一边倒后关注度回落，价格战出现，篮子相对强弱转弱。'}},
            {'default': True, 'match': '', 'output': {'stage': None, 'direction': None,
                                                      'reason': '证据不足。'}},
        ],
        'brief': [
            {'kind': 'pre_market', 'match': '盘前', 'output': {
                'summary_zh': '盘前要点：AI 数据中心核电主题升温；GLP-1 减肥药主题出现降温迹象。'}},
            {'kind': 'close', 'match': '收盘', 'output': {
                'summary_zh': '收盘要点：美联储紧急降息50基点；核电篮子相对强弱转正；GLP-1 篮子走弱。'}},
            {'default': True, 'match': '', 'output': {'summary_zh': '今日无重要变化。'}},
        ],
        'video_summary': [
            {'video_id': 'synVid0002b', 'match': '核电是不是新的AI交易', 'output': {
                'summary_zh': '视频认为AI数据中心缺电推动核电股重估，点评Oklo购电协议、星座能源大单、'
                              'NuScale审批加速和Centrus燃料合同，并提示估值与工期风险。'}},
            {'video_id': 'synVid0001a', 'match': 'trade of the decade', 'output': {
                'summary_zh': '视频极度看多GLP-1减肥药股，承认是最拥挤交易但主张继续加仓。'}},
            {'default': True, 'match': '', 'output': {'summary_zh': '视频内容与市场关系不大。'}},
        ],
    }


def main(argv: list[str]) -> None:
    out = Path(argv[1]).resolve() if len(argv) > 1 else HERE
    generate(out)


if __name__ == '__main__':
    main(sys.argv)
