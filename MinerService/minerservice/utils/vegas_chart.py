"""Interactive HTML rendering for Vegas tunnel signal emails.

Email clients do not run JavaScript, so the interactive chart ships as a
self-contained ``.html`` attachment (Lightweight Charts is inlined, no network
needed). The email body only carries a static HTML summary table.

The EMA columns are NEVER recomputed here: they come from
``VegasTunnel.update_signals``, which computes them over the full bar history.
We only take the last ``CHART_BARS`` rows of those already-computed values.
EMA676 needs thousands of bars to converge, so recomputing on the 256-bar
window would draw a wrong tunnel.
"""
import html
import json
import math
from functools import lru_cache
from importlib import resources
from typing import Any, Dict, List, Optional

from pandas import DataFrame, DatetimeIndex

CHART_BARS = 256
DISPLAY_TZ = 'America/New_York'

# (column, label, light-theme color, dark-theme color, line width).
# "Renaissance cyberpunk": Renaissance pigments rendered as neon light.
# Light = illuminated manuscript on parchment; dark = neon cathedral at night.
#   EMA10  lead-tin yellow   fast, thin
#   EMA12  ultramarine       the filter line, strongest
#   EMA20  tyrian purple     fast, thin
#   EMA144 verdigris  / EMA169 malachite   short tunnel (cyan-green pair)
#   EMA576 gold leaf  / EMA676 vermilion   long tunnel (gold-red pair)
EMA_LINES = [
    ('ema10', 'EMA 10', '#9a8a12', '#f9f871', 1),
    ('ema12', 'EMA 12', '#2337c6', '#6c7bff', 2),
    ('ema20', 'EMA 20', '#8a2d8c', '#d17bff', 1),
    ('ema144', 'EMA 144', '#1d9a8a', '#2de2e6', 2),
    ('ema169', 'EMA 169', '#0b5e57', '#00b38f', 2),
    ('ema576', 'EMA 576', '#c08a12', '#ffcc4d', 2),
    ('ema676', 'EMA 676', '#b0301c', '#ff5f3d', 2),
]
EMA_COLUMNS = [line[0] for line in EMA_LINES]

# Page + chart palettes; the page follows the OS light/dark setting live.
# Up candles are hollow (outline only), down candles solid: a terminal look
# that also keeps up/down readable for color-blind viewers.
THEMES = {
    'light': {
        'bg': '#f3ead6', 'panel': '#efe3c8', 'fg': '#2a1c12', 'muted': '#75604a', 'border': '#c7ad7c',
        'accent': '#a8770c', 'accent2': '#b0301c', 'glow': 'none', 'lineGlow': '0px',
        'grid': 'rgba(117,96,74,0.13)', 'crosshair': '#a8770c',
        'up': '#12877a', 'down': '#c8322b',
        'volUp': 'rgba(18,135,122,0.26)', 'volDown': 'rgba(200,50,43,0.26)',
        'marker': {'buy': '#12877a', 'sell': '#c8322b', 'wedgeUp': '#5b2dd6', 'wedgeDown': '#d4146f'},
        'ema': {line[0]: line[2] for line in EMA_LINES},
    },
    'dark': {
        'bg': '#070814', 'panel': '#0c0d22', 'fg': '#efe3c8', 'muted': '#9b95bf', 'border': '#2c2a55',
        'accent': '#ffcc4d', 'accent2': '#ff2e88',
        'glow': '0 0 6px rgba(255,46,136,0.6), 0 0 16px rgba(45,226,230,0.35)', 'lineGlow': '2.5px',
        'grid': 'rgba(45,226,230,0.07)', 'crosshair': '#ffcc4d',
        'up': '#00ffc6', 'down': '#ff2e88',
        'volUp': 'rgba(0,255,198,0.22)', 'volDown': 'rgba(255,46,136,0.28)',
        'marker': {'buy': '#00ffc6', 'sell': '#ff2e88', 'wedgeUp': '#b8a4ff', 'wedgeDown': '#ffb000'},
        'ema': {line[0]: line[3] for line in EMA_LINES},
    },
}

