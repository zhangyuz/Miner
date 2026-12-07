"""HTML email for the daily swing pullback scan."""
import html
from typing import Iterable, List

from dataminer.swing import (MAX_HOLD, RSI_THRESHOLD, STOP_ATR, KellPosition, KellSetup, Position,
                             ScanResult, Setup, rs_tier, shown_setups)
from dataminer.swing._kell import MAX_HOLD as KELL_MAX_HOLD, is_watch_only

_TH = 'style="text-align:left;padding:4px 10px;border-bottom:1px solid #ccc;white-space:nowrap;"'
_TD = 'style="padding:4px 10px;border-bottom:1px solid #eee;white-space:nowrap;"'

ACTIONS = {
    'hold': 'Hold',
    'sell_ema5': 'SELL – closed above EMA5',
    'sell_time': f'SELL – {MAX_HOLD}-session limit',
}


def _starred(ticker: str, tier: int) -> str:
    return f'{ticker} {"★" * tier}' if tier else ticker


def _table(headers: Iterable[str], rows: List[List[str]]) -> str:
    head = ''.join(f'<th {_TH}>{html.escape(h)}</th>' for h in headers)
    body = ''.join('<tr>' + ''.join(f'<td {_TD}>{html.escape(c)}</td>' for c in r) + '</tr>' for r in rows)
    return (f'<table style="border-collapse:collapse;margin-bottom:8px;"><thead><tr>{head}</tr></thead>'
            f'<tbody>{body}</tbody></table>')


def _setup_rows(setups: Iterable[Setup], with_rank: bool) -> List[List[str]]:
    rows = []
    for s in setups:
        row = [_starred(s.ticker, s.tier), '/'.join(s.indexes) or '-', f'{s.close:.2f}',
               f'{s.rsi2:.1f}']
        if with_rank:
            row.append('-' if s.rs_rank is None else f'{100 * s.rs_rank:.0f}')
        row += [f'{s.ema5:.2f}', f'{s.stop:.2f}', 'already holding' if s.holding else '']
        rows.append(row)
    return rows


def _position_rows(positions: Iterable[Position]) -> List[List[str]]:
    return [[_starred(p.ticker, p.tier), '/'.join(p.indexes) or '-', p.signal_date.isoformat(), f'{p.entry:.2f}',
             f'{p.sessions}/{MAX_HOLD + 1}', f'{p.last_close:.2f}', f'{p.pnl_pct:+.2f}%', f'{p.ema5:.2f}',
             ACTIONS[p.action], f'{p.stop:.2f}' + (' (breached)' if p.stop_breached else '')]
            for p in positions]


KELL_STAGE_NAMES = {'wedge_pop': 'Wedge Pop', 'ema_crossback': 'EMA Crossback'}
KELL_ACTIONS = {'hold': 'Hold', 'sell_trail': 'SELL at next open – closed below EMA20',
                'sell_time': f'SELL at next open – {KELL_MAX_HOLD}-session limit',
                'stopped': 'Stopped out today'}


def _kell_setup_rows(setups: Iterable[KellSetup]) -> List[List[str]]:
    return [[_starred(s.ticker, rs_tier(s.rs_rank)), KELL_STAGE_NAMES[s.stage] + (' ▲' if s.rs_line_high else ''),
             '/'.join(s.indexes) or '-',
             f'{s.close:.2f}', f'{s.stop:.2f}', f'{s.risk_pct:.1f}%', f'{s.rvol:.1f}x',
             '-' if s.rs_rank is None else f'{100 * s.rs_rank:.0f}', f'{s.ema20:.2f}',
             'already holding' if s.holding else ''] for s in setups]


