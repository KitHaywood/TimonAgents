# Research Environment

This directory is the strategy research sandbox for TimonSignalLab. It is where new signal blends, allocator configurations, risk management policies, and universe compositions are explored, swept, scored, and validated **before** anything touches production.

Production code lives in the parent directory and is documented separately. This README covers only the research workflow.

---

## Table of Contents

1. [Architecture Overview](#1-architecture-overview)
2. [Directory Structure](#2-directory-structure)
3. [Shared Components](#3-shared-components)
4. [The Sweep Harness](#4-the-sweep-harness)
5. [The Sensitivity Framework](#5-the-sensitivity-framework)
6. [Writing a New Sweep Script](#6-writing-a-new-sweep-script)
7. [Walkthrough: Running a Parameter Sweep](#7-walkthrough-running-a-parameter-sweep)
8. [Walkthrough: Running a Sensitivity Sweep](#8-walkthrough-running-a-sensitivity-sweep)
9. [Walkthrough: Changing a Signal and Testing It](#9-walkthrough-changing-a-signal-and-testing-it)
10. [Scoring and Targets](#10-scoring-and-targets)
11. [Universe Variants](#11-universe-variants)
12. [Environment Variables and Knobs](#12-environment-variables-and-knobs)
13. [Relationship to Production](#13-relationship-to-production)
14. [Diagnostic and Validation Tools](#14-diagnostic-and-validation-tools)
15. [Testing](#15-testing)
16. [Historical Findings](#16-historical-findings)

---

## 1. Architecture Overview

Every research run follows the same pipeline:

```
Config grid  →  Harness (data load + multiprocessing)  →  BacktestEngine  →  Metrics  →  CSV + Summary
```

A run script provides two things:

1. **`build_configs()`** — returns a list of `(label, config_dict)` tuples defining the parameter grid.
2. **`make_engine(price_store, indicator_data, universe, cfg)`** — wires up a `BacktestEngine` from a single config dict.

Everything else — loading price data, precomputing indicators, spawning worker processes, collecting results, saving CSVs, printing summary tables — is owned by `harness.py`.

For sensitivity analysis (e.g., "what happens if I swap the universe?"), the `sensitivity.py` module runs the **same** config grid under two different factor variants and produces paired delta reports.

---

## 2. Directory Structure

```
research/
├── README.md                  ← you are here
├── __init__.py
│
├── components/                ← shared building blocks (DRY)
│   ├── __init__.py
│   ├── presets.py             ← signal weight dicts, date ranges, champion config
│   ├── signals.py             ← MomFilterSignalEngine and future signal variants
│   ├── risk.py                ← make_rm() — standard 3-layer RM stack builder
│   ├── allocators.py          ← score_weighted(), vol_parity() config builders
│   ├── scoring.py             ← SweepTargets dataclass, DEFAULT_TARGETS, gap scoring
│   ├── metrics.py             ← classify_regime_days(), exposure_stats(), extract_result_row()
│   └── universes.py           ← baseline_universe(), universe_v1_vxx(), universe_v2_lean()
│
├── harness.py                 ← SweepHarness — universal sweep runner
├── sensitivity.py             ← FactorSweep — paired baseline vs variant comparison
├── sweep.py                   ← legacy sweep harness (pre-refactor, CLI-driven)
│
├── runs/                      ← active run scripts (one per research generation)
│   ├── run_gen32.py           ← Gen32 champion sweep (original)
│   ├── run_gen33.py           ← Gen33 signal weight exploration
│   ├── run_gen34a.py          ← Gen34A allocator flattening (original)
│   ├── run_gen34a_v2.py       ← Gen34A refactored to use harness (proof-of-concept)
│   ├── run_gen34b.py          ← Gen34B reactive rebalancing
│   ├── run_gen34c.py          ← Gen34C trail trimming
│   ├── run_sensitivity_universe_v1.py  ← first factor sweep (universe V1: VXX)
│   └── results/               ← output CSVs from completed runs
│       ├── gen32_conviction_tilt_*.csv
│       ├── gen34a_alloc_rm_*.csv
│       └── ...
│
├── archive/
│   └── runs/                  ← 44 archived pre-gen32 run scripts (read-only reference)
│
├── reference/                 ← reference implementations and audit docs
│   ├── BACKTEST_AUDIT_FINDINGS.md
│   ├── alpha_signals_ref.py
│   ├── multiscale_d2_ref.py
│   └── multiscale_pacman_ref.py
│
├── md_checkpoints/            ← research session checkpoints
│
├── diagnose_dd.py             ← drawdown investigation tool
├── diagnose_signal.py         ← signal quality diagnostic
├── validate_accounting.py     ← trade P&L vs equity curve reconciliation
├── test_penalty_box.py        ← BDD tests for penalty box behaviour
│
├── FINDINGS.md                ← 210K+ words of research findings (Gen1 → Gen32)
└── PLAN.md                    ← current research plan and objectives
```

---

## 3. Shared Components

All reusable research code lives in `components/`. Run scripts import from here instead of duplicating definitions.

### `presets.py` — Constants and signal weight presets

Centralised source of truth for values shared across all runs.

| Constant | Value | Description |
|----------|-------|-------------|
| `START` | `"2006-01-01"` | Backtest start date |
| `END` | `"2024-12-31"` | Backtest end date |
| `OOS_START` | `"2016-01-01"` | Out-of-sample start |
| `INITIAL_NAV` | `1,000,000` | Starting portfolio value |
| `PERIODS` | Full + OOS | Standard evaluation periods |

**Signal weight presets** (all sum to 1.0):

| Preset | Momentum | Pacman | Mario | EWLSR | TrendPersist | VolD2 | Notes |
|--------|----------|--------|-------|-------|--------------|-------|-------|
| `SIG_V3_BASE` | 0.45 | 0.15 | 0.10 | 0.10 | 0.10 | 0.10 | Gen32 champion (6 signals) |
| `SIG_G29` | 0.60 | 0.20 | 0.10 | 0.10 | 0.00 | 0.00 | Gen29 champion (4 signals) |
| `SIG_V3_MOM_HEAVY` | 0.50 | 0.15 | 0.05 | 0.10 | 0.10 | 0.10 | Momentum-tilted |
| `SIG_V3_PERSIST_HEAVY` | 0.35 | 0.10 | 0.05 | 0.10 | 0.25 | 0.15 | Trend persistence tilted |
| `SIG_V3_VOL_D2_HEAVY` | 0.35 | 0.10 | 0.05 | 0.10 | 0.15 | 0.25 | Vol deceleration tilted |
| `SIG_V3_CREATIVE` | 0.30 | 0.10 | 0.05 | 0.05 | 0.25 | 0.25 | Experimental blend |
| `SIG_V3_EWLSR_PLUS` | 0.40 | 0.15 | 0.05 | 0.15 | 0.10 | 0.15 | EWLSR-tilted |

`GEN32_CHAMPION` is a complete config dict for the current production champion — useful as a baseline reference or starting point for new sweeps.

### `signals.py` — Signal engine classes

Contains `MomFilterSignalEngine`, a `SignalEngine` subclass that adds two momentum-based filters on top of the base composite signal:

1. **`require_abs_positive`** — hard filter: exclude tickers with 252d raw return ≤ 0.
2. **`min_mom_threshold`** — hard gate: exclude tickers with momentum below a floor value (using the engine's lookback/skip settings).

This class was previously copy-pasted across 4+ run scripts. Now it lives here once.

To create a new signal variant, subclass `MomFilterSignalEngine` (or `SignalEngine` directly) in this file.

### `risk.py` — RM stack builder

Two RM stack builders are available:

**`make_rm()`** — Standard 3-layer stack:
```python
CompositeRM([AdaptivePositionRM, D2ReversalRM, RegimeFilterRM])
```

**`make_softrail_rm()`** — SoftTrail variant with partial exits:
```python
CompositeRM([AdaptiveSoftTrailPositionRM, D2ReversalRM, RegimeFilterRM])
```

**Key difference:** SoftTrail uses `AdaptiveSoftTrailPositionRM` which supports `trail_trim_pct < 1.0` for partial trail exits. Trail exits do **NOT** trigger penalty box (engine.py excludes `"trail"` in exit reason), allowing immediate re-entry on next rebalance.

All parameters have Gen32 defaults. Key parameters:

| Parameter | Default (make_rm) | Default (make_softrail_rm) | Description |
|-----------|-------------------|----------------------------|-------------|
| `stop` | -0.04 | -0.04 | Flat stop-loss |
| `hurdle` | 0.03 | 0.03 | HWM hurdle before trailing activates |
| `trail` | -0.03 | -0.03 | Trail stop from HWM |
| `tighten_deg` | 0.40 | 0.40 | Regime tightening (degraded) |
| `tighten_bad` | 0.20 | 0.20 | Regime tightening (bad) |
| `size_mult_bad` | 0.50 | 0.50 | Position size multiplier in bad regime |
| `trail_trim_pct` | 1.0 | **0.5** | Trail trim percentage (1.0 = full exit, 0.5 = sell 50%) |
| `er_threshold` | 0.4 | 0.4 | D2 reversal efficiency ratio threshold |
| `min_hold_days` | 3 | 3 | Minimum holding period |

**Penalty Box Behavior:**
- **Stop-loss exits** → trigger penalty box (14-day cooldown)
- **D2 reversal exits** → trigger penalty box (14-day cooldown)
- **Trail exits** → **NO penalty box** (immediate re-entry allowed)
- **Regime exits** → no penalty box
- **Signal exits** → no penalty box

### `allocators.py` — Allocator config builders

Shorthand factories that return config dicts ready for `build_allocator()`:

- **`score_weighted(conc, vol_blend, max_position_pct, min_pos, ...)`** — ScoreWeighted allocator. Gen32 default: `conc=2.0, vol_blend=0.2, mpp=0.15, min_pos=10, invest=0.95`.
- **`vol_parity(max_pos, target_vol_pct, normalise, ...)`** — VolParity allocator. Gen29 default: `normalise=False, target_vol_pct=0.020`.

### `scoring.py` — Multi-objective scoring

`SweepTargets` is a dataclass defining the performance targets all sweeps evaluate against:

| Target | Default | Weight | Description |
|--------|---------|--------|-------------|
| `ann_pct` | 22.0% | 3.0 | Annualised return |
| `mdd_pct` | -12.0% | 2.0 | Max drawdown (must be ≥ this) |
| `avg_pos_good` | 12.0 | 1.5 | Avg positions in good regime |
| `avg_hold` | 15.0d | 1.0 | Avg holding period |
| `avg_exp` | 70.0% | 0.5 | Avg gross exposure |

Methods:
- **`score_row(r)`** — gap score (lower = better). Returns 0.0 when all targets met.
- **`meets_all(r)`** — True if every target is satisfied.
- **`meets_primary(r)`** — True if Ann% and MDD targets are met (the two most important).
- **`target_summary()`** — human-readable string for printing in headers.

`DEFAULT_TARGETS` is the standard instance used by the harness and sensitivity framework. You can override it for a specific sweep:

```python
from research.components.scoring import SweepTargets

conservative_targets = SweepTargets(ann_pct=18.0, mdd_pct=-8.0, avg_pos_good=15.0)
harness = SweepHarness(..., targets=conservative_targets)
```

### `metrics.py` — Metric extraction

Three functions:

- **`classify_regime_days(daily_df, price_store)`** — computes average position count in good regime (SPY > 200d MA) vs all regimes. Returns `(avg_pos_good, avg_pos_all, pct_good_days)`.
- **`exposure_stats(daily_df)`** — computes `(avg_exposure_pct, min_exposure_pct, max_exposure_pct)` from gross exposure and NAV columns.
- **`extract_result_row(cfg_label, period_name, result, price_store, start, end, elapsed)`** — extracts the canonical set of columns for all sweep CSVs. This is the single function that standardises what every result row contains.

### `universes.py` — Universe variants

Factory functions that build `Universe` instances with different defensive ETF sets:

| Factory | Defensives | Changes vs Baseline |
|---------|-----------|-------------------|
| `baseline_universe()` | Production set (10 ETFs) | — |
| `universe_v1_vxx()` | 10 ETFs | Drop IAU (redundant with GLD), add VXX |
| `universe_v2_lean()` | 8 ETFs | Drop IAU and SHY, add VXX |

`UNIVERSE_VARIANTS` is a dict registry for iteration:
```python
from research.components.universes import UNIVERSE_VARIANTS
for name, factory in UNIVERSE_VARIANTS.items():
    universe = factory()
```

---

## 4. The Sweep Harness

`harness.py` contains `SweepHarness` — the universal runner for all parameter sweeps.

### What it owns

1. **Data loading** — calls `load_price_data()` and `precompute_indicators()` once, before any backtests run.
2. **Multiprocessing** — fork-based pool with copy-on-write sharing of large data objects. Worker count controlled by `SWEEP_WORKERS` env var.
3. **Progress printing** — real-time per-run output with ★/✓ markers for target hits.
4. **CSV output** — timestamped CSV saved to `runs/results/`.
5. **Summary tables** — "all targets met", "closest to target (gap score)", and optional per-phase breakdowns.

### Constructor parameters

```python
SweepHarness(
    name="Gen 34A: Allocator Flattening",   # printed in header
    build_configs=build_configs,              # callable → [(label, cfg_dict), ...]
    make_engine=make_engine,                  # callable → BacktestEngine
    periods=PERIODS,                          # [(name, start, end), ...] — default: Full + OOS
    csv_prefix="gen34a_alloc_rm",             # prefix for output CSV filename
    targets=DEFAULT_TARGETS,                  # SweepTargets instance
    results_dir=RESULTS_DIR,                  # output directory
    start=START,                              # data load start date
    end=END,                                  # data load end date
    phase_summaries=[                         # optional per-phase table definitions
        ("B: Allocator flattening", "B_", "avg_pos_good"),
        ("C: RM softening", "C_", "avg_hold"),
    ],
    universe=None,                            # optional Universe override
)
```

### Calling it

```python
harness = SweepHarness(...)
df = harness.run()  # returns the full results DataFrame
```

---

## 5. The Sensitivity Framework

`sensitivity.py` contains `FactorSweep` — for answering "what happens if I change one fundamental component?"

Unlike a regular sweep (which explores a parameter grid under one setup), a **factor sweep** runs the **same** coarse grid under two different setups (baseline vs variant) and produces paired delta analysis.

### What it reports

For each config that appears in both baseline and variant:

1. **Per-config delta table** — Δ Ann%, Δ MDD%, Δ Sharpe, Δ Calmar, Δ PosG, Δ Hold, Δ Exp% for every config.
2. **Systematic shift summary** — median, mean, std, min, max of each delta metric across all configs. Plus "% improved" — what fraction of configs saw a positive change.
3. **Invalidation flags** — configs that met primary targets under baseline but no longer do under the variant. These are regressions.
4. **New opportunities** — configs that did NOT meet targets under baseline but now DO under the variant.

### Constructor parameters

```python
FactorSweep(
    name="Universe V1: add VXX, drop IAU",
    make_engine=make_engine,
    coarse_grid=build_coarse_grid(),           # [(label, cfg_dict), ...]
    baseline_universe=baseline_universe(),      # Universe instance for baseline
    variant_universe=universe_v1_vxx(),         # Universe instance for variant
    baseline_tag="prod",                        # label in output CSV/reports
    variant_tag="v1_vxx",                       # label in output CSV/reports
    periods=PERIODS,
    csv_prefix="sensitivity_universe_v1",
    targets=DEFAULT_TARGETS,
)
```

### Calling it

```python
sweep = FactorSweep(...)
df = sweep.run()        # runs both factors, prints deltas, saves CSV
sweep.report(df)        # can also re-run report on existing results
```

---

## 6. Writing a New Sweep Script

A harness-based run script has three parts. Save it as `research/runs/run_gen<N>.py`.

### Part 1: `build_configs()` — define the parameter grid

```python
def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # Reference baseline
    _add("REF_gen32", dict(
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(conc=2.0),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
    ))

    # Your experimental grid
    for conc in [1.0, 1.5, 2.0]:
        for stop in [-0.04, -0.05, -0.06]:
            _add(f"exp_c{int(conc*100)}_s{int(abs(stop)*100)}", dict(
                mode="composite_v3", sig_weights=SIG_V3_BASE,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=score_weighted(conc=conc),
                stop=stop, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.50,
                rebalance_freq="weekly", pb=14,
            ))

    return configs
```

### Part 2: `make_engine()` — wire up a BacktestEngine from a config dict

```python
def make_engine(price_store, indicator_data, universe, cfg):
    from engine import BacktestEngine
    sig_eng = MomFilterSignalEngine(
        indicator_data=indicator_data,
        min_mom_threshold=cfg["mom_thr"],
        require_abs_positive=cfg["abs_pos"],
        mode=cfg["mode"],
        momentum_lookback=252, momentum_skip=21,
        ewlsr_col="ewlsr_w10_l01",
        **cfg["sig_weights"],
    )
    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=make_rm(
            stop=cfg["stop"], hurdle=cfg["hurdle"], trail=cfg["trail"],
            tighten_deg=cfg["tighten_deg"], tighten_bad=cfg["tighten_bad"],
            size_mult_bad=cfg["size_mult_bad"],
        ),
        allocator=build_allocator(cfg["alloc_cfg"]),
        universe=universe,
        initial_nav=INITIAL_NAV,
        commission_bps=25, min_hold_days=3, top_n_signals=20,
        rebalance_freq=cfg["rebalance_freq"],
        fill_at_close=True, verbose=False,
        penalty_box_days=cfg["pb"],
    )
```

### Part 3: `__main__` — instantiate and run the harness

```python
if __name__ == "__main__":
    harness = SweepHarness(
        name="Gen 35: My Experiment",
        build_configs=build_configs,
        make_engine=make_engine,
        csv_prefix="gen35_my_experiment",
    )
    harness.run()
```

**That's it.** Data loading, multiprocessing, CSV saving, and summary printing are all handled by the harness.

---

## 7. Walkthrough: Running a Parameter Sweep

This is a real-world example using the refactored Gen34A script.

### Step 1: Set worker count (optional)

```bash
export SWEEP_WORKERS=6    # default is 5, increase if you have spare CPU cores
```

### Step 2: Run the sweep

```bash
cd /home/kit/TimonSignalLab
python research/runs/run_gen34a_v2.py
```

### Step 3: What happens

1. The harness prints a header with target summary and config count:
   ```
   ==================================================================
   TimonSignalLab — Gen 34A: Allocator Flattening + RM Softening
     Targets: 22%+ Ann | ≥-12% MDD | ≥12 pos (good) | ≥15d hold | ≥70% exposure
     Configs: 70  |  Periods: 2  |  Total runs: 140
   ==================================================================
   ```

2. Price data is loaded and indicators precomputed (~30-45s).

3. 140 backtest tasks are dispatched across 6 workers. Each run prints a line:
   ```
   [  1/140]  REF_gen32                                   Full   Ann= 24.6% MDD= -9.1% Cal= 2.710 Sh=1.396 PosG= 8.8 Hold= 8.2d Exp= 87% [ 49- 99%] Churn= 188/yr (12s)
   [  2/140]✓ B_c100_mp12_mpp08                           Full   Ann= 22.3% MDD=-10.5% Cal= 2.124 Sh=1.312 PosG=13.1 Hold=12.4d Exp= 82% [ 45- 96%] Churn= 115/yr (11s)
   ```

   Markers: **★** = all targets met, **✓** = primary targets (Ann% + MDD) met.

4. Results are saved as a timestamped CSV:
   ```
   Saved: research/runs/results/gen34a_alloc_rm_20260304_143022.csv
   ```

5. Summary tables are printed:
   - **★ ALL TARGETS MET** — configs hitting every target.
   - **CLOSEST TO TARGET** — ranked by gap score (lower = better).
   - **Per-phase breakdowns** — e.g., "PHASE B: Allocator flattening (top 15 by avg_pos_good)".

### Step 4: Analyse results

Open the CSV in a notebook or spreadsheet. The columns are standardised:

| Column | Description |
|--------|-------------|
| `config` | Config label |
| `period` | "Full" or "OOS" |
| `sharpe` | Sharpe ratio |
| `ann_pct` | Annualised return % |
| `mdd_pct` | Max drawdown % (negative) |
| `calmar` | Calmar ratio |
| `wr_pct` | Win rate % |
| `n_trades` | Total trade count |
| `avg_exp` | Average exposure % |
| `exp_min` / `exp_max` | Exposure range |
| `avg_pos_good` | Avg positions (good regime) |
| `avg_pos` | Avg positions (all regimes) |
| `avg_hold` | Avg holding period (days) |
| `trades_yr` | Trades per year |
| `elapsed` | Wall-clock time (seconds) |

---

## 8. Walkthrough: Running a Sensitivity Sweep

This example uses the universe V1 sensitivity script — testing whether adding VXX and dropping IAU improves performance.

### Step 1: Run it

```bash
SWEEP_WORKERS=6 python research/runs/run_sensitivity_universe_v1.py
```

### Step 2: What happens

1. The sweep runs the coarse grid (18 configs × 2 periods = 36 runs) **twice**: once with the production universe, once with the V1 variant. Total: 72 backtests.

2. For each factor, progress lines are printed:
   ```
   FACTOR: prod — Universe V1: add VXX, drop IAU
   [  1/ 36] prod       G32_exact                                Full   Ann= 24.6% MDD= -9.1% Cal= 2.710 Sh=1.396
   ...
   FACTOR: v1_vxx — Universe V1: add VXX, drop IAU
   [  1/ 36] v1_vxx     G32_exact                                Full   Ann= 24.2% MDD= -8.8% Cal= 2.750 Sh=1.410
   ```

3. After both factors complete, the **delta report** is printed:
   ```
   SENSITIVITY DELTA: v1_vxx vs prod — Full period (18 configs)

   Config                                      Δ Ann%  Δ MDD%    Δ Sh   Δ Cal  Δ PosG  Δ Hold  Δ Exp%
   ------------------------------------------------------------------
     G32_exact                                    -0.4    +0.3  +0.014  +0.040    +0.2    +0.1    -0.3
     alloc_c100                                   +0.1    +0.5  +0.021  +0.065    +0.4    -0.2    +0.1
     ...

   SYSTEMATIC SHIFT SUMMARY — Full
     Metric               Median Δ    Mean Δ     Std Δ     Min Δ     Max Δ  % Improved
     ann_pct                 -0.10     -0.15      0.42     -0.80     +0.50         39%
     mdd_pct                 +0.30     +0.28      0.35     -0.20     +1.10         78%
     ...

   INVALIDATION FLAGS — configs viable under prod but NOT under v1_vxx
     None — all viable configs remain viable.
   ```

### Step 3: Interpret results

- **Systematic shift summary** tells you whether the variant is a net positive or negative across the board. Look at "% Improved" — if >50% of configs improved on a metric, the variant helps that dimension.
- **Invalidation flags** are critical — if a variant invalidates existing viable configs, it may not be worth the trade-off.
- **New opportunities** show configs that become viable under the variant that weren't before.

---

## 9. Walkthrough: Changing a Signal and Testing It

Suppose you want to test a new signal engine that adds a short-term mean-reversion overlay. Here is the full workflow.

### Step 1: Define the new signal class in `components/signals.py`

```python
class MeanRevOverlayEngine(MomFilterSignalEngine):
    """Adds a short-term RSI mean-reversion boost to the composite signal."""

    def __init__(self, *args, rsi_lookback=14, rsi_threshold=30, **kwargs):
        super().__init__(*args, **kwargs)
        self.rsi_lookback = rsi_lookback
        self.rsi_threshold = rsi_threshold

    def get_signals(self, dt, eligible_tickers, top_n=20):
        signals = super().get_signals(dt, eligible_tickers, top_n=top_n)
        # Boost score for oversold names (RSI < threshold)
        for s in signals:
            ticker = s["ticker"]
            ind = self.indicator_data.get(ticker)
            if ind is not None and "rsi_14" in ind.columns:
                row = ind.loc[:dt].iloc[-1] if dt in ind.index or len(ind.loc[:dt]) > 0 else None
                if row is not None and row.get("rsi_14", 50) < self.rsi_threshold:
                    s["score"] *= 1.15  # 15% boost for oversold
        signals.sort(key=lambda x: x["score"], reverse=True)
        return signals[:top_n]
```

### Step 2: Create a run script that uses it

Create `research/runs/run_gen35_meanrev.py`:

```python
from research.harness import SweepHarness
from research.components.presets import SIG_V3_BASE, INITIAL_NAV
from research.components.signals import MomFilterSignalEngine  # or your new class
from research.components.risk import make_rm
from research.components.allocators import score_weighted
# Import your new class
from research.components.signals import MeanRevOverlayEngine

def build_configs():
    configs = []
    # Baseline: standard MomFilter
    configs.append(("REF_standard", dict(
        engine_class="standard",
        mode="composite_v3", sig_weights=SIG_V3_BASE,
        mom_thr=0.05, abs_pos=False,
        alloc_cfg=score_weighted(), stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20, size_mult_bad=0.50,
        rebalance_freq="weekly", pb=14,
    )))
    # Variant: mean-reversion overlay
    for rsi_thr in [25, 30, 35]:
        configs.append((f"meanrev_rsi{rsi_thr}", dict(
            engine_class="meanrev", rsi_threshold=rsi_thr,
            mode="composite_v3", sig_weights=SIG_V3_BASE,
            mom_thr=0.05, abs_pos=False,
            alloc_cfg=score_weighted(), stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20, size_mult_bad=0.50,
            rebalance_freq="weekly", pb=14,
        )))
    return configs

def make_engine(price_store, indicator_data, universe, cfg):
    from engine import BacktestEngine
    if cfg.get("engine_class") == "meanrev":
        sig_eng = MeanRevOverlayEngine(
            indicator_data=indicator_data,
            min_mom_threshold=cfg["mom_thr"],
            require_abs_positive=cfg["abs_pos"],
            mode=cfg["mode"],
            momentum_lookback=252, momentum_skip=21,
            ewlsr_col="ewlsr_w10_l01",
            rsi_threshold=cfg["rsi_threshold"],
            **cfg["sig_weights"],
        )
    else:
        sig_eng = MomFilterSignalEngine(
            indicator_data=indicator_data,
            min_mom_threshold=cfg["mom_thr"],
            require_abs_positive=cfg["abs_pos"],
            mode=cfg["mode"],
            momentum_lookback=252, momentum_skip=21,
            ewlsr_col="ewlsr_w10_l01",
            **cfg["sig_weights"],
        )
    return BacktestEngine(
        price_store=price_store, signal_engine=sig_eng,
        rm_policy=make_rm(stop=cfg["stop"], hurdle=cfg["hurdle"], trail=cfg["trail"],
                          tighten_deg=cfg["tighten_deg"], tighten_bad=cfg["tighten_bad"],
                          size_mult_bad=cfg["size_mult_bad"]),
        allocator=build_allocator(cfg["alloc_cfg"]),
        universe=universe, initial_nav=INITIAL_NAV,
        commission_bps=25, min_hold_days=3, top_n_signals=20,
        rebalance_freq=cfg["rebalance_freq"], fill_at_close=True,
        verbose=False, penalty_box_days=cfg["pb"],
    )

if __name__ == "__main__":
    SweepHarness(
        name="Gen 35: Mean-Reversion Overlay",
        build_configs=build_configs,
        make_engine=make_engine,
        csv_prefix="gen35_meanrev",
    ).run()
```

### Step 3: Run and evaluate

```bash
SWEEP_WORKERS=6 python research/runs/run_gen35_meanrev.py
```

Compare the `REF_standard` row against the `meanrev_*` rows. If promising, run a sensitivity sweep to test it across a wider config neighbourhood.

### Step 4: If validated, promote to production

See [Section 13: Relationship to Production](#13-relationship-to-production).

---

## 10. Scoring and Targets

Every sweep evaluates configs against the same multi-objective targets. The gap score is a **weighted sum of shortfalls** — lower is better, 0.0 means all targets met.

```
gap = max(22.0 − Ann%, 0) × 3.0        # return shortfall
    + max(−12.0 − MDD%, 0) × 2.0       # drawdown shortfall
    + max(12.0 − AvgPosGood, 0) × 1.5   # diversification shortfall
    + max(15.0 − AvgHold, 0) × 1.0      # holding period shortfall
    + max(70.0 − AvgExp%, 0) × 0.5      # exposure shortfall
```

**Primary targets** (Ann% ≥ 22% AND MDD ≥ -12%) are the hard gate. A config must pass these to be considered viable. The secondary targets (positions, holding period, exposure) are softer objectives that improve portfolio stability.

To use custom targets:

```python
from research.components.scoring import SweepTargets

my_targets = SweepTargets(
    ann_pct=18.0,        # lower return bar
    mdd_pct=-8.0,        # tighter drawdown
    avg_pos_good=15.0,   # more positions
    avg_hold=20.0,       # longer holds
    avg_exp=80.0,        # higher exposure
)
harness = SweepHarness(..., targets=my_targets)
```

---

## 11. Universe Variants

The production universe (defined in `universe.py`) consists of:
- **Equity component** — S&P 500 top-50 by market cap for year(t) or year(t-1)
- **Defensive component** — 10 ETFs: TLT, IEF, SHY, GLD, IAU, SCHP, VNQ, SH, SPY, QQQ

The `Universe` class accepts a `defensives_override` parameter (added as part of this refactor) to swap defensives without modifying production code:

```python
from universe import Universe

custom_defensives = {
    "TLT": "2002-07-22",
    "GLD": "2004-11-18",
    "VXX": "2009-01-30",
    "SH":  "2006-06-19",
    "SPY": "1993-01-22",
}
u = Universe(defensives_override=custom_defensives)
```

Pre-built variants are available in `components/universes.py`:

- **V1 (`universe_v1_vxx`)** — drops IAU (95%+ correlated with GLD), adds VXX (volatility hedge). Same count, more diverse.
- **V2 (`universe_v2_lean`)** — drops IAU and SHY (correlated with IEF), adds VXX. Fewer but more diverse defensives.

---

## 12. Environment Variables and Knobs

| Variable | Default | Description |
|----------|---------|-------------|
| `SWEEP_WORKERS` | `5` | Number of multiprocessing workers for sweep execution. Set higher if you have more CPU cores, lower if running alongside other processes. |
| `SWEEP_GRID_SIZE` | `30` | Suggested coarse grid size for sensitivity sweeps. Not enforced — it's a convention for `build_coarse_grid()` functions. |

Set them before running:

```bash
# Inline
SWEEP_WORKERS=8 python research/runs/run_gen34a_v2.py

# Or export for the session
export SWEEP_WORKERS=8
export SWEEP_GRID_SIZE=50
python research/runs/run_gen34a_v2.py
```

### Other runtime knobs (in code)

| Knob | Location | Description |
|------|----------|-------------|
| `PERIODS` | `components/presets.py` | Which evaluation periods to run (default: Full + OOS) |
| `START` / `END` | `components/presets.py` | Data load date range |
| `INITIAL_NAV` | `components/presets.py` | Starting portfolio value ($1M) |
| `DEFAULT_TARGETS` | `components/scoring.py` | Performance targets and weights |
| `RESULTS_DIR` | `harness.py` | Output directory for CSVs (default: `runs/results/`) |
| Signal weight presets | `components/presets.py` | All `SIG_*` dicts — modify to test new blends |

---

## 13. Relationship to Production

Research and production are **deliberately separated**. The flow is one-directional:

```
research/components/  →  validate  →  promote to prod modules  →  YAML manifest  →  daily reports
```

### What research uses from production

Research imports production modules directly — it runs the **real** engine, signal, allocator, and RM code:

| Production Module | Used By Research |
|-------------------|-----------------|
| `engine.py` | `BacktestEngine`, `PriceStore` |
| `signals.py` | `SignalEngine`, `load_price_data`, `precompute_indicators`, `compute_momentum_signal` |
| `allocator.py` | `build_allocator()` |
| `rm_policy.py` | `AdaptivePositionRM`, `D2ReversalRM`, `RegimeFilterRM`, `CompositeRM` |
| `universe.py` | `Universe` class (with `defensives_override` for variants) |

This ensures research results are **directly reproducible** in production — there is no "translation layer" between research configs and production YAML manifests.

### Promotion workflow

When a research config is validated:

1. **Create a YAML manifest** in `portfolios/` — transcribe the winning config dict into YAML format. Set `status: paper`.
2. **Run the daily pipeline** — `python reports/generate_daily.py --portfolio <id>` to verify the full report generates correctly.
3. **Backfill the database** — `python reports/generate_daily.py --portfolio <id> --backfill` to populate SQLite history.
4. **Review the PDF** — check the 7-page daily report for sanity.
5. **Promote to live** — change `status: live` in the YAML. The orchestrator will include it in default runs.

### What research does NOT do

- **Does not modify production YAML manifests.** Those are edited manually after validation.
- **Does not write to production databases.** Research CSVs are standalone.
- **Does not push to GDrive or generate client-facing reports.** That's the daily pipeline's job.
- **Does not modify production modules** (engine.py, signals.py, etc.) unless a new capability is needed system-wide (e.g., the `defensives_override` parameter on `Universe`).

---

## 14. Diagnostic and Validation Tools

These standalone scripts live at the research root and are used for ad-hoc investigation:

| Script | Purpose |
|--------|---------|
| `diagnose_dd.py` | Drawdown investigation — when/which positions/why RM didn't protect |
| `diagnose_signal.py` | Signal quality diagnostic — win rate by ER decile, score decile, regime, exit reason |
| `validate_accounting.py` | Trade P&L vs equity curve reconciliation — verifies no look-ahead bias, commission floors, exposure ranges |
| `test_penalty_box.py` | BDD tests for penalty box and RM min_hold behaviour |
| `sweep.py` | Legacy CLI-driven sweep harness (pre-refactor, still functional) |

---

## 15. Testing

Tests live in `tests/` at the project root:

```bash
# Run all research-related tests
python -m pytest tests/ -v

# Run only component tests
python -m pytest tests/test_components.py -v

# Run only universe tests
python -m pytest tests/test_universe.py -v

# Run only harness/sensitivity tests
python -m pytest tests/test_harness.py -v
```

Current test count: **48 tests, all passing.**

| Test File | Count | Covers |
|-----------|-------|--------|
| `test_components.py` | 22 | Presets, scoring, allocators, risk, metrics, signals |
| `test_universe.py` | 14 | Baseline universe, defensives override, universe variants |
| `test_harness.py` | 12 | SweepHarness, FactorSweep, env vars, run script imports |

The `conftest.py` provides shared fixtures:
- **`synthetic_price_data`** — 5 tickers + SPY, 500 days of random-walk prices. Fast, no disk I/O.
- **`real_price_data`** / **`real_indicator_data`** / **`real_price_store`** — session-scoped fixtures that load actual price data. Auto-skipped if data files are not present.

---

## 16. Historical Findings

`FINDINGS.md` (210K+ words) documents every research generation from Gen1 through Gen32. Key conclusions that should inform future research:

| Finding | Generation | Implication |
|---------|-----------|-------------|
| ScoreWeighted >> VolParity for this strategy | Gen32 | Allocator type is the highest-impact lever |
| composite_v3 (6 signals) > composite_ewlsr (4 signals) | Gen32 | More diverse signals help |
| Regime tightening cuts MDD 2-4pp with small Ann% drag | Gen29 | Always include tighten_deg/tighten_bad in grid |
| Downside Parity is a non-event | Gen26 | Don't re-test |
| 52-week high is redundant with 252d momentum gate | Gen26 | Don't re-test |
| normalise=False is critical for VolParity | Gen29 | Never change without explicit validation |
| Momentum gate (mom_threshold) controls the exposure/selectivity trade-off | Gen29 | One of the most important single parameters |
| stop=-3% to -5% is the validated range | Gen29-32 | Below -3% or above -6% is outside researched bounds |

The full document is the definitive reference for what has and hasn't been tried.