# (column, value) -> marker. Same signal set as the old PNG chart; `kind`
# picks the color from the active theme.
SIGNAL_MARKERS = {
    ('vegas_signal', 2): {'position': 'belowBar', 'shape': 'arrowUp', 'kind': 'buy', 'text': 'Buy'},
    ('vegas_signal', -2): {'position': 'aboveBar', 'shape': 'arrowDown', 'kind': 'sell', 'text': 'Sell'},
    # Wedge signals fire often; arrows only, no text, to keep the chart readable.
    ('wedge_signal', 1): {'position': 'belowBar', 'shape': 'arrowUp', 'kind': 'wedgeUp', 'text': ''},
    ('wedge_signal', -1): {'position': 'aboveBar', 'shape': 'arrowDown', 'kind': 'wedgeDown', 'text': ''},
}

VEGAS_SIGNAL_NAMES = {2: 'Buy', 1: 'Up cross', 0: '', -1: 'Down cross', -2: 'Sell'}
WEDGE_SIGNAL_NAMES = {1: 'Wedge pop', 0: '', -1: 'Wedge drop'}


def tail_bars(bars: DataFrame, n: int = CHART_BARS) -> DataFrame:
    """Last ``n`` bars, keeping the precomputed indicator columns untouched."""
    return bars.iloc[-n:]


def _num(v: Any) -> Optional[float]:
    if v is None:
        return None
    f = float(v)
    return None if math.isnan(f) or math.isinf(f) else f


def _labels(index) -> List[str]:
    if isinstance(index, DatetimeIndex):
        idx = index.tz_localize('UTC') if index.tz is None else index
        return list(idx.tz_convert(DISPLAY_TZ).strftime('%Y-%m-%d %H:%M'))
    return [str(i) for i in index]


def build_chart_payload(bars: DataFrame, ticker: str, interval: str, n: int = CHART_BARS) -> Dict[str, Any]:
    """Serialise the last ``n`` bars of a signal DataFrame for the HTML chart.

    Bars are placed on a sequential axis (1..n) like the old mplfinance chart,
    so overnight and weekend gaps are not drawn; ``labels`` holds the real
    New York time of each bar.
    """
    missing = [c for c in ['open', 'high', 'low', 'close', *EMA_COLUMNS] if c not in bars.columns]
    if missing:
        raise ValueError(f'{ticker} {interval}: missing columns {missing}')

    df = tail_bars(bars, n)
    candles, volume = [], []
    emas: Dict[str, List[Optional[float]]] = {c: [] for c in EMA_COLUMNS}
    markers = []
    has_volume = 'volume' in df.columns

    for i, row in enumerate(df.itertuples(index=False)):
        t = i + 1
        r = row._asdict()
        o, h, l, c = (_num(r[k]) for k in ('open', 'high', 'low', 'close'))
        candles.append(None if None in (o, h, l, c) else [o, h, l, c])
        volume.append(_num(r['volume']) if has_volume else None)
        for col in EMA_COLUMNS:
            emas[col].append(_num(r[col]))
        for (col, value), marker in SIGNAL_MARKERS.items():
            if col in r and _num(r[col]) == value:
                markers.append({'time': t, **marker})

    return {
        'ticker': ticker,
        'interval': interval,
        'labels': _labels(df.index),
        'candles': candles,
        'volume': volume,
        'emas': emas,
        'markers': markers,
    }


def summary_row(bars: DataFrame, ticker: str, interval: str) -> Dict[str, Any]:
    """Body-table row describing the bars that triggered the email."""
    last = bars.iloc[-1]
    prev = bars.iloc[-2] if len(bars) > 1 else last

    def code(row, col: str) -> int:
        return int(_num(row.get(col)) or 0)  # missing / NaN -> no signal

    def signals(row) -> str:
        names = [VEGAS_SIGNAL_NAMES.get(code(row, 'vegas_signal'), ''),
                 WEDGE_SIGNAL_NAMES.get(code(row, 'wedge_signal'), '')]
        return ', '.join(n for n in names if n) or '-'

    def compare(a: float, b: float, gt: str, lt: str, eq: str) -> str:
        return gt if a > b else lt if a < b else eq

    upper = max(last['ema144'], last['ema169'])
    lower = min(last['ema144'], last['ema169'])
    ema12 = last['ema12']
    position = 'above' if ema12 > upper else 'below' if ema12 < lower else 'inside'
    return {
        'ticker': ticker,
        'interval': interval,
        'time': _labels(bars.index[-1:])[0],
        'signal': signals(last),
        'prev_signal': signals(prev),
        'close': float(last['close']),
        'ema12_vs_tunnel': position,
        'long_trend': compare(last['ema576'], last['ema676'], 'up', 'down', 'flat'),
    }


