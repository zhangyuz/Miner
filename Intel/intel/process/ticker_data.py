"""Curated data for the ticker linker (WP2.2). Edit here; the dictionary hash includes this file's
lists, so a change rebuilds the snapshot. Every symbol is validated against the universe at build time,
so entries for symbols that are not listed are ignored.

Curation (2026-12-13) started from the production ``ticker`` universe (3,497 rows): aliases that are
English dictionary words (``/usr/share/dict/words``) or common names (``propernames``) were reviewed by
hand. See ``python -m intel.process.tickers audit`` for re-checking after the universe changes.

Lists (aliases and phrases are case-insensitive):

- ``NAME_STOPLIST``: aliases that match only as cashtags / bare symbols, never as a name: in market
  text they mostly mean something else. Generic headline phrases were added by the 2026-12-13 review;
  their longer legal names still match.
- ``BLOCK_PHRASES``: phrases that contain an alias or symbol but are not the company. A phrase hit
  that starts earlier, or starts at the same place and is longer, suppresses the alias hit. Kept for
  names whose company sense dominates otherwise (Meta, Oracle, Amazon, Zoom, Arm, Lucid, Ford). The
  Chinese ones are common words straddling a name (提高通胀, 中美光伏, 欧美银行, 美国银行业, 西部数据中心,
  反思科技, 带着礼来).
- ``ZH_GUARDED``: Chinese names that are also everyday words (苹果 = apple, 应用材料 = applied
  materials): they count only with one of ``ZH_STOCK_CUES`` within ``TickerCfg.zh_cue_window``
  characters, or the symbol in the text.
- ``SYMBOL_STOPLIST``: upper-case symbols that are ordinary words or acronyms when written without
  ``$`` (bare match skipped; cashtags still count): dictionary words among listed symbols, minus those
  whose ticker sense dominates in market text (META, COIN, HOOD, SNOW, PATH, DELL, PLUG, SHOP, ...),
  plus acronyms.
- ``OTHER_EXCHANGES`` / ``OTHER_COUNTRIES``: what marks a cashtag as a listing outside the US (``$SHOP.TSX``,
  ``$SHOP:CA``).
- ``CRYPTO_COLLISIONS``: listed symbols that are also crypto tokens: their cashtags / bare symbols are
  dropped in crypto text (a ``CRYPTO_TAGS`` cashtag, or a ``CRYPTO_WORDS`` word).
- ``ALIASES``: ``alias = SYMBOL`` common names the ticker collection does not carry; they override
  derived aliases.
- ``PREFERRED``: for several symbols of one company (share classes; names also renamed tickers), the
  one to report. Only entries known to be right; other groups take the shortest symbol, then
  alphabetical.
- ``ZH_NAMES``: ``Chinese name = SYMBOL`` for the most-discussed US stocks in Chinese market media
  (2026-12).
"""
from __future__ import annotations


def _lines(block: str) -> list[str]:
    """Non-empty lines without ``#`` comments; several entries per line are separated by `` | ``."""
    out = []
    for line in block.splitlines():
        line = line.split('#', 1)[0].strip()
        out.extend(part.strip() for part in line.split(' | ') if part.strip())
    return out


def _pairs(block: str) -> dict[str, str]:
    """``alias = SYMBOL`` lines."""
    out = {}
    for entry in _lines(block):
        alias, symbol = (s.strip() for s in entry.split('=', 1))
        out[alias] = symbol
    return out


