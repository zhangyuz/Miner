# Momentum Breakout Phase B (trend leaders) Implementation Plan — SUPERSEDED, do not execute

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Test, under a pre-registered bar, whether the breakout traded as its author describes (ORH30 entry, no index
filter) makes money when restricted to price-defined trend leaders.

**Architecture:** First principles: everything Phase B pre-registers lives in its registry file
(`experiments_b.yaml`): the base config, the verdict, the minute-coverage threshold, the report label. The runner
reads them instead of Phase A's hard-coded defaults, so the freeze lock covers every decision. The trend filter is a
pure predicate on (bars, t), switched per rule by `MomentumConfig.trend_filter` and applied to that rule's setups.

**Tech Stack:** Python 3.14 (pandas 3) and 3.12 (pandas 2.3), unittest via `DataMiner/test/run.sh`, PyYAML,
Databento (existing minute store), read-only MongoDB `mongogo` for the snapshot.

**Spec:** `docs/superpowers/specs/2026-12-03-momentum-phase-b-trend-leaders-design.md` (Phase A spec
`docs/superpowers/specs/2026-12-02-momentum-breakout-design.md` stays authoritative where Phase B is silent).

## Global Constraints

- Trend leader on signal day t: `close > SMA50 > SMA200`; `SMA200[t] > SMA200[t−21]`; `close ≥ 0.75 × max(high, 252)`;
  `close ≥ 1.30 × min(low, 252)`; 252 present sessions, no forward fill.
- Exactly three registered rules: `main`, `no_trend_filter`, `trend_daily_entry`. Thresholds fixed now.
- Base config: `orh_minutes: 30`, `fill: trigger`; main regime `off`; controls share main's entry and regime.
- Validation bar: main lo95 > 0 **and** main − no_trend_filter paired mean > 0 **and** main 2× costs mean > 0.
  Same bar on final. No trade-count veto; report the detectable effect (bootstrap half-width, R).
- Guard on validation/final: refuse if any entry day was never bought, or any registered rule has < 95% of its
  trades resolved from minute bars. Controls are not guarded.
- Databento: remaining approved budget $1.93; any spend above it needs the user's OK.
- Read-only production Mongo (127.0.0.1:27017, `mongogo`); tests never touch it. Never read `Deploy/.env` or
  `~/.config/databento/key`; never print secrets.
- Freeze, validation and final each need the user's go-ahead; final runs once and only after validation passes.
- Tests green on `miner314` and `miner` (3.12). TDD; CRAP < 10 (crapper); dryer; mutator survivors killed or ruled.

## Review Focus

1. A ticker with fewer than 252 sessions (IPO inside the year) — not a leader, no crash. Test: Task 1
   `test_short_history_is_not_a_leader`.
2. A missing session inside the 252-session window — not a leader (no forward fill). Test: Task 1
   `test_missing_session_in_window_is_not_a_leader`.
3. A segment where `main` or `no_trend_filter` has no trades — verdict fails with codes, no crash. Test: Task 4
   `test_empty_rule_fails_every_check`.
4. A typo in `base_config` — the run refuses, naming the key, before any work. Test: Task 3
   `test_unknown_base_config_key_is_refused`.
5. Controls accidentally guarded or counted in coverage — only registered rules count. Test: Task 5
   `test_controls_do_not_count`.

---

### Task 1: Trend-leader predicate

**Files:**
- Modify: `DataMiner/dataminer/momentum/_features.py` (SMA_WINDOWS, add `hi252`, `lo252`)
- Modify: `DataMiner/dataminer/momentum/_config.py` (`trend_filter: bool = False`)
- Create: `DataMiner/dataminer/momentum/_trend.py`
- Test: `DataMiner/test/test_momentum_trend.py`

**Interfaces:**
- Produces: `add_features` adds `sma200`, `hi252` (rolling 252 max of `high`), `lo252` (rolling 252 min of `low`),
  NaN unless all 252 present. `is_trend_leader(bars: DataFrame, t: int) -> bool` in `_trend.py`;
  constants `TREND_WINDOW = 252`, `SMA200_RISE_LAG = 21`, `NEAR_HIGH = 0.75`, `ABOVE_LOW = 1.30`.