def render_summary_html(rows: List[Dict[str, Any]], attachment_name: Optional[str]) -> str:
    th = 'style="text-align:left;padding:4px 10px;border-bottom:1px solid #ccc;"'
    td = 'style="padding:4px 10px;border-bottom:1px solid #eee;"'
    cols = [('ticker', 'Ticker'), ('interval', 'Interval'), ('time', 'Bar (ET)'), ('signal', 'Signal'),
            ('prev_signal', 'Prev bar'), ('close', 'Close'), ('ema12_vs_tunnel', 'EMA12 vs 144/169'),
            ('long_trend', '576/676 trend')]
    if any(r.get('swing') for r in rows):
        # Daily swing pullback list (setup today / open trade), see services.swing_pullback.
        cols.append(('swing', 'Swing list'))
    head = ''.join(f'<th {th}>{label}</th>' for _, label in cols)
    body = ''
    for r in rows:
        values = (f'{r[k]:.2f}' if k == 'close' else str(r.get(k) or '') for k, _ in cols)
        cells = ''.join(f'<td {td}>{html.escape(v)}</td>' for v in values)
        body += f'<tr>{cells}</tr>'
    note = (f'<p>Interactive charts (last {CHART_BARS} bars): open the attachment '
            f'<b>{html.escape(attachment_name)}</b> in a browser.</p>') if attachment_name else ''
    return f'''<html>
  <body style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:14px;">
    <p>Miner – Vegas tunnel signals</p>
    <table style="border-collapse:collapse;">
      <thead><tr>{head}</tr></thead>
      <tbody>{body}</tbody>
    </table>
    {note}
  </body>
</html>
'''


@lru_cache(maxsize=1)
def _chart_lib_js() -> str:
    return resources.files(__package__).joinpath(
        'assets/lightweight-charts.standalone.production.js').read_text(encoding='utf-8')


def _script_safe_json(obj: Any) -> str:
    # Prevent "</script>" (or "<!--") inside data from closing the script tag.
    return json.dumps(obj, allow_nan=False).replace('<', '\\u003c')