def _kell_position_rows(positions: Iterable[KellPosition]) -> List[List[str]]:
    return [[p.ticker, KELL_STAGE_NAMES[p.stage], p.signal_date.isoformat(), f'{p.entry:.2f}',
             f'{p.sessions}/{KELL_MAX_HOLD + 1}', f'{p.last_close:.2f}', f'{p.pnl_pct:+.2f}%', f'{p.r_multiple:+.2f}R',
             f'{p.stop:.2f}', f'{p.ema20:.2f}', KELL_ACTIONS[p.action]] for p in positions]


def _kell_section(result: ScanResult) -> List[str]:
    market = {'up': '^SPX is above its 200-day average: Kell setups active.',
              'down': '^SPX is below its 200-day average: no new Kell setups (no edge in that regime); '
                      'open trades are still managed below.',
              'unavailable': 'No current ^SPX bar: new Kell setups withheld today.'}[result.kell_market]
    trade = [s for s in result.kell_setups if not is_watch_only(s.stage, s.signal_date)]
    watch = [s for s in result.kell_setups if is_watch_only(s.stage, s.signal_date)]
    parts = ['<h3 style="margin:24px 0 4px;">Kell trend setups: EMA Crossback '
             f'({len(trade)})</h3>',
             f'<p><b>Market: {html.escape(market)}</b></p>',
             '<p>Buy at the next open (skip it if it opens within 0.25 ATR of the stop); the stop is intraday; '
             f'after a close below EMA20, or after {KELL_MAX_HOLD} sessions, sell at the next open. '
             'Risk = (close − stop) / close; recompute it from your actual entry at the open. '
             'Wedge Pop ▲: after a drift into the 10/20 EMAs, a close back above both on ≥2× volume in an uptrend, '
             'only while the RS line (close / ^SPX) is at a 50-session high (stop = pop-day low). '
             'EMA Crossback: first pullback to EMA10 after an advance, holding EMA20, RS top 20% only '
             '(stop = below EMA20). Sorted by stage, then volume.</p>']
    head = ['Ticker', 'Stage', 'Index', 'Close', 'Stop', 'Risk vs close', 'Volume', 'RS rank', 'EMA20', 'Note']
    if trade:
        parts.append(_table(head, _kell_setup_rows(trade)))
    else:
        parts.append('<p>No Kell setup today.</p>' if result.kell_market == 'up' else '')
    if watch:
        parts.append('<p style="color:#666;"><b>Watch only – Wedge Pop</b> (not tracked as trades: no edge on '
                     'survivorship-free S&amp;P 500 data 2019–2025)</p>')
        parts.append(_table(head, _kell_setup_rows(watch)))
    actions = [p for p in result.kell_positions if p.action != 'hold']
    holds = [p for p in result.kell_positions if p.action == 'hold']
    if actions:
        parts.append(_table(['Ticker', 'Stage', 'Signal', 'Entry (open)', 'Session', 'Close', 'P&L', 'R', 'Stop',
                             'EMA20', 'Action'], _kell_position_rows(actions)))
    if holds:
        listed = ', '.join(f'{p.ticker} {p.r_multiple:+.1f}R' for p in sorted(holds, key=lambda p: -p.r_multiple))
        parts.append(f'<p>Holding ({len(holds)}, R since entry): {html.escape(listed)}</p>')
    parts.append('<p style="color:#666;">Candidates to review, not orders. Trend-following: ~30–35% winners, '
                 'gains come from the few large ones. Validation 2000–2026, per trade net of liquidity-based costs, '
                 'vs uptrend stocks on the same day with similar RS and the same stop distance: on S&amp;P 500+NDX '
                 'Wedge Pop ▲ +1.2%, EMA Crossback +0.4%. On survivorship-free S&amp;P 500 data 2019–2025 (members '
                 'as of each day) EMA Crossback kept a small, not significant edge (+0.09R vs matched stocks); '
                 'Wedge Pop showed none (−0.10R), so pops are now listed as watch only.</p>')
    return parts


