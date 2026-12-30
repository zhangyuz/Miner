"""Experiment-registry guards and report rendering for the phase-A study (spec §6.6, plan Task 10).

The registry (experiments.yaml) and the config hash are frozen in registry.lock before the validation
segment is run; the final segment runs once. Reports render from a JSON-able run summary.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

SEGMENTS = ('train', 'validation', 'final')
GUARDED = ('validation', 'final')

COVER_ITEMS = [
    'Data: survivorship bias before 2025-03-18 — the universe is the names in index_tickers today, '
    'not point-in-time index membership',
    'Data: prices come from a dividend-adjusted source and are restored to raw prices per fetch time '
    '(restoration spot-checked against Yahoo on 30 tickers)',
    'Data: point-in-time coverage of 99% is untestable without a point-in-time universe',
    'Strategy: no earnings filter — the ENTRY-05 / EXIT-05 earnings rules are untested',
    'Strategy: entry day resolved from XNAS 1-minute bars (Nasdaq venue only; daily-open proxy when bars are '
    'missing); ORH and RVOL only as registered variants; spread, quote age and 15 s cancel untested',
    'Portfolio: not modelled — 0.05 × last-minute volume, broker settlement; half-day sessions not applied',
]


class RunGuardError(RuntimeError):
    """A run was refused by the registry guards."""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_can_run(segment: str, runs_dir: Path, lock_path: Path, registry_path: Path, cfg_hash: str) -> None:
    """Raise RunGuardError unless `segment` may run now."""
    if segment not in SEGMENTS:
        raise RunGuardError(f'unknown segment {segment!r}; expected one of {SEGMENTS}')
    if segment not in GUARDED:
        return
    if not lock_path.exists():
        raise RunGuardError(f'{segment} needs a frozen registry: run with --freeze first')
    lock = json.loads(lock_path.read_text())
    if lock['registry_sha256'] != _sha256(registry_path):
        raise RunGuardError('experiments registry changed since it was frozen')
    if lock['config_hash'] != cfg_hash:
        raise RunGuardError('config hash differs from the frozen one')
    if segment == 'final' and any(runs_dir.glob('final-*')):
        raise RunGuardError('the final segment runs once and already has results')


def freeze(lock_path: Path, registry_path: Path, cfg_hash: str, runs_dir: Path) -> None:
    """Record the registry and config hashes; refused once validation results exist."""
    if any(runs_dir.glob('validation-*')):
        raise RunGuardError('validation results already exist: the registry can no longer be frozen')
    lock_path.write_text(json.dumps({'registry_sha256': _sha256(registry_path), 'config_hash': cfg_hash}))


def write_final_done(runs_dir: Path, snapshot_sha256: str, commit: str, veto_codes: list[str]) -> Path:
    path = runs_dir / 'final.done'
    path.write_text(json.dumps({'snapshot_sha256': snapshot_sha256, 'commit': commit, 'veto': veto_codes}))
    return path


def verdict_line(codes: list[str]) -> str:
    if codes:
        return f'VERDICT: VETOED ({", ".join(codes)})'
    return 'VERDICT: NOT VETOED — proceed to phase B (paper); not a PRD §13 acceptance'


def _cell(value) -> str:
    if isinstance(value, float):
        return 'n/a' if math.isnan(value) else f'{value:.4g}'
    return str(value)


def md_table(rows: list[dict]) -> str:
    """Markdown table from a list of same-keyed dicts."""
    if not rows:
        return '_none_'
    cols = list(rows[0])
    lines = ['| ' + ' | '.join(cols) + ' |', '|' + '---|' * len(cols)]
    lines += ['| ' + ' | '.join(_cell(r.get(c)) for c in cols) + ' |' for r in rows]
    return '\n'.join(lines)


def render_report(meta: dict, sections: list[tuple[str, str]], veto_codes: list[str]) -> str:
    """Cover (unmet PRD §13 items and provenance), body sections, and the verdict as the last line."""
    head = [f"# Momentum breakout — phase A, {meta['segment']} segment", '',
            f"- snapshot sha256: `{meta['snapshot_sha256']}`", f"- config hash: `{meta['config_hash']}`",
            f"- commit: `{meta['commit']}`"]
    if 'minute_sha256' in meta:
        head.append(f"- minute data sha256: `{meta['minute_sha256']}` ({meta.get('minute_fallbacks', 0)} minute-mode "
                    f"trades on the daily fallback)")
    head += ['', '## PRD §13 items not satisfied', '']
    head += [f'- {item}' for item in COVER_ITEMS]
    body = [part for title, text in sections for part in ('', f'## {title}', '', text)]
    return '\n'.join(head + body + ['', verdict_line(veto_codes), ''])


def report_sections(summary: dict) -> list[tuple[str, str]]:
    """Body sections from a run summary (see _research.summarise)."""
    rules = [{'rule': name, **rule['boot'], **rule['metrics']} for name, rule in summary['rules'].items()]
    sections = [('Funnel', md_table([summary['funnel']])),
                ('Signal level: net R per trade (month-block bootstrap, 95% percentile interval)', md_table(rules)),
                ('Paired differences vs controls (main − control)',
                 md_table([{'control': k, **v} for k, v in summary['paired'].items()])),
                ('Portfolio (PRD §08 limits)', md_table([{'run': k, **v} for k, v in summary['portfolio'].items()])),
                ('Benchmarks', md_table([{'benchmark': k, **v} for k, v in summary['benchmarks'].items()]))]
    for by, rows in summary['groups'].items():
        sections.append((f'Main rule by {by}', md_table(rows)))
    sections.append(('Matched controls — descriptive only, not used in the verdict', md_table([summary['matched']])))
    return sections


# --- research program (docs/superpowers/specs/2026-12-03-momentum-research-program-design.md) ---

def freeze_program(lock_path: Path, registry_path: Path, cfg_hash: str, commit: str, minute_sha256: str,
                   develop_summary: dict, done_path: Path) -> None:
    """Lock the registry, config, code and minute data with the rule the holdout will run; refused afterwards."""
    if done_path.exists():
        raise RunGuardError('the holdout already ran: the program can no longer be frozen')
    lock_path.write_text(json.dumps({'registry_sha256': _sha256(registry_path), 'config_hash': cfg_hash,
                                     'commit': commit, 'minute_sha256': minute_sha256,
                                     'holdout_point': develop_summary['holdout_point'],
                                     'holdout_filters': develop_summary['holdout_filters']}, indent=2))


def check_holdout(lock_path: Path, registry_path: Path, cfg_hash: str, done_path: Path) -> dict:
    """The frozen lock, or RunGuardError unless the holdout may run now."""
    if not lock_path.exists():
        raise RunGuardError('the holdout needs a frozen program: run with --freeze first')
    lock = json.loads(lock_path.read_text())
    if lock['registry_sha256'] != _sha256(registry_path):
        raise RunGuardError('program registry changed since it was frozen')
    if lock['config_hash'] != cfg_hash:
        raise RunGuardError('config hash differs from the frozen one')
    if done_path.exists():
        raise RunGuardError('the holdout runs once and already has results')
    return lock


def write_holdout_done(done_path: Path, result: dict) -> None:
    done_path.write_text(json.dumps(result, default=str))


def _boot_cell(boot: dict) -> str:
    return f"{_cell(boot['mean'])} [{_cell(boot['lo95'])}, {_cell(boot['hi95'])}] ({boot['months']} months)"


def _tier_rows(tiers: dict) -> list[dict]:
    rows = []
    for tier, rules in tiers.items():
        for rule, ev in rules.items():
            conc = ev.get('concentration') or {}
            rows.append({'tier': tier, 'rule': rule, 'outcome': ev['outcome'], 'codes': ', '.join(ev['codes']),
                         'mean R [95%]': _boot_cell(ev['boot']), 'trades': conc.get('trades', 0),
                         'without top 2': conc.get('mean_without_top2', float('nan')),
                         'R per month': conc.get('r_per_month', float('nan'))})
    return rows


def _env_rows(tiers: dict) -> list[dict]:
    return [{'tier': tier, 'environment': env, **v} for tier, rules in tiers.items()
            for env, v in rules['selected']['environments'].items()]


def _filter_rows(filters: dict) -> list[dict]:
    return [{'filter': k, 'mean diff': v['mean'], 'lo95': v['lo95'], 'hi95': v['hi95'], 'p': v['p'],
             **({'R/month diff': v['month_mean'], 'R/month lo95': v['month_lo95'], 'R/month hi95': v['month_hi95'],
                 'R/month p': v['month_p']} if 'month_mean' in v else {}),
             'Holm pass': v.get('holm_pass', '')} for k, v in filters.items()]


def _filters_title(test: dict) -> str:
    months = 'all walk-forward' if test['months'] == 'all' else 'confirmatory'
    return f"Filters, {months} months (Holm on {'R per month' if test['metric'] == 'per_month' else 'R per trade'})"


def write_tables(tables: dict, out: Path) -> None:
    """Each non-empty table as <name>.parquet; Period months stored as text (parquet has no Period type)."""
    for name, frame in tables.items():
        if len(frame):
            frame.astype({'month': str} if 'month' in frame else {}).to_parquet(out / f'{name}.parquet', index=False)


def render_program_report(summary: dict, meta: dict) -> str:
    """The development report: tiers labelled, every grid point, filters with Holm, environments, caveats."""
    head = ['# Momentum breakout — research program, development run', '',
            f"- snapshot sha256: `{meta['snapshot_sha256']}`", f"- config hash: `{meta['config_hash']}`",
            f"- commit: `{meta['commit']}`", f"- minute data sha256: `{meta['minute_sha256']}`",
            f"- trades without matching minute bars (excluded from every comparison): {summary['proxy_trades']}", '',
            'Evidence tiers: **development** = test months before 2023-08 (inspected in Phase A; reported, never '
            'decisive); **confirmatory** = later test months (and the holdout).', '', f"_{summary['survivorship']}_"]
    sections = [
        ('Verdict by tier (chosen rule and B0)', md_table(_tier_rows(summary['tiers']))),
        ('Market environments (chosen rule)', md_table(_env_rows(summary['tiers']))),
        ('Fold picks (plateau, training data only)', md_table([{'fold': f['fold_id'], 'test': f"{f['test_lo'][:10]}"
                                                               f" … {f['test_hi'][:10]}", 'tier': f['tier'],
                                                               **f['pick']} for f in summary['folds']])),
        (_filters_title(summary.get('filter_test', {'months': 'confirmatory', 'metric': 'per_trade'})),
         md_table(_filter_rows(summary['filters']))),
        ('R per month by environment, each arm (same months)',
         md_table([{'arm': k, **v} for k, v in summary.get('filters_env', {}).items()])),
        ('Filters, development months (not decisive)', md_table(_filter_rows(summary['filters_development']))),
        ('Controls vs chosen rule, both entered on daily bars, confirmatory months', md_table(_filter_rows(summary['controls']))),
        ('Every grid point, out of sample', md_table(summary['grid'])),
        ('Frozen for the holdout', f"holdout point: `{summary['holdout_point']}`; filters: "
                                   f"{summary['holdout_filters'] or 'none'}"),
        ('Interpretations (ours, not quoted)', '\n'.join(f'- {i}' for i in summary['interpretations'])),
    ]
    body = [part for title, text in sections for part in ('', f'## {title}', '', text)]
    return '\n'.join(head + body + [''])