_PAGE_JS = r'''
(function () {
  const charts = JSON.parse(document.getElementById('chart-data').textContent);
  const emaLines = JSON.parse(document.getElementById('ema-lines').textContent);
  const themes = JSON.parse(document.getElementById('themes').textContent);
  const darkMq = window.matchMedia('(prefers-color-scheme: dark)');
  const narrowMq = window.matchMedia('(max-width: 640px)');
  const theme = () => themes[darkMq.matches ? 'dark' : 'light'];
  // Sections, nav and a static SVG chart are server-rendered so viewers that
  // never run JS (e.g. the iOS Mail / Files preview) still show the charts.
  document.documentElement.classList.add('js');
  const fmt = (v) => (v === null || v === undefined) ? '-' : Number(v).toFixed(2);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;   // never innerHTML with data
    return e;
  };
  const views = [];

  charts.forEach((c, idx) => {
    const section = document.getElementById('c' + idx);
    const legend = section.querySelector('.legend');
    const box = section.querySelector('.chart');
    box.replaceChildren();              // drop the static SVG fallback
    box.classList.remove('static');
    const label = (t) => c.labels[t - 1] || '';

    const chart = LightweightCharts.createChart(box, {
      autoSize: true,
      // Attribution (NOTICE + link) is in the page footer, as the license allows.
      layout: { background: { color: 'transparent' }, attributionLogo: false },
      rightPriceScale: { scaleMargins: { top: 0.06, bottom: 0.24 } },
      timeScale: { tickMarkFormatter: (t) => label(t).slice(5), rightOffset: 3 },
      localization: { timeFormatter: label },
      crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
      // Vertical swipes scroll the page on phones; horizontal swipes pan the chart.
      handleScroll: { vertTouchDrag: false },
    });
    const candles = chart.addCandlestickSeries({ borderVisible: true });
    candles.setData(c.candles.map((v, i) => v ? { time: i + 1, open: v[0], high: v[1], low: v[2], close: v[3] }
                                              : { time: i + 1 }));
    const vol = chart.addHistogramSeries({ priceScaleId: 'vol', priceFormat: { type: 'volume' },
                                           lastValueVisible: false, priceLineVisible: false });
    chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    const emaSeries = emaLines.map(([col, name, width]) => {
      const s = chart.addLineSeries({ lineWidth: width, lastValueVisible: false,
                                      priceLineVisible: false, crosshairMarkerVisible: false });
      s.setData(c.emas[col].map((v, i) => v === null ? { time: i + 1 } : { time: i + 1, value: v }));
      return { col, name, series: s };
    });

    let shownIdx = c.labels.length - 1;
    const renderLegend = (i) => {
      shownIdx = i;
      const t = theme();
      const k = c.candles[i];
      const row1 = el('div', 'row');
      row1.appendChild(el('b', '', label(i + 1)));
      if (k) {
        const up = k[3] >= k[0];
        ['O', 'H', 'L', 'C'].forEach((n, j) => {
          const item = el('span', '', n + ' ');
          const val = el('span', 'num', fmt(k[j]));
          val.style.color = up ? t.up : t.down;
          item.appendChild(val);
          row1.appendChild(item);
        });
      }
      row1.appendChild(el('span', '', 'V ' + (c.volume[i] === null ? '-' : Math.round(c.volume[i]).toLocaleString())));
      const row2 = el('div', 'row');
      emaSeries.forEach(({ col, name }) => {
        const item = el('span', 'ema');
        const sw = el('i', 'swatch');
        sw.style.background = t.ema[col];
        item.append(sw, el('span', '', name + ' '), el('span', 'num', fmt(c.emas[col][i])));
        row2.appendChild(item);
      });
      legend.replaceChildren(row1, row2);
    };

    const applyTheme = () => {
      const t = theme();
      const narrow = narrowMq.matches;
      chart.applyOptions({
        layout: { textColor: t.muted, fontSize: narrow ? 10 : 12 },
        grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
        rightPriceScale: { borderColor: t.border },
        timeScale: { borderColor: t.border },
        crosshair: { vertLine: { color: t.crosshair, labelBackgroundColor: t.crosshair },
                     horzLine: { color: t.crosshair, labelBackgroundColor: t.crosshair } },
      });
      // Hollow up candles (outline only), solid down candles.
      candles.applyOptions({ upColor: 'rgba(0,0,0,0)', downColor: t.down, borderUpColor: t.up,
                             borderDownColor: t.down, wickUpColor: t.up, wickDownColor: t.down });
      candles.setMarkers(c.markers.map(({ kind, ...m }) => ({ ...m, color: t.marker[kind] })));
      vol.setData(c.volume.map((v, i) => {
        const k = c.candles[i];
        return v === null ? { time: i + 1 }
          : { time: i + 1, value: v, color: k && k[3] >= k[0] ? t.volUp : t.volDown };
      }));
      emaSeries.forEach(({ col, series }) => series.applyOptions({ color: t.ema[col] }));
      renderLegend(shownIdx);
    };

    applyTheme();
    chart.subscribeCrosshairMove((p) => {
      renderLegend(p && p.time ? p.time - 1 : c.labels.length - 1);
    });
    chart.timeScale().fitContent();
    views.push(applyTheme);
  });

  const refresh = () => views.forEach((f) => f());
  darkMq.addEventListener('change', refresh);
  narrowMq.addEventListener('change', refresh);
})();
'''


def _static_series_css() -> str:
    # lineGlow is 0 in light mode; in dark mode each EMA glows in its own color.
    rules = [f'.static-chart .s-{c} {{ stroke: var(--ema-{c}); '
             f'filter: drop-shadow(0 0 var(--lineGlow) var(--ema-{c})); }} '
             f'.legend .sw-{c} {{ background: var(--ema-{c}); box-shadow: 0 0 var(--lineGlow) var(--ema-{c}); }}'
             for c in EMA_COLUMNS]
    rules += [f'.static-chart .s-m-{k} {{ fill: var(--m-{k}); }}' for k in THEMES['light']['marker']]
    return '\n'.join(rules)