_HEADLINE_WORDS = '''
Target | Visa | Block | Gap | Match | Bullish | Progressive | Southern | Mosaic | Strategy
Advantage | Affirm | Align | Applied | Array | Ascent | Assembly | Atlantic | Aura | Ball | Banner
Beam | Berry | Beta | Beyond | Blend | Booking | Box | Cadre | Carrier | Castle | Catalyst | Century
Chart | Charter | City | Climb | Coherent | Compass | Connect | Context | Core | Crane | Crescent
Crown | Deluxe | Design | Designer | Dine | Distribution | Driven | Eastern | Elastic | Element
Emerald | Employers | Enact | Equitable | Establishment | Exact | Exponent | Extreme | Fate | Figure
First | Flex | Forge | Forward | Fossil | Freedom | Frontier | General | Golden | Happen | Harmonic
Harmony | Honest | Hub | Innovative | Innovate | Insight | Inspired | Integer | Interface | Joint
Lattice | Liberty | Lifetime | Lineage | Lumen | Maze | Mercury | Meridian | Minerals | Mobility
Navigator | Neutron | News | Northern | Optimum | Ouster | Outdoor | Outlook | Pattern | People
Perimeter | Perspective | Pool | Popular | Porch | Post | Power | Precision | Prelude | Premier
Priority | Progress | Proto | Pulse | Rapport | Reformation | Relay | Reliance | Repay | Reservoir
Restaurant | Revolve | Rhythm | Ribbon | Riot | Rocket | Rocky | Root | Royalty | Rush | Sage
Scribe | Serve | Service | Sight | Silicon | Solid | Sonic | Spectrum | Sphere | Spire | Spruce
Star | Stem | Stoke | Stride | Strive | Summit | Super | Tactile | Tango | Tenable | Tetra | Toast
Trinity | Triumph | Twist | United | Unity | Universal | Upstart | Verve | Viking | Voyager | Weave
Titan | Everest | Orion | Odyssey | Helios | Kronos | Primo | Cactus | Gibraltar | Thor | Credo
Accel | Actuate | Bancorp | American | Waters | Fermi | Gray | Lexicon | Mesa | Pliant | Fulcrum
Collegium | Aardvark | Accelerant | Actinium | Acuity | Acumen | Alight | Amplitude | Apogee
Arbutus | Arrowhead | Avidity | Cogent | Edgewise | Enliven | Ensign | Escalade | Fennec | Flutter
Griffon | Gyre | Harrow | Heron | Hyperfine | Ichor | Immersion | Ironwood | Kestrel | Lyra
Penguin | Hippo | Protagonist | Radian | Regulus | Scholastic | Seaboard | Tarsus | Versant
Viridian | Whitestone | Zeta | Zebra | Xenon | Werewolf | Cantaloupe | Caribou | indie | frontdoor
Sable | Jade | Jazz | Pennant | Scholar Rock | Turning Point | Public Policy | Space Exploration
'''
_PEOPLE_AND_PLACES_INCLUDING_FED_OFFICIALS = '''
Trump | Williams | Powell | Cooper | Lincoln | Hudson | Edison | Rogers | Kirby | Hawkins | Myers
Friedman | Crawford | Matthews | Marcus | Graham | Patrick | Miller | Lee | Dave | Dana | Eve
Jasper | Vera | Tyler | Werner | Woodward | Lindsay | Cabot | Huntsman | Hillman | Hilltop
Southland | Seaport | Dover | Lakeland | Alamo | Hayward | Brunswick | Calumet | Harvard | Miami
Oxford | Albany | Janus | Kodiak | Jacobs | Parsons | Penske | Mueller | Bentley | Carpenter
Ennis | Shattuck | Sinclair | Westwood | Silvia | Trevi | Kemper | Ferguson | Bandwidth
'''
_INDEXES_EXCHANGES_DATA_PROVIDERS_MARKET_TERMS = '''
Dow | Nasdaq | S&P | CME | MSCI | SPX | Cboe | CRISPR | 3D | PDF | NOV | RTX | TKO | IBEX | BILL
BARK | CARGO | ANI | APA | NI | ON | On | PAR | PROG | REV | SAB | TAT | Tron | Constellation
'''
_GENERIC_HEADLINE_PHRASES = '''
Financial Institutions | Critical Metals | Public Service | Oil States | Community Health
Power Solutions | Information Services | Diversified Energy | Citizens | Travelers | Diodes
Global Payments | Green Dot | Group 1 | Service Corporation | People Incorporated
'''
_MEDIA_BRANDS_AND_TECH_TERMS_MOSTLY_NOT_THE_COMPANY = '''
Fox | Fox News | APi | GRAIL | New York Times
'''
_WORDS_NAMING_A_BETTER_KNOWN_COMPANY = '''
Pacific | Quantum | Paramount | Superior | Noble | Via | Vertex | Geo | Buckle
'''
_COMMON_WORD_PHRASES = '''
First Bank | First Capital | First Community | First Financial | First National | National Bank
National Research | Independent Bank | Metropolitan Bank | Preferred Bank | Regional Management
Value Line | Ready Capital | Wave Life | Achieve Life | Life Time | One Stop | Shoe Station
Strategic Education | Global Industrial | Global Medical | Industrial Logistics | Commercial Vehicle
Real Brokerage | Bank First | Mind Medicine | Matrix Service | Energy Recovery | Black Diamond
City Office | International Business | Grid Dynamics | Mobile Infrastructure | Advanced Energy
'''
NAME_STOPLIST = frozenset(a.lower() for a in _lines(
    _HEADLINE_WORDS + _PEOPLE_AND_PLACES_INCLUDING_FED_OFFICIALS
    + _INDEXES_EXCHANGES_DATA_PROVIDERS_MARKET_TERMS + _GENERIC_HEADLINE_PHRASES
    + _MEDIA_BRANDS_AND_TECH_TERMS_MOSTLY_NOT_THE_COMPANY + _WORDS_NAMING_A_BETTER_KNOWN_COMPANY
    + _COMMON_WORD_PHRASES))