- [ ] **Step 1: Write the failing tests** — helper `leader_bars(n=300)`: a steady uptrend through `add_features`
  (close rising 0.3%/day, high = close×1.01, low = close×0.99) whose last row passes all four conditions.

```python
def test_steady_uptrend_is_a_leader(self):
    self.assertTrue(is_trend_leader(leader_bars(), 299))

def test_each_condition_alone_rejects(self):
    for name, edit in (('below_sma50', below_sma50), ('sma50_below_sma200', flatten_then_drop),
                       ('sma200_falling', falling_long_term), ('far_from_high', crash_35pct),
                       ('near_low', base_only_20pct_above_low)):
        with self.subTest(name):
            self.assertFalse(is_trend_leader(edit(leader_bars()), 299))

def test_bounds_are_inclusive_for_high_and_low(self):  # close == 0.75 × hi252 and == 1.30 × lo252 pass
def test_sma200_equal_to_21_sessions_ago_is_not_rising(self):
def test_short_history_is_not_a_leader(self):            # 251 rows → False, no exception
def test_missing_session_in_window_is_not_a_leader(self):  # one NaN row inside the window → False
```

- [ ] **Step 2: Run** `PYTHON=$PY DataMiner/test/run.sh test_momentum_trend` — Expected: ImportError (`_trend`).
- [ ] **Step 3: Implement** the features and `is_trend_leader` (NaN anywhere in the four inputs → False).
- [ ] **Step 4: Run** `test_momentum_trend test_momentum_features` — Expected: OK.
- [ ] **Step 5: Commit** `feat(momentum): trend-leader predicate (phase B)`.

### Task 2: Per-rule trend filtering and the trend-restricted control

**Files:**
- Modify: `DataMiner/dataminer/momentum/_research.py` (`rule_pairs`, `_control_setups`)
- Test: `DataMiner/test/test_momentum_runner.py`

**Interfaces:**
- Consumes: `is_trend_leader` (Task 1), `MomentumConfig.trend_filter`.
- Produces: `trend_setups(setups: list[Setup], panel: dict[str, DataFrame]) -> list[Setup]` (keeps setups whose
  ticker is a leader at `setup.t`). `rule_pairs` filters main's and each ablation's setups by its own config's
  `trend_filter`; control name `rs_trend_leaders` = rs_trend setups through `trend_setups`.

- [ ] **Step 1: Write the failing tests** (reuse the Pipeline fixture universe; make one ticker a leader and one not):

```python
def test_trend_filter_applies_to_that_rule_only(self):
    pairs, _, _ = rule_pairs(u, cfg, registry_with({'leaders': {'config': {'trend_filter': True}}}), lo, hi)
    self.assertEqual({t.ticker for _, t in pairs['leaders']}, {'LEAD'})
    self.assertEqual({t.ticker for _, t in pairs['main']}, {'LEAD', 'LAG'})

def test_rs_trend_leaders_control_keeps_leaders_only(self):
    self.assertTrue(all(is_trend_leader(u.panel[s.ticker], u.panel[s.ticker].index.get_loc(s.t))
                        for s in _control_setups('rs_trend_leaders', u, cfg, lo, hi)))
```

- [ ] **Step 2: Run** `test_momentum_runner` — Expected: KeyError/NameError for the new names.
- [ ] **Step 3: Implement** `trend_setups`, the per-rule filter and the control.
- [ ] **Step 4: Run** `test_momentum_runner` — Expected: OK.
- [ ] **Step 5: Commit** `feat(momentum): per-rule trend filter and rs_trend_leaders control`.

### Task 3: Registry-driven base config, phase label and the Phase B registry

**Files:**
- Modify: `DataMiner/dataminer/momentum/_config.py`, `_runner.py` (report title)
- Modify: `DataMiner/examples/momentum_validation/run.py`, `fetch_minutes.py`
- Create: `DataMiner/examples/momentum_validation/experiments_b.yaml`
- Test: `DataMiner/test/test_momentum_runner.py`

**Interfaces:**
- Produces: `base_config(registry: dict) -> MomentumConfig` (`MomentumConfig(**registry.get('base_config', {}))`;
  unknown key → `ValueError` naming it). `render_report` title `# Momentum breakout — phase {meta.get('phase','A')},
  {segment} segment`; `meta['phase'] = registry.get('phase', 'A')`. Both CLIs build `cfg = base_config(registry)`
  before hashing; Phase B output dir `~/miner-data/momentum-b` (`--out`).