def _page_css() -> str:
    def tokens(t: Dict[str, Any]) -> str:
        names = ['bg', 'panel', 'fg', 'muted', 'border', 'accent', 'accent2', 'glow', 'lineGlow',
                 'grid', 'up', 'down', 'volUp', 'volDown']
        chart = [f'--ema-{c}: {v};' for c, v in t['ema'].items()]
        chart += [f'--m-{k}: {v};' for k, v in t['marker'].items()]
        return ' '.join([f'--{n}: {t[n]};' for n in names] + chart)
    light, dark = tokens(THEMES['light']), tokens(THEMES['dark'])
    return f'''
:root {{ color-scheme: light dark; {light} }}
@media (prefers-color-scheme: dark) {{ :root {{ {dark} }} }}
* {{ box-sizing: border-box; }}
html {{ -webkit-text-size-adjust: 100%; }}
body {{ margin: 0; background: var(--bg); color: var(--fg);
       font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; font-size: 13px; }}
.wrap {{ max-width: 1440px; margin: 0 auto; padding: 0 24px 24px; }}
header {{ position: sticky; top: 0; z-index: 10; background: var(--bg); padding: 12px 0 10px; margin-bottom: 16px;
          border-bottom: 1px solid transparent;
          border-image: linear-gradient(90deg, var(--accent), var(--accent2) 60%, transparent) 1; }}
h1, h2 {{ font-family: "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif; letter-spacing: 0.02em; }}
h1 {{ font-size: 20px; margin: 0 0 8px; font-weight: 600; text-shadow: var(--glow); }}
#nav {{ display: flex; flex-wrap: wrap; gap: 6px; }}
#nav a {{ color: var(--fg); text-decoration: none; border: 1px solid var(--border); border-radius: 2px;
          padding: 3px 10px; white-space: nowrap; background: var(--panel);
          font-variant: small-caps; letter-spacing: 0.04em; }}
#nav a:hover, #nav a:focus-visible {{ border-color: var(--accent); color: var(--accent); outline: none; }}
section {{ margin-bottom: 28px; scroll-margin-top: 96px; }}
h2 {{ font-size: 17px; margin: 0 0 4px; }}
h2 span {{ color: var(--muted); font-weight: normal; font-size: 13px; font-family: inherit; }}
.legend {{ min-height: 40px; color: var(--muted); font-variant-numeric: tabular-nums; }}
.legend .row {{ display: flex; flex-wrap: wrap; gap: 2px 12px; line-height: 20px; }}
.legend b {{ color: var(--accent); font-weight: 600; }}
.legend .num {{ color: var(--fg); }}
.legend .ema {{ display: inline-flex; align-items: center; gap: 4px; }}
.legend .swatch {{ display: inline-block; width: 12px; height: 3px; border-radius: 2px; }}
.chart {{ width: 100%; height: clamp(320px, 62vh, 600px); border: 1px solid var(--border); border-radius: 2px;
          background: var(--panel); }}
.chart.static {{ height: auto; }}
.static-chart {{ display: block; width: 100%; height: auto; }}
.static-chart line, .static-chart polyline {{ fill: none; vector-effect: non-scaling-stroke; }}
.static-chart .s-grid {{ stroke: var(--grid); stroke-width: 1; }}
.static-chart .s-axis {{ fill: var(--muted); font-size: 16px; }}
.static-chart .s-up {{ fill: var(--up); stroke: var(--up); stroke-width: 1; }}
.static-chart rect.s-up {{ fill: var(--panel); }}
.static-chart .s-down {{ fill: var(--down); stroke: var(--down); stroke-width: 1; }}
.static-chart .s-vol-up {{ fill: var(--volUp); }}
.static-chart .s-vol-down {{ fill: var(--volDown); }}
{_static_series_css()}
.legend .up {{ color: var(--up); }}
.legend .down {{ color: var(--down); }}
.nojs-hint {{ margin: 8px 0 0; color: var(--muted); font-size: 12px; }}
.js .nojs-hint {{ display: none; }}
footer {{ color: var(--muted); font-size: 11px; line-height: 16px; border-top: 1px solid var(--border);
          padding-top: 10px; }}
footer a {{ color: inherit; }}
@media (max-width: 640px) {{
  .wrap {{ padding: 0 12px 16px; }}
  h1 {{ font-size: 17px; }}
  header {{ padding: 10px 0 8px; margin-bottom: 12px; }}
  /* One swipeable row of chips instead of a tall wrapped block. */
  #nav {{ flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none; margin-right: -12px; padding-right: 12px; }}
  #nav::-webkit-scrollbar {{ display: none; }}
  section {{ scroll-margin-top: 80px; }}
  .legend {{ font-size: 11px; min-height: 48px; }}
  .legend .row {{ gap: 0 8px; line-height: 17px; }}
  .chart {{ height: clamp(300px, 58vh, 460px); }}
}}
'''