_PHRASES_THAT_ARE_NOT_THE_COMPANY = '''
Oracle of Omaha | Meta-analysis | Meta analysis | Meta-analyses | Phase III | World War III
Super Group stage | Henry Ford | Gerald Ford | Harrison Ford | Tom Ford | Mr Ford | Mr. Ford
Ford Foundation | Amazon rainforest | Amazon River | Amazon basin | Amazon jungle | Zoom in
Zoom out | Zoom into | Lucid dream | Lucid dreams | Lucid dreaming | Arm wrestling | Arm's length
Arm in arm | Best Buy now | Five Below zero | Dell'Oro | Expand Energy Production | Chewy toy
Workday morning | Colgate University
'''
_ZH_WORDS_STRADDLING_A_NAME = '''
提高通 | 美光伏 | 欧美银 | 美国银行业 | 西部数据中心 | 反思科 | 带着礼来
'''
BLOCK_PHRASES = frozenset(_lines(_PHRASES_THAT_ARE_NOT_THE_COMPANY + _ZH_WORDS_STRADDLING_A_NAME))

ZH_GUARDED = frozenset(_lines('美银 | 高通 | 美光 | 苹果 | 应用材料'))
ZH_STOCK_CUES = tuple(_lines('股 | 公司 | 财报 | 市值 | 营收 | 盘前 | 盘后 | 美股 | 目标价 | % | $'))

