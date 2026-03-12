"""
research.sensitivity — Factor Sweep: change a cog, measure the impact.

Runs a coarse grid with a baseline factor vs one or more variant factors,
producing paired delta analysis. Answers: "if I change the universe (or
signal class, or allocator, or RM behaviour), how does the entire
performance landscape shift?"

Dimensions:
  - universe:  Universe instance (controls eligible tickers)
  - signal:    (signal_class, signal_kwargs) tuple
  - allocator: allocator config dict
  - risk:      RM builder callable (cfg → CompositeRM)

Usage:
    from research.sensitivity import FactorSweep

    sweep = FactorSweep(
        name="Universe: add VXX + drop IAU",
        baseline_factors={"universe": Universe()},
        variant_factors={"universe": ExpandedUniverse()},
        coarse_grid=my_grid_configs,
        make_engine=my_engine_builder,
    )
    df = sweep.run()
    sweep.report(df)
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from multiprocessing import Pool
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from engine import PriceStore
from signals import load_price_data, precompute_indicators
from universe import Universe

from research.components.metrics import extract_result_row
from research.components.scoring import SweepTargets, DEFAULT_TARGETS
from research.components.presets import START, END, PERIODS

N_WORKERS = int(os.environ.get("SWEEP_WORKERS", 5))
COARSE_GRID_SIZE = int(os.environ.get("SWEEP_GRID_SIZE", 30))

RESULTS_DIR = Path(__file__).parent / "runs" / "results"


# ── Multiprocessing globals ───────────────────────────────────────────

_G_PRICE_STORE = None
_G_INDICATOR_DATA = None
_G_UNIVERSE = None
_G_MAKE_ENGINE = None
_G_FACTOR_TAG = None


def _run_single_sensitivity(args):
    """Worker: run one (factor_tag, config_label, period) triple."""
    run_idx, total, factor_tag, cfg_label, cfg, period_name, start, end = args
    price_store = _G_PRICE_STORE
    indicator_data = _G_INDICATOR_DATA
    universe = _G_UNIVERSE
    make_engine = _G_MAKE_ENGINE

    t0 = time.time()
    try:
        eng = make_engine(price_store, indicator_data, universe, cfg)
        result = eng.run(start, end, indicator_data)
        elapsed = time.time() - t0
        row = extract_result_row(
            cfg_label, period_name, result, price_store,
            start, end, elapsed,
        )
        row["factor"] = factor_tag
        return row, None
    except Exception as e:
        import traceback
        return None, f"[{factor_tag}] {cfg_label} {period_name}: {e}\n{traceback.format_exc()}"


class FactorSweep:
    """
    Paired comparison sweep: baseline factor vs variant factor(s).

    For each config in the coarse grid, runs with baseline AND variant,
    then computes per-config deltas and systematic shift statistics.
    """

    def __init__(
        self,
        name: str,
        make_engine: Callable,
        coarse_grid: list[tuple[str, dict]],
        baseline_universe: Optional[Universe] = None,
        variant_universe: Optional[Universe] = None,
        baseline_tag: str = "baseline",
        variant_tag: str = "variant",
        periods: Optional[list[tuple[str, str, str]]] = None,
        csv_prefix: str = "sensitivity",
        targets: Optional[SweepTargets] = None,
        start: str = START,
        end: str = END,
    ):
        self.name = name
        self.make_engine = make_engine
        self.coarse_grid = coarse_grid
        self.baseline_universe = baseline_universe or Universe()
        self.variant_universe = variant_universe
        self.baseline_tag = baseline_tag
        self.variant_tag = variant_tag
        self.periods = periods or PERIODS
        self.csv_prefix = csv_prefix
        self.targets = targets or DEFAULT_TARGETS
        self.start = start
        self.end = end

    def run(self) -> pd.DataFrame:
        """Run baseline + variant grids and return combined DataFrame."""
        results_dir = RESULTS_DIR
        results_dir.mkdir(parents=True, exist_ok=True)

        factor_runs = [(self.baseline_tag, self.baseline_universe)]
        
        if self.variant_universe is not None:
            factor_runs.append((self.variant_tag, self.variant_universe))

        all_results = []
        all_errors = []

        for factor_tag, universe in factor_runs:
            print(f"\n{'=' * 130}", flush=True)
            print(f"FACTOR: {factor_tag} — {self.name}", flush=True)
            print(f"{'=' * 130}", flush=True)

            # Load data for this universe
            all_tickers = universe.all_tickers_ever()
            print(f"Loading price data for {factor_tag}...", flush=True)
            price_data = load_price_data(all_tickers, start_date=self.start, end_date=self.end)
            print(f"Loaded {len(price_data)} tickers", flush=True)

            print("Precomputing indicators...", flush=True)
            t0 = time.time()
            indicator_data = precompute_indicators(price_data, verbose=False)
            print(f"Precompute done: {time.time()-t0:.1f}s", flush=True)

            price_store = PriceStore(price_data)

            # Set globals for workers
            global _G_PRICE_STORE, _G_INDICATOR_DATA, _G_UNIVERSE, _G_MAKE_ENGINE
            _G_PRICE_STORE = price_store
            _G_INDICATOR_DATA = indicator_data
            _G_UNIVERSE = universe
            _G_MAKE_ENGINE = self.make_engine

            # Build tasks
            tasks = []
            run_idx = 0
            total = len(self.coarse_grid) * len(self.periods)
            for cfg_label, cfg in self.coarse_grid:
                for period_name, start, end in self.periods:
                    run_idx += 1
                    tasks.append((
                        run_idx, total, factor_tag,
                        cfg_label, cfg, period_name, start, end,
                    ))

            # Execute
            print(f"Running {total} tasks with {N_WORKERS} workers\n", flush=True)
            with Pool(processes=N_WORKERS) as pool:
                for task, (row, err) in zip(tasks, pool.imap(_run_single_sensitivity, tasks)):
                    if err:
                        all_errors.append(err)
                        print(f"[{task[0]:3d}/{total}]  ERROR: {err.split(chr(10))[0]}", flush=True)
                    elif row:
                        all_results.append(row)
                        r = row
                        print(
                            f"[{task[0]:3d}/{total}] {factor_tag:10s} {r['config']:40s} {r['period']:5s}  "
                            f"Ann={r['ann_pct']:5.1f}% MDD={r['mdd_pct']:6.1f}% "
                            f"Cal={r['calmar']:6.3f} Sh={r['sharpe']:5.3f}",
                            flush=True,
                        )

        # Combine and save
        df = pd.DataFrame(all_results)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = results_dir / f"{self.csv_prefix}_{ts}.csv"
        df.to_csv(csv_path, index=False)
        print(f"\nSaved: {csv_path}", flush=True)

        if all_errors:
            print(f"\n{len(all_errors)} errors:", flush=True)
            for e in all_errors[:5]:
                print(f"  {e.split(chr(10))[0]}", flush=True)

        # Print delta report
        if self.variant_universe is not None:
            self.report(df)

        return df

    def report(self, df: pd.DataFrame):
        """Print paired delta analysis: variant vs baseline."""
        if df.empty or "factor" not in df.columns:
            print("No paired results to report.", flush=True)
            return

        W = 130
        targets = self.targets
        bt = self.baseline_tag
        vt = self.variant_tag

        METRIC_COLS = ["ann_pct", "mdd_pct", "sharpe", "calmar", "avg_pos_good", "avg_hold", "avg_exp"]

        for period_name in ["Full", "OOS"]:
            base = df[(df["factor"] == bt) & (df["period"] == period_name)].set_index("config")
            var  = df[(df["factor"] == vt) & (df["period"] == period_name)].set_index("config")

            common = base.index.intersection(var.index)
            if len(common) == 0:
                continue

            print(f"\n{'=' * W}", flush=True)
            print(f"SENSITIVITY DELTA: {vt} vs {bt} — {period_name} period ({len(common)} configs)", flush=True)
            print(f"{'=' * W}", flush=True)

            # Per-config delta
            print(f"\n{'Config':<42s} {'Δ Ann%':>7s} {'Δ MDD%':>7s} {'Δ Sh':>7s} {'Δ Cal':>7s} "
                  f"{'Δ PosG':>7s} {'Δ Hold':>7s} {'Δ Exp%':>7s}", flush=True)
            print("-" * W, flush=True)

            deltas = []
            for cfg in sorted(common):
                b_row = base.loc[cfg]
                v_row = var.loc[cfg]
                d = {col: v_row[col] - b_row[col] for col in METRIC_COLS}
                d["config"] = cfg
                deltas.append(d)

                def _fmt(v, col):
                    s = f"{v:+.1f}" if abs(v) >= 0.05 else f"{v:+.2f}"
                    return s

                print(
                    f"  {cfg:<40s} {_fmt(d['ann_pct'], 'ann_pct'):>7s} {_fmt(d['mdd_pct'], 'mdd_pct'):>7s} "
                    f"{d['sharpe']:+7.3f} {d['calmar']:+7.3f} "
                    f"{_fmt(d['avg_pos_good'], 'avg_pos_good'):>7s} {_fmt(d['avg_hold'], 'avg_hold'):>7s} "
                    f"{_fmt(d['avg_exp'], 'avg_exp'):>7s}",
                    flush=True,
                )

            # Systematic shift summary
            delta_df = pd.DataFrame(deltas)
            print(f"\n{'=' * W}", flush=True)
            print(f"SYSTEMATIC SHIFT SUMMARY — {period_name}", flush=True)
            print(f"{'=' * W}", flush=True)
            print(f"  {'Metric':<20s} {'Median Δ':>10s} {'Mean Δ':>10s} {'Std Δ':>10s} "
                  f"{'Min Δ':>10s} {'Max Δ':>10s} {'% Improved':>12s}", flush=True)
            print(f"  {'-'*20} {'-'*10} {'-'*10} {'-'*10} {'-'*10} {'-'*10} {'-'*12}", flush=True)

            for col in METRIC_COLS:
                vals = delta_df[col].values
                # For MDD, "improved" means less negative (positive delta)
                # For all others, "improved" means positive delta
                improved_pct = (vals > 0).sum() / max(len(vals), 1) * 100
                print(
                    f"  {col:<20s} {np.median(vals):+10.2f} {np.mean(vals):+10.2f} "
                    f"{np.std(vals):10.2f} {np.min(vals):+10.2f} {np.max(vals):+10.2f} "
                    f"{improved_pct:11.0f}%",
                    flush=True,
                )

            # Invalidation flags
            print(f"\n{'=' * W}", flush=True)
            print(f"INVALIDATION FLAGS — configs viable under {bt} but NOT under {vt}", flush=True)
            print(f"{'=' * W}", flush=True)

            n_invalidated = 0
            for cfg in sorted(common):
                b_row = base.loc[cfg]
                v_row = var.loc[cfg]
                was_viable = targets.meets_primary(b_row)
                now_viable = targets.meets_primary(v_row)
                if was_viable and not now_viable:
                    n_invalidated += 1
                    print(
                        f"  ⚠ {cfg:<40s}  was Ann={b_row['ann_pct']:5.1f}%/MDD={b_row['mdd_pct']:5.1f}%  "
                        f"→ Ann={v_row['ann_pct']:5.1f}%/MDD={v_row['mdd_pct']:5.1f}%",
                        flush=True,
                    )

            if n_invalidated == 0:
                print("  None — all viable configs remain viable.", flush=True)

            # New opportunities
            n_new = 0
            for cfg in sorted(common):
                b_row = base.loc[cfg]
                v_row = var.loc[cfg]
                was_viable = targets.meets_primary(b_row)
                now_viable = targets.meets_primary(v_row)
                if not was_viable and now_viable:
                    n_new += 1
                    if n_new == 1:
                        print(f"\n  NEW OPPORTUNITIES — configs now viable under {vt}:", flush=True)
                    print(
                        f"  ✓ {cfg:<40s}  was Ann={b_row['ann_pct']:5.1f}%/MDD={b_row['mdd_pct']:5.1f}%  "
                        f"→ Ann={v_row['ann_pct']:5.1f}%/MDD={v_row['mdd_pct']:5.1f}%",
                        flush=True,
                    )