_SVG_W, _SVG_H = 640, 500
_PLOT_R = 572                      # right edge of plot; price labels to its right
_PRICE_TOP, _PRICE_BOTTOM = 10, 360
_VOL_TOP, _VOL_BOTTOM = 372, 452
_TIME_Y = 474


def _nice_ticks(lo: float, hi: float, count: int = 5) -> List[float]:
    span = hi - lo
    if span <= 0:
        return [lo]
    raw = span / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = math.ceil(lo / step) * step
    return [first + i * step for i in range(int((hi - first) / step) + 1)]


def _static_svg(payload: Dict[str, Any]) -> str:
    """Server-rendered chart used when JavaScript does not run.

    Same data as the interactive chart (candles, volume, EMAs, markers),
    colored through CSS variables so it follows light/dark mode too.
    """
    candles, n = payload['candles'], len(payload['candles'])
    if n == 0:
        return ''
    values = [v for k in candles if k for v in (k[1], k[2])]
    values += [v for col in EMA_COLUMNS for v in payload['emas'][col] if v is not None]
    lo, hi = min(values), max(values)
    pad = (hi - lo) * 0.04 or 1.0
    lo, hi = lo - pad, hi + pad
    step = _PLOT_R / n
    body_w = max(step * 0.62, 0.8)

    def x(i: int) -> float:
        return (i + 0.5) * step

    def y(v: float) -> float:
        return _PRICE_BOTTOM - (v - lo) / (hi - lo) * (_PRICE_BOTTOM - _PRICE_TOP)

    out = [f'<svg class="static-chart" viewBox="0 0 {_SVG_W} {_SVG_H}" role="img" '
           f'aria-label="{html.escape(payload["ticker"])} {html.escape(payload["interval"])} chart" '
           f'xmlns="http://www.w3.org/2000/svg">']
    for t in _nice_ticks(lo, hi):
        ty = y(t)
        out.append(f'<line class="s-grid" x1="0" x2="{_PLOT_R}" y1="{ty:.1f}" y2="{ty:.1f}"/>'
                   f'<text class="s-axis" x="{_PLOT_R + 6}" y="{ty + 4:.1f}">{t:.2f}</text>')
    vols = [v for v in payload['volume'] if v is not None]
    vmax = max(vols) if vols else 0
    for i, k in enumerate(candles):
        if not k:
            continue
        o, h, l, c = k
        cls = 'up' if c >= o else 'down'
        top, bottom = y(max(o, c)), y(min(o, c))
        out.append(f'<line class="s-{cls}" x1="{x(i):.1f}" x2="{x(i):.1f}" y1="{y(h):.1f}" y2="{y(l):.1f}"/>'
                   f'<rect class="s-{cls}" x="{x(i) - body_w / 2:.1f}" y="{top:.1f}" '
                   f'width="{body_w:.1f}" height="{max(bottom - top, 0.8):.1f}"/>')
        v = payload['volume'][i]
        if v and vmax:
            vh = v / vmax * (_VOL_BOTTOM - _VOL_TOP)
            out.append(f'<rect class="s-vol-{cls}" x="{x(i) - body_w / 2:.1f}" y="{_VOL_BOTTOM - vh:.1f}" '
                       f'width="{body_w:.1f}" height="{vh:.1f}"/>')
    for col, _, _, _, width in EMA_LINES:
        pts = ' '.join(f'{x(i):.1f},{y(v):.1f}' for i, v in enumerate(payload['emas'][col]) if v is not None)
        out.append(f'<polyline class="s-{col}" stroke-width="{width * 0.9}" points="{pts}"/>')
    for m in payload['markers']:
        i = m['time'] - 1
        k = candles[i]
        if not k:
            continue
        cx = x(i)
        if m['shape'] == 'arrowUp':
            ty = y(k[2]) + 5
            pts = f'{cx:.1f},{ty:.1f} {cx - 4:.1f},{ty + 7:.1f} {cx + 4:.1f},{ty + 7:.1f}'
        else:
            ty = y(k[1]) - 5
            pts = f'{cx:.1f},{ty:.1f} {cx - 4:.1f},{ty - 7:.1f} {cx + 4:.1f},{ty - 7:.1f}'
        out.append(f'<polygon class="s-m-{m["kind"]}" points="{pts}"/>')
    labels = payload['labels']
    for j in range(4):
        i = round(j * (n - 1) / 3)
        anchor = 'start' if j == 0 else 'end' if j == 3 else 'middle'
        out.append(f'<text class="s-axis" x="{x(i):.1f}" y="{_TIME_Y}" text-anchor="{anchor}">'
                   f'{html.escape(labels[i][5:])}</text>')
    out.append('</svg>')
    return ''.join(out)