_DICTIONARY_WORD_SYMBOLS = '''
ACH | ACRE | ACT | ACTU | AES | AGEN | AGIO | AGO | AIR | AIT | ALCO | ALE | ALEC | ALIT | ALK | ALL
ALLY | ALMS | ALT | ALTO | AME | AMP | AMT | ANGO | APA | ARE | ARX | ATOM | AURA | AVA | AVO
BAH | BAM | BANC | BAND | BARK | BASE | BEAM | BEN | BETA | BILL | BOLD | BOOM | BOOT | BOW | BULL
BUR | BYON | CABA | CADE | CAG | CAL | CALM | CAMP | CAR | CARE | CARL | CARR | CASH | CASK | CASS
CENT | CHE | CHEF | COCO | COLD | COLL | CON | COO | COOK | COOP | COP | COR | CRUS | CUBE | CUBI
CURB | DAN | DAR | DAWN | DAY | DERM | DIBS | DIN | DOC | DOLE | DORM | DOW | DRUG | EAT | ECHO
EDIT | ELS | EME | ENS | ESCA | ESS | EVER | EYE | FANG | FARO | FAST | FATE | FET | FIG | FIP
FIX | FIZZ | FLOC | FLY | FOLD | FOR | FORM | FOUR | FOX | FUN | GALT | GAMB | GAP | GEN | GEO
GLUE | GOGO | GOLD | GOLF | GOOD | GYRE | HAIN | HALO | HAWK | HEI | HELE | HOG | HONE | HOPE
HOWL | HUCK | HUM | HURA | HUT | IBEX | ICE | INN | IRON | ISBA | JACK | JAZZ | JOE | KAI | KEEL
KEX | KEY | KIND | KOP | KOS | LAB | LAD | LAKE | LAND | LARK | LAUR | LAW | LEA | LEE | LEG | LEU
LIME | LIN | LINE | LION | LITE | LOB | LOCO | LOPE | LOVE | LOW | LUNG | LYRA | MAC | MAN | MANE
MAR | MAS | MASS | MAT | MAZE | MET | MHO | MIR | MITT | MORN | MUX | NAT | NATR | NAUT | NEE | NEO
NEON | NET | NEWT | NEXT | NOG | NOTE | NOVA | NOW | ODD | OII | OMER | OPAL | OPEN | ORA | ORC
OUST | OUT | OWL | PACK | PAL | PALI | PAR | PARA | PARR | PAX | PAY | PEG | PEN | PINE | PLAY
PLOW | PLUS | POOL | POST | PRIM | PRO | PROP | PUMP | PURR | QUAD | QUIT | RAIL | RAMP | RAPT
RARE | REAL | REF | REG | RELY | RENT | REX | RICK | RIG | ROAD | ROCK | ROG | ROOT | RUM | RUN
SAFE | SAFT | SAGE | SAH | SAIL | SAM | SEAT | SEE | SEG | SERA | SHIM | SHO | SHOE | SHOO | SIG
SION | SITE | SKIL | SKIN | SKY | SLAB | SMA | SOC | SON | SPOT | SPRY | SRI | STAG | STEM | STEP
STIM | STRA | STUB | SWIM | SYRE | TALK | TAP | TARA | TARS | TEAD | TEAM | TECH | TERN | THO | TIC
TILE | TOI | TOL | TOWN | TREE | TRI | TRIP | TRON | TRUE | TUSK | TWIN | TWO | UNIT | VELO | VERA
VERI | VIA | WAB | WASH | WAT | WATT | WAY | WELL | WEN | WEST | WOLF | WOOF | WOW | YOU | ZIP | ZYME
'''
_MARKET_MACRO_TECH_AND_CHAT_ACRONYMS = '''
CEO | CFO | CTO | IPO | ETF | GDP | CPI | PPI | PCE | FOMC | FED | SEC | FDA | FTC | DOJ | DOE
EPA | IRS | USA | USD | EUR | GBP | JPY | CNY | ATH | EPS | ROI | ROE | YOY | QOQ | EBIT | LLM | GPU
CPU | TPU | HBM | DRAM | NAND | SSD | PCB | EDA | LED | OLED | IOT | API | SAAS | NATO | OPEC | IMF
ECB | BOJ | BOE | BOC | RBA | RBC | SNB | PBOC | CME | NYSE | IEX | CAC | DAX | FTSE | MSCI | SPX
NDX | RUT | VIX | DXY | WTI | LNG | LPG | BTU | SMR | NRC | RSI | ATR | EMA | MACD | VWAP | DCF
FCF | ARR | MRR | GTM | TAM | DNA | RNA | THC | USB | WWW | CIA | FBI | NASA | DOD | DEC | JAN
FEB | APR | JUN | JUL | AUG | SEP | SEPT | OCT | NOV | MAX | MED | TSE | TKO | CDP | GIC | SPR
MPC | GSM | LTC | DSP | MLP | REI | TTM | ESG | OTC | NFT | BTC | ETH | SOL | XRP | DOGE | LOL
OMG | YOLO | FOMO | IMO | TBH | HODL | WSB | CNBC | CNN | WSJ | BUY | SELL | HOLD | LONG | SHORT
CALL | PUT | CALLS | PUTS | RED | GREEN | NOT | THE | AND | BIG | NEW | ONE | HUGE | EOD | AH | PM
MOD | DTE | EVR | RTX | SPY | QQQ | IWM | DIA | AMC
URI | TLS | MFA | RPC | ADV | STR | GIS | NSA | PSA | RPM | UTI | ACA | AGM | AFL | BDC | CIO | CMS
CSR | FPS | INR | MMS | MSA | NPO | OSS | PCT | PII | QSR | SBC | SCI | ATM | SPAC | PIPE | KPI
SBA | ARS | CRA | PROS
'''
_CAPITALISED_WORDS_FROM_2026_12_13_REVIEW = '''
III | DEA | DEI | ADP | CCC | ASIC | RES | DTI | CRM | EXP | KIDS | MAPS | DOCS | FIVE | CARS | FLEX
PAYS | SUI | SEI | COST
'''
SYMBOL_STOPLIST = frozenset(_lines(
    _DICTIONARY_WORD_SYMBOLS + _MARKET_MACRO_TECH_AND_CHAT_ACRONYMS
    + _CAPITALISED_WORDS_FROM_2026_12_13_REVIEW))

