# Breakout-health gate (program v2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans (inline, user-approved).

**Goal:** Test two pre-registered entry gates (breakout health, QQQ 10/20) on the walk-forward, on R per month.

**Architecture:** Gates are new regime modes, so `FilterSpec(regime=...)`, `filter_table` and `holdout_config`
carry them unchanged. Health is a per-session Series on `Universe`, built once from B0 daily-entry trades.

**Tech Stack:** Python 3.12/3.14, pandas, unittest (`test/run.sh`).

**Spec:** docs/superpowers/specs/2026-12-04-momentum-breakout-health-design.md

## Global Constraints

- window 20 sessions, threshold 0, QQQ SMA 10/20, slope over 5 sessions — constants, not registry knobs.
- v1 registry and its results must reproduce unchanged (defaults of `filter_test`).
- Tests never touch production Mongo; no new data purchase.

## Review Focus

- Look-ahead: health at d must not use any exit or close after d (test: a trade's later collapse does not change d).
- Empty window → gate closed (test).
- Holdout with the health gate must compute health from the holdout universe (test).
- Per-month metric counts zero-trade months as 0 (test).

---

### Task 1: gates

**Files:** Create `dataminer/momentum/_gates.py`; modify `_research.py` (Universe.health, regime_filter);
`_program.py` (REGIMES). Test: `test/test_momentum_gates.py`.

**Produces:** `HEALTH_WINDOW = 20`; `breakout_health(pairs: Pairs, sessions, window=HEALTH_WINDOW) -> pd.Series`;
`qqq_fast_ok(qqq: DataFrame, day) -> bool`; `with_health(u, cfg, lo, hi) -> Universe`;
`regime_filter(u, 'health' | 'qqq_fast')`.

Tests: health = mean of marks; closed trades realised; later collapse invisible; empty → NaN → closed;
qqq_fast on a rising and a falling series; regime 'health' without `u.health` raises.

### Task 2: per-month test, filter_test settings, develop/holdout wiring, report

**Files:** `_validate.py` (`paired_month_test`), `_program.py` (`FilterTest`), `_walkforward.py`
(`filter_increments` adds `month_*` keys), `_program_run.py` (health in develop/holdout, months by setting,
Holm on metric, per-env R/month), `_runner.py` (report columns). Tests in the matching test files.

### Task 3: program_v2.yaml and the development run

`examples/momentum_validation/program_v2.yaml` = v1 with filters {health, qqq_fast} and
`filter_test: {months: all, metric: per_month}`. Run `program.py --registry program_v2.yaml --out
~/miner-data/momentum-program-v2 --develop`. Report to the user; stop before any freeze.