def _static_legend(payload: Dict[str, Any]) -> str:
    i = len(payload['labels']) - 1
    k = payload['candles'][i]
    parts = [f'<b>{html.escape(payload["labels"][i])}</b>']
    if k:
        cls = 'up' if k[3] >= k[0] else 'down'
        parts += [f'<span>{n} <span class="num {cls}">{v:.2f}</span></span>' for n, v in zip('OHLC', k)]
    vol = payload['volume'][i]
    parts.append(f'<span>V {"-" if vol is None else f"{round(vol):,}"}</span>')
    emas = ''.join(
        f'<span class="ema"><i class="swatch sw-{col}"></i><span>{name} </span>'
        f'<span class="num">{"-" if payload["emas"][col][i] is None else f"{payload["emas"][col][i]:.2f}"}'
        f'</span></span>'
        for col, name, _, _, _ in EMA_LINES)
    return f'<div class="row">{"".join(parts)}</div><div class="row">{emas}</div>'


def _sections_html(payloads: List[Dict[str, Any]]) -> str:
    out = []
    for idx, p in enumerate(payloads):
        ticker, interval = html.escape(p['ticker']), html.escape(p['interval'])
        out.append(f'<section id="c{idx}"><h2>{ticker} <span>{interval} · last {len(p["labels"])} bars</span></h2>'
                   f'<div class="legend">{_static_legend(p)}</div>'
                   f'<div class="chart static">{_static_svg(p)}</div></section>')
    return '\n'.join(out)


def _nav_html(payloads: List[Dict[str, Any]]) -> str:
    return ''.join(f'<a href="#c{idx}">{html.escape(p["interval"])} {html.escape(p["ticker"])}</a>'
                   for idx, p in enumerate(payloads))


def render_charts_html(payloads: List[Dict[str, Any]], title: str) -> str:
    """Self-contained interactive page; works offline (chart library inlined).

    Without JavaScript (iOS Mail/Files preview, some webmail viewers) the page
    still shows a static SVG chart per ticker; with JavaScript it is replaced by
    the interactive chart.
    """
    ema_lines = [[col, name, width] for col, name, _, _, width in EMA_LINES]
    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{html.escape(title)}</title>
<style>{_page_css()}</style>
</head>
<body>
<div class="wrap">
<header>
<h1>{html.escape(title)}</h1>
<nav id="nav">{_nav_html(payloads)}</nav>
<p class="nojs-hint">Static chart (this viewer does not run scripts, e.g. iPhone/iPad mail and file
previews). Open the attachment in a desktop browser for the interactive chart with zoom and crosshair values.</p>
</header>
<div id="charts">{_sections_html(payloads)}</div>
<footer>EMAs computed on full history; showing last {CHART_BARS} bars. Times are America/New_York.<br>
TradingView Lightweight Charts™ Copyright (c) 2024 TradingView, Inc.
<a href="https://www.tradingview.com/">https://www.tradingview.com/</a></footer>
</div>
<script id="chart-data" type="application/json">{_script_safe_json(payloads)}</script>
<script id="ema-lines" type="application/json">{_script_safe_json(ema_lines)}</script>
<script id="themes" type="application/json">{_script_safe_json(THEMES)}</script>
<script>{_chart_lib_js()}</script>
<script>{_PAGE_JS}</script>
</body>
</html>
'''