OTHER_EXCHANGES = frozenset(_lines('''
TSX | TSXV | CVE | CSE | NEO | LSE | LON | FRA | ETR | XETRA | EPA | AMS | BIT | STO | SWX | ASX | HKG | HKEX | SEHK
TYO | TSE | NSE | BSE | SGX | KRX | KOSPI | KOSDAQ | TWSE
'''))
OTHER_COUNTRIES = frozenset(_lines('CA | CN | LN | GR | FP | SW | AU | HK | JP | KS | TT'))

CRYPTO_COLLISIONS = frozenset(_lines('LTC | SUI | SEI | FET | STX | ATOM | DASH | SNX | ENS | PUMP | COMP | NEO | AXS'))
CRYPTO_TAGS = frozenset(_lines('''
BTC | ETH | SOL | DOGE | XRP | ADA | AVAX | DOT | LINK | MATIC | POL | BNB | TRX | TON | SHIB | PEPE
BONK | WIF | APT | ARB | OP | NEAR | UNI | AAVE | USDT | USDC | TIA | INJ | RNDR | RENDER | HBAR | XLM
ALGO | FIL | ICP | ETC | BCH | HYPE | ENA | ONDO | JUP | PYTH | TAO | WLD | XMR | KAS | LDO | MKR
'''))
CRYPTO_WORDS = frozenset(_lines('''
token | tokens | coin | coins | alt | alts | altcoin | altcoins | alt season | L1 | L1s | L2 | L2s
unlock | unlocks | airdrop | airdrops | memecoin | memecoins | DeFi | staking | crypto | onchain
on-chain | governance vote | mainnet | testnet
'''))

_COMMON_NAMES = '''
Google = GOOGL | Alphabet = GOOGL | Facebook = META | Instagram = META | WhatsApp = META
Nvidia = NVDA | Microsoft = MSFT | Amazon = AMZN | AWS = AMZN | Tesla = TSLA | Netflix = NFLX
JPMorgan = JPM | JPMorgan Chase = JPM | JP Morgan = JPM | J.P. Morgan = JPM | Goldman = GS
Berkshire = BRK.B | Berkshire Hathaway = BRK.B | BofA = BAC | Citi = C | Citigroup = C
Wells Fargo = WFC | BNY Mellon = BNY | AMD = AMD | Supermicro = SMCI | Super Micro = SMCI
Exxon = XOM | ExxonMobil = XOM | Disney = DIS | Eli Lilly = LLY | J&J = JNJ
UnitedHealth = UNH | P&G = PG | Procter & Gamble = PG | Ford = F | Booking Holdings = BKNG
Costco = COST | Delta Air = DAL | Royal Caribbean = RCL | Norwegian Cruise = NCLH | Chipotle = CMG | lululemon = LULU
Deckers = DECK | On Holding = ONON | Hewlett Packard Enterprise = HPE | HP Enterprise = HPE
Palo Alto = PANW | KLA = KLAC | GE Vernova = GEV | GE Aerospace = GE | Robinhood = HOOD
Coinbase = COIN | MicroStrategy = MSTR | Cheniere = LNG | NuScale = SMR | C3.ai = AI
Gartner = IT | ServiceNow = NOW | ON Semi = ON | onsemi = ON | Caterpillar = CAT | Allstate = ALL
Trump Media = DJT | Match Group = MTCH | Southern Company = SO | Progressive Insurance = PGR
Bullish Exchange = BLSH | Block Inc = XYZ | Cash App = XYZ | Target Corp = TGT
Gap Inc = GAP | Old Navy = GAP | Dow Inc = DOW | Visa Inc = V | Mastercard = MA
Charles Schwab = SCHW | Schwab = SCHW | Morgan Stanley = MS | BlackRock = BLK
Taiwan Semiconductor = TSM | TSMC = TSM | Alibaba = BABA | Snapchat = SNAP
'''
_SHORT_NAMES_FROM_2026_12_13_REVIEW = '''
Lockheed = LMT | Raytheon = RTX | Northrop = NOC | Amex = AXP | T-Mobile = TMUS
Bristol Myers = BMY | Bristol-Myers = BMY | Walgreens = WBA | Colgate = CL | Emerson = EMR
Booking.com = BKNG | AvalonBay = AVB | Wynn = WYNN | Pepsi = PEP
General Electric = GE | Philip Morris = PM | Estee Lauder = EL | Ralph Lauren = RL | John Deere = DE
Comcast = CMCSA | Moderna = MRNA | Fortinet = FTNT | Zscaler = ZS | MongoDB = MDB | Atlassian = TEAM
Spotify = SPOT | DoorDash = DASH | Lyft = LYFT | Southwest Airlines = LUV | Novo Nordisk = NVO
'''
ALIASES = _pairs(_COMMON_NAMES + _SHORT_NAMES_FROM_2026_12_13_REVIEW)