- `experiments_b.yaml` (exact):

```yaml
version: 1
phase: B
sample_start: 2018-05-01
base_config: {orh_minutes: 30, fill: trigger}
main: {stop_mode: minute, regime: 'off', config: {trend_filter: true}}
verdict: phase_b
filter_baseline: no_trend_filter
min_minute_share: 0.95
controls: [donchian_20, donchian_55, rs_trend, rs_trend_leaders, spy_buy_hold, cash]
ablations:
  no_trend_filter: {config: {trend_filter: false}}
  trend_daily_entry: {config: {trend_filter: true, orh_minutes: 0, fill: emax}}
cost_mult: [1, 2]
n_boot: 10000
seed: 0
```

  Main's own `config` (here `trend_filter: true`) applies on top of `base_config` for `main` and `main_cost2x`;
  ablation configs apply on top of `base_config` (not of main's config).

- [ ] **Step 1: Write the failing tests**

```python
def test_base_config_defaults_and_overrides(self):
    self.assertEqual(base_config({}), MomentumConfig())
    self.assertEqual(base_config({'base_config': {'orh_minutes': 30, 'fill': 'trigger'}}).orh_minutes, 30)

def test_unknown_base_config_key_is_refused(self):
    with self.assertRaisesRegex(ValueError, 'orh_minute'):
        base_config({'base_config': {'orh_minute': 30}})

def test_main_config_applies_to_main_only(self):  # main trend_filter, ablation without it sees base config
def test_report_title_names_the_phase(self):       # meta phase 'B' → '# Momentum breakout — phase B, train segment'
def test_phase_b_registry_loads(self):              # yaml in examples parses; base_config(...) valid; 3 rules
```

- [ ] **Step 2: Run** `test_momentum_runner` — Expected: ImportError `base_config`.
- [ ] **Step 3: Implement**; wire both CLIs; add `experiments_b.yaml`.
- [ ] **Step 4: Run** the full momentum list on `miner314` — Expected: OK (Phase A registry unchanged in behaviour).
- [ ] **Step 5: Commit** `feat(momentum): registry-driven base config and phase-B registry`.

### Task 4: Phase B verdict and power report

**Files:**
- Modify: `DataMiner/dataminer/momentum/_validate.py`, `_research.py` (`run_segment`), `_runner.py` (report)
- Test: `DataMiner/test/test_momentum_validate.py`, `test_momentum_runner.py`

**Interfaces:**
- Produces: `phase_b_verdict(main: dict, main_2x: dict, vs_baseline: dict) -> list[str]` with codes, in order,
  `negative_lo95` (lo95 ≤ 0), `no_gain_vs_no_trend_filter` (mean ≤ 0), `cost_2x` (mean ≤ 0); NaN fails each.
  `detectable_r(boot: dict) -> float` = (hi95 − lo95) / 2. `run_segment` with `registry['verdict'] == 'phase_b'`
  adds `paired['vs_no_trend_filter']` (paired_diff main vs `registry['filter_baseline']`), uses `phase_b_verdict`,
  and puts `power = {rule: detectable_r(boot)}` for main and the two ablations in the result; the report renders a
  "Power" section. Without `verdict` the Phase A `veto` path is unchanged.

- [ ] **Step 1: Write the failing tests**

```python
def test_phase_b_passes_only_when_all_three_hold(self):
    ok = {'mean': 0.3, 'lo95': 0.05, 'hi95': 0.6}
    self.assertEqual(phase_b_verdict(ok, {'mean': 0.1}, {'mean': 0.2}), [])
    self.assertEqual(phase_b_verdict(ok | {'lo95': 0.0}, {'mean': 0.1}, {'mean': 0.2}), ['negative_lo95'])
    self.assertEqual(phase_b_verdict(ok, {'mean': 0.0}, {'mean': -0.1}), ['no_gain_vs_no_trend_filter', 'cost_2x'])

def test_empty_rule_fails_every_check(self):
    nan = {'mean': float('nan'), 'lo95': float('nan'), 'hi95': float('nan')}
    self.assertEqual(phase_b_verdict(nan, nan, nan), ['negative_lo95', 'no_gain_vs_no_trend_filter', 'cost_2x'])

def test_detectable_r_is_the_half_width(self):
    self.assertAlmostEqual(detectable_r({'lo95': -0.2, 'hi95': 0.4}), 0.3)

def test_run_segment_uses_the_registered_verdict(self):  # registry verdict phase_b → result has vs_no_trend_filter, power
```

- [ ] **Step 2: Run** `test_momentum_validate test_momentum_runner` — Expected: ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** both modules — Expected: OK.
- [ ] **Step 5: Commit** `feat(momentum): phase-B verdict and power report`.

### Task 5: Minute-coverage guard per registered rule

**Files:**
- Modify: `DataMiner/dataminer/momentum/_research.py` (replace `fallback_count`), `examples/momentum_validation/run.py`
- Test: `DataMiner/test/test_momentum_runner.py`

**Interfaces:**
- Produces: `minute_shares(result: dict, registry: dict) -> dict[str, float]` — share of `entry_basis == 'minute'`
  for `main`, `main_cost2x` and each ablation run in minute mode (controls excluded; a rule with no trades → 1.0).
  `guard_refusal(never_bought: int, shares: dict[str, float], min_share: float) -> str | None`.
  `run.py`: `min_share = registry.get('min_minute_share', 1.0)`; guarded segments return 3 when `guard_refusal`
  is not None; meta records `minute_shares`. `fallback_count` and its tests are removed (one decision, one place).

- [ ] **Step 1: Write the failing tests**

```python
def test_shares_of_registered_minute_rules(self):  # main 0.5 (minute, daily); daily_open ablation absent
def test_controls_do_not_count(self):              # donchian_20 all 'daily' → not in the dict
def test_refusal_reasons(self):
    self.assertIsNone(guard_refusal(0, {'main': 0.96}, 0.95))
    self.assertIn('never bought', guard_refusal(2, {'main': 1.0}, 0.95))
    self.assertIn('main 94.0%', guard_refusal(0, {'main': 0.94}, 0.95))
```

- [ ] **Step 2: Run** `test_momentum_runner` — Expected: ImportError.
- [ ] **Step 3: Implement**; update `run.py` and the report header (shares instead of the fallback count).
- [ ] **Step 4: Run** the full momentum list on both Pythons; crapper (CRAP < 10), dryer, mutator on
  `_trend.py _research.py _validate.py` — Expected: OK; survivors killed or ruled in the ledger.
- [ ] **Step 5: Commit** `feat(momentum): minute-coverage guard per registered rule`.

### Task 6: Snapshot, data and the descriptive train run (user checkpoint)

- [ ] **Step 1:** Rebuild the snapshot (read-only Mongo):
  `PYTHONPATH=$(pwd):../Detonator $PY examples/momentum_validation/build_snapshot.py` from `DataMiner`.
  Expected: new `snapshot-<hash>.parquet`, summary with `restore_failed_dollar_share` ≈ 0.
- [ ] **Step 2:** Dry run `fetch_minutes.py --snapshot <new> --registry examples/momentum_validation/experiments_b.yaml`.
  Expected: a cost estimate. If ≤ $1.93 run with `--buy --budget 1.93`; otherwise stop and ask the user.
- [ ] **Step 3:** `run.py --snapshot <new> --registry .../experiments_b.yaml --out ~/miner-data/momentum-b --segment train`.
  Expected: report titled phase B with Power section; verdict line shown but **descriptive only**.
- [ ] **Step 4:** Report the train results to the user in Chinese. Stop: freeze needs approval.

### Task 7: Freeze, validation and results (each step on the user's go-ahead)

- [ ] **Step 1 (approval):** `run.py ... --freeze`; commit `chore(momentum): freeze phase-B registry <hash>`.
- [ ] **Step 2 (approval):** `--segment validation`, once. Expected: verdict line under the Phase B bar.
- [ ] **Step 3:** Write `docs/plans/2026-12-xx-momentum-phase-b-results.md` (summary, no trade lists); commit
  `docs(momentum): phase-B results`. Final segment only if validation passed and the user says go.