def render_swing_html(result: ScanResult, positions: List[Position], top_n: int) -> str:
    """Body of the daily email. ``positions`` are the tracked ones (see ``tracked_positions``)."""
    parts = [f'<p><b>Miner – swing pullbacks for {result.as_of.isoformat()}</b> (after the close)</p>',
             f'<p>Rule: close above EMA200 and RSI(2) &lt; {RSI_THRESHOLD:g} → buy at the next open; sell at the '
             f'first close above EMA5, or after {MAX_HOLD} sessions. The optional stop is {STOP_ATR:g}×ATR(14) '
             'below the entry (it lowered average returns in the backtest but caps gap losses).</p>']

    set_head = ['Ticker', 'Index', 'Close', 'RSI2']
    tail_head = ['EMA5 (sell above)', f'{STOP_ATR:g} ATR stop', 'Note']
    parts.append('<h3 style="margin:16px 0 4px;">Indexes (trade via ETF)</h3>')
    if result.index_setups:
        parts.append(_table(['Index', 'ETF', 'Close', 'RSI2', *tail_head],
                            _setup_rows(result.index_setups, with_rank=False)))
    else:
        parts.append('<p>No new index setup.</p>')
    if result.index_positions:
        parts.append(_table(['Index', 'ETF', 'Signal', 'Entry', 'Session', 'Close', 'P&L', 'EMA5', 'Action',
                             'Stop'], _position_rows(result.index_positions)))

    shown = shown_setups(result, top_n)
    counts = {tier: sum(s.tier == tier for s in result.setups) for tier in (2, 1)}
    parts.append(f'<h3 style="margin:16px 0 4px;">New setups ({len(result.setups)}: ★★ {counts[2]}, '
                 f'★ {counts[1]}; all starred plus the strongest others up to {top_n})</h3>')
    if result.setups:
        parts.append(_table([*set_head, 'RS rank', *tail_head], _setup_rows(shown, with_rank=True)))
        if len(result.setups) > len(shown):
            more = ', '.join(s.ticker for s in result.setups[len(shown):])
            parts.append(f'<p style="color:#666;">Also: {html.escape(more)}</p>')
        parts.append('<p style="color:#666;">RS rank: 63-session return vs the equal-weight universe, as a '
                     'percentile. Backtest 2000–2026: ★★ (top 10%) ~71% winners, +0.83%/trade; ★ (top 20%) '
                     '~71%, +0.64%; all setups ~69%, +0.39%. Unstarred rows are for reference.</p>')
    else:
        parts.append('<p>No new setup today.</p>')

    parts.append(f'<h3 style="margin:16px 0 4px;">Open trades from earlier starred or top {top_n} setups</h3>')
    if positions:
        parts.append(_table(['Ticker', 'Index', 'Signal', 'Entry (open)', 'Session', 'Close', 'P&L', 'EMA5',
                             'Action', 'Stop'], _position_rows(positions)))
        parts.append('<p style="color:#666;">SELL rows: the rule exits at today\'s close; this email arrives '
                     'after it, so sell at the next open. Entry is the actual open after the signal.</p>')
    else:
        parts.append('<p>None.</p>')

    parts += _kell_section(result)

    if result.stale:
        names = ', '.join(result.stale[:20]) + (' …' if len(result.stale) > 20 else '')
        parts.append(f'<p style="color:#b00;">No bar for {result.as_of.isoformat()} yet, skipped '
                     f'({len(result.stale)}): {html.escape(names)}</p>')

    parts.append('<p style="color:#666;font-size:12px;">Backtest 2000–2026, next-open entry, 5 bp/side: '
                 '~69% winners and +0.4% per trade vs ~59% / +0.08% for the same exit on any uptrend day '
                 '(498 current S&amp;P 500 names); 75% vs 59% on ^SPX/^NDX/^RUT. Losers are larger than '
                 'winners on average. Statistics, not investment advice.</p>')
    return ('<html><body style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:14px;">'
            + '\n'.join(parts) + '</body></html>')
