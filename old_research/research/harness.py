"""
research.harness — Universal sweep runner for all research scripts.

Owns: data loading, multiprocessing dispatch, CSV output, summary tables.
Run scripts only need to provide:
  1. build_configs() → list of (label, cfg_dict)
  2. make_engine(price_store, indicator_data, universe, cfg) → BacktestEngine

Usage:
    from research.harness import SweepHarness
    from research.components.presets import PERIODS

    harness = SweepHarness(
        name="Gen 34A: Allocator Flattening",
        build_configs=build_configs,
        make_engine=make_engine,
        periods=PERIODS,
        csv_prefix="gen34a_alloc_rm",
    )
    harness.run()
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from multiprocessing import Pool
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from engine import PriceStore
from signals import load_price_data, precompute_indicators
from universe import Universe

from research.components.metrics import extract_result_row
from research.components.scoring import SweepTargets, DEFAULT_TARGETS
from research.components.presets import START, END, INITIAL_NAV, PERIODS

# ── Configurable globals ──────────────────────────────────────────────

N_WORKERS = int(os.environ.get("SWEEP_WORKERS", 5))
COARSE_GRID_SIZE = int(os.environ.get("SWEEP_GRID_SIZE", 30))

RESULTS_DIR = Path(__file__).parent / "runs" / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)


# ── Multiprocessing globals (set before fork, shared via COW) ─────────

_G_PRICE_STORE = None
_G_INDICATOR_DATA = None
_G_UNIVERSE = None
_G_MAKE_ENGINE = None


def _run_single(args):
    """Worker function for a single backtest config × period."""
    run_idx, total, cfg_label, cfg, period_name, start, end = args
    price_store = _G_PRICE_STORE
    indicator_data = _G_INDICATOR_DATA
    universe = _G_UNIVERSE
    make_engine = _G_MAKE_ENGINE

    t0 = time.time()
    try:
        eng = make_engine(price_store, indicator_data, universe, cfg)
        result = eng.run(start, end, indicator_data)
        elapsed = time.time() - t0

        # Metrics
        row = extract_result_row(
            cfg_label, period_name, result, price_store,
            start, end, elapsed,
        )
        return row, None
    except Exception as e:
        import traceback
        return None, f"{cfg_label} {period_name}: {e}\n{traceback.format_exc()}"


class SweepHarness:
    """
    Universal sweep runner.

    Handles data loading, multiprocessing, progress printing, CSV output,
    and summary tables. Run scripts only provide configs and engine builder.
    """

    def __init__(
        self,
        name: str,
        build_configs: Callable[[], list[tuple[str, dict]]],
        make_engine: Callable,
        periods: Optional[list[tuple[str, str, str]]] = None,
        csv_prefix: str = "sweep",
        targets: Optional[SweepTargets] = None,
        results_dir: Optional[Path] = None,
        start: str = START,
        end: str = END,
        phase_summaries: Optional[list[tuple[str, str, str]]] = None,
        universe: Optional[Universe] = None,
    ):
        self.name = name
        self.build_configs = build_configs
        self.make_engine = make_engine
        self.periods = periods or PERIODS
        self.csv_prefix = csv_prefix
        self.targets = targets or DEFAULT_TARGETS
        self.results_dir = results_dir or RESULTS_DIR
        self.start = start
        self.end = end
        self.phase_summaries = phase_summaries or []
        self._universe_override = universe

        self.results_dir.mkdir(parents=True, exist_ok=True)

    def run(self) -> pd.DataFrame:
        """Execute the full sweep and return results DataFrame."""
        configs = self.build_configs()
        total = len(configs) * len(self.periods)

        self._print_header(configs, total)

        # Load data
        universe = self._universe_override or Universe()
        all_tickers = universe.all_tickers_ever()
        print("Loading price data...", flush=True)
        price_data = load_price_data(all_tickers, start_date=self.start, end_date=self.end)
        print(f"Loaded {len(price_data)} tickers", flush=True)

        print("Precomputing indicators...", flush=True)
        t0 = time.time()
        indicator_data = precompute_indicators(price_data, verbose=True)
        print(f"Precompute done: {time.time()-t0:.1f}s\n", flush=True)

        price_store = PriceStore(price_data)

        # Set module globals for fork-based COW sharing
        global _G_PRICE_STORE, _G_INDICATOR_DATA, _G_UNIVERSE, _G_MAKE_ENGINE
        _G_PRICE_STORE = price_store
        _G_INDICATOR_DATA = indicator_data
        _G_UNIVERSE = universe
        _G_MAKE_ENGINE = self.make_engine

        # Build tasks
        tasks = []
        run_idx = 0
        for cfg_label, cfg in configs:
            for period_name, start, end in self.periods:
                run_idx += 1
                tasks.append((run_idx, total, cfg_label, cfg, period_name, start, end))

        # Execute
        results, errors = self._execute(tasks, total)

        # Save CSV
        df = pd.DataFrame(results)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = self.results_dir / f"{self.csv_prefix}_{ts}.csv"
        df.to_csv(csv_path, index=False)
        print(f"\nSaved: {csv_path}", flush=True)

        if errors:
            print(f"\n{len(errors)} errors occurred:", flush=True)
            for e in errors[:5]:
                print(f"  {e.split(chr(10))[0]}", flush=True)

        # Summary tables
        self._print_summaries(df)

        return df

    def _print_header(self, configs, total):
        W = 130
        print("=" * W, flush=True)
        print(f"TimonSignalLab — {self.name}", flush=True)
        print(f"  Targets: {self.targets.target_summary()}", flush=True)
        print(f"  Configs: {len(configs)}  |  Periods: {len(self.periods)}  |  Total runs: {total}", flush=True)
        print("=" * W, flush=True)

    def _execute(self, tasks, total):
        results = []
        errors = []
        targets = self.targets

        print(f"Running with {N_WORKERS} workers (set SWEEP_WORKERS env to override)\n", flush=True)
        with Pool(processes=N_WORKERS) as pool:
            for task, (row, err) in zip(tasks, pool.imap(_run_single, tasks)):
                if err:
                    errors.append(err)
                    print(f"[{task[0]:3d}/{total}]  ERROR: {err.split(chr(10))[0]}", flush=True)
                elif row:
                    results.append(row)
                    r = row
                    all_met = targets.meets_all(r)
                    primary = targets.meets_primary(r)
                    tag = ("★" if all_met and r["period"] == "Full"
                           else "✓" if primary and r["period"] == "Full"
                           else " ")
                    print(
                        f"[{task[0]:3d}/{total}]{tag} {r['config']:45s} {r['period']:5s}  "
                        f"Ann={r['ann_pct']:5.1f}% MDD={r['mdd_pct']:6.1f}% "
                        f"Cal={r['calmar']:6.3f} Sh={r['sharpe']:5.3f} "
                        f"PosG={r['avg_pos_good']:4.1f} Hold={r['avg_hold']:4.1f}d "
                        f"Exp={r['avg_exp']:4.0f}% [{r['exp_min']:3.0f}-{r['exp_max']:3.0f}%] "
                        f"Churn={r['trades_yr']:4.0f}/yr ({r['elapsed']:.0f}s)",
                        flush=True,
                    )

        return results, errors

    def _print_summaries(self, df: pd.DataFrame):
        if df.empty:
            return
        W = 130
        targets = self.targets
        full = df[df["period"] == "Full"].copy()
        if full.empty:
            return

        # ★ All targets met
        print("\n" + "=" * W, flush=True)
        print(f"★ ALL TARGETS MET: {targets.target_summary()}", flush=True)
        print("=" * W, flush=True)
        hits = full[full.apply(targets.meets_all, axis=1)]
        if len(hits) > 0:
            for _, r in hits.sort_values("ann_pct", ascending=False).head(20).iterrows():
                print(
                    f"  ★ {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                    f"Cal={r['calmar']:6.3f}  PosG={r['avg_pos_good']:4.1f}  Hold={r['avg_hold']:4.1f}d  "
                    f"Exp={r['avg_exp']:4.0f}%  Churn={r['trades_yr']:4.0f}/yr",
                    flush=True,
                )
        else:
            print("  No configs hit all targets.", flush=True)

        # Gap score ranking
        print("\n" + "=" * W, flush=True)
        print("CLOSEST TO TARGET (gap score — lower = better)", flush=True)
        print("=" * W, flush=True)
        full["gap"] = full.apply(targets.score_row, axis=1)
        for _, r in full.sort_values("gap").head(25).iterrows():
            tag = "★" if r["gap"] == 0.0 else " "
            print(
                f"  {tag} {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                f"PosG={r['avg_pos_good']:4.1f}  Hold={r['avg_hold']:4.1f}d  "
                f"Exp={r['avg_exp']:4.0f}%  Cal={r['calmar']:6.3f}  "
                f"Churn={r['trades_yr']:4.0f}/yr  gap={r['gap']:.2f}",
                flush=True,
            )

        # Phase summaries
        for phase_name, prefix, sort_col in self.phase_summaries:
            phase_df = full[full["config"].str.startswith(prefix)].sort_values(sort_col, ascending=False)
            if len(phase_df) == 0:
                continue
            print(f"\n{'=' * W}", flush=True)
            print(f"PHASE {phase_name} (top 15 by {sort_col})", flush=True)
            print("=" * W, flush=True)
            for _, r in phase_df.head(15).iterrows():
                print(
                    f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                    f"PosG={r['avg_pos_good']:4.1f}  Hold={r['avg_hold']:4.1f}d  "
                    f"Exp={r['avg_exp']:4.0f}%  Cal={r['calmar']:6.3f}  "
                    f"Churn={r['trades_yr']:4.0f}/yr",
                    flush=True,
                )