PREFERRED = frozenset(_lines('''
GOOGL | BRK.B | FOXA | NWSA | BNY | UAA | LBRDK | LBTYK | FWONK | LLYVK | BATRK | BELFB | CENTA
LILAK | RUSHA | HEI | LEN | BF.B | CWEN | GEF | MOG.A | UHAL.B | CRD.A | PARA | METC | BH | SATS
VSCO | EXPI | ACHV | RYI
'''))

ZH_NAMES = _pairs('''
苹果 = AAPL | 苹果公司 = AAPL | 微软 = MSFT | 英伟达 = NVDA | 辉达 = NVDA | 亚马逊 = AMZN
谷歌 = GOOGL | 脸书 = META | 特斯拉 = TSLA | 博通 = AVGO | 伯克希尔 = BRK.B
伯克希尔哈撒韦 = BRK.B | 摩根大通 = JPM | 小摩 = JPM | 高盛 = GS | 摩根士丹利 = MS | 大摩 = MS
美国银行 = BAC | 美银 = BAC | 富国银行 = WFC | 花旗 = C | 花旗集团 = C | 沃尔玛 = WMT | 好市多 = COST
开市客 = COST | 甲骨文 = ORCL | 超威 = AMD | 超威半导体 = AMD | 英特尔 = INTC | 美光 = MU
奈飞 = NFLX | 网飞 = NFLX | 赛富时 = CRM | 奥多比 = ADBE | 帕兰提尔 = PLTR | 超微电脑 = SMCI
高通 = QCOM | 德州仪器 = TXN | 思科 = CSCO | 埃克森美孚 = XOM | 雪佛龙 = CVX | 可口可乐 = KO
百事公司 = PEP | 百事可乐 = PEP | 麦当劳 = MCD | 星巴克 = SBUX | 耐克 = NKE | 迪士尼 = DIS | 波音 = BA
辉瑞 = PFE | 礼来 = LLY | 强生 = JNJ | 默沙东 = MRK | 联合健康 = UNH | 优步 = UBER | 爱彼迎 = ABNB
罗宾汉 = HOOD | 微策略 = MSTR | 福特 = F | 通用汽车 = GM | 维萨 = V | 万事达 = MA | 台积电 = TSM
阿斯麦 = ASML | 应用材料 = AMAT | 泛林 = LRCX | 泛林集团 = LRCX | 科磊 = KLAC | 迈威尔 = MRVL
安森美 = ON | 戴尔 = DELL | 闪迪 = SNDK | 西部数据 = WDC | 希捷 = STX | 阿里巴巴 = BABA | 拼多多 = PDD
京东 = JD | 百度 = BIDU | 蔚来 = NIO | 小鹏 = XPEV | 理想汽车 = LI | 贝莱德 = BLK | 嘉信理财 = SCHW
''')
