"""
run_best.py — Run the best combinations identified from sweeps
===============================================================
Best findings so far:
  - Signal: composite (mom 0.5 + pacman 0.3 + mario 0.2)
  - Allocator: VolParity (Sharpe 0.869 vs EW 0.759)
  - RM: NoRM wins; D2ReversalRM reduces MDD slightly
  - Rebalance: monthly (weekly TBD)

This script runs a focused set of the best combinations and
produces a clean comparison table.
"""

from __future__ import annotations

import time
import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from universe import Universe
from signals import SignalEngine, load_price_data, precompute_indicators
from engine import BacktestEngine, PriceStore, compute_benchmark, compute_ew_benchmark
from rm_policy import build_rm_policy
from allocator import build_allocator
from sweep import run_one, format_results_table, compute_benchmarks

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

START = "2006-01-01"
END   = "2024-12-31"
COMMISSION = 25

RUNS = [
    # ── Baseline ──────────────────────────────────────────────────────────
    dict(label="[BL] Momentum + EW + NoRM + monthly",
         signal={"mode": "momentum", "momentum_lookback": 252, "momentum_skip": 21},
         rm={"type": "none"},
         alloc={"type": "equal_weight", "max_positions": 20},
         rebalance="monthly"),

    # ── Best allocator (VolParity) ─────────────────────────────────────────
    dict(label="[A1] Momentum + VolParity + NoRM + monthly",
         signal={"mode": "momentum", "momentum_lookback": 252, "momentum_skip": 21},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    dict(label="[A2] Momentum + VolParity + NoRM + weekly",
         signal={"mode": "momentum", "momentum_lookback": 252, "momentum_skip": 21},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="weekly"),

    # ── Best signal (composite) + VolParity ───────────────────────────────
    dict(label="[S1] Composite(0.5/0.3/0.2) + VolParity + NoRM + monthly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    dict(label="[S2] Composite(0.5/0.3/0.2) + VolParity + NoRM + weekly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="weekly"),

    # ── Mario as exit timing ───────────────────────────────────────────────
    dict(label="[M1] Momentum_d2exit + VolParity + NoRM + monthly",
         signal={"mode": "momentum_d2exit", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.6, "pacman_weight": 0.3, "mario_weight": 0.1},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    dict(label="[M2] Composite + VolParity + D2ReversalRM(er=0.4) + monthly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
         rm={"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    # ── VolParity + tighter vol target ────────────────────────────────────
    dict(label="[V1] Composite + VolParity(0.8%) + NoRM + monthly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.008},
         rebalance="monthly"),

    dict(label="[V2] Composite + VolParity(1.2%) + NoRM + monthly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.012},
         rebalance="monthly"),

    # ── Momentum weight variants ───────────────────────────────────────────
    dict(label="[W1] Composite(0.7/0.2/0.1) + VolParity + NoRM + monthly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    dict(label="[W2] Composite(0.4/0.4/0.2) + VolParity + NoRM + monthly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.4, "pacman_weight": 0.4, "mario_weight": 0.2},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    # ── Shorter momentum lookback ──────────────────────────────────────────
    dict(label="[LB1] Composite + VolParity + lookback=189 + monthly",
         signal={"mode": "composite", "momentum_lookback": 189, "momentum_skip": 21,
                 "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    dict(label="[LB2] Composite + VolParity + lookback=126 + monthly",
         signal={"mode": "composite", "momentum_lookback": 126, "momentum_skip": 21,
                 "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    # ── Final refinement: best W1 config variants ─────────────────────────
    dict(label="[F1] Composite(0.7/0.2/0.1) + VolParity + NoRM + weekly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="weekly"),

    dict(label="[F2] Composite(0.7/0.2/0.1) + VolParity + D2Reversal(0.4) + monthly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
         rm={"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="monthly"),

    dict(label="[F3] Composite(0.7/0.2/0.1) + VolParity + D2Reversal(0.4) + weekly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
         rm={"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="weekly"),

    dict(label="[F4] Momentum_d2exit + VolParity + NoRM + weekly",
         signal={"mode": "momentum_d2exit", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.6, "pacman_weight": 0.3, "mario_weight": 0.1},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="weekly"),

    dict(label="[F5] Composite(0.7/0.2/0.1) + VolParity(0.8%) + NoRM + weekly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.008},
         rebalance="weekly"),

    dict(label="[F6] Composite(0.7/0.2/0.1) + VolParity(1.2%) + NoRM + weekly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.012},
         rebalance="weekly"),

    dict(label="[F7] Composite(0.8/0.15/0.05) + VolParity + NoRM + weekly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.8, "pacman_weight": 0.15, "mario_weight": 0.05},
         rm={"type": "none"},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="weekly"),

    dict(label="[F8] Composite(0.7/0.2/0.1) + VolParity + DrawdownCond + weekly",
         signal={"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                 "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
         rm={"type": "drawdown_conditional",
             "dd_threshold_1": -0.10, "size_mult_1": 0.5,
             "dd_threshold_2": -0.15, "size_mult_2": 0.25},
         alloc={"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01},
         rebalance="weekly"),
]


def main():
    print("=" * 70)
    print("TimonSignalLab — Best Combinations Run")
    print("=" * 70)
    print(f"Period: {START} → {END}  Commission: {COMMISSION}bps")
    print(f"Runs: {len(RUNS)}")
    print()

    print("Loading universe...")
    universe = Universe()

    print("Loading price data...")
    all_tickers = universe.all_tickers_ever()
    price_data = load_price_data(all_tickers, start_date=START, end_date=END)
    print(f"  Loaded {len(price_data)} tickers")

    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    print(f"  Done in {time.time() - t0:.1f}s")

    price_store = PriceStore(price_data)

    print("Computing benchmarks...")
    benchmarks = compute_benchmarks(price_data, universe, START, END)
    spy = benchmarks["spy_bh"]
    ew  = benchmarks["ew_bh"]
    print(f"  SPY B&H: Sharpe={spy.get('sharpe',0):.3f}  Ann={spy.get('ann_return_pct',0):.1f}%  MDD={spy.get('mdd_pct',0):.1f}%")
    print(f"  EW  B&H: Sharpe={ew.get('sharpe',0):.3f}  Ann={ew.get('ann_return_pct',0):.1f}%  MDD={ew.get('mdd_pct',0):.1f}%")
    print()

    results = []
    n = len(RUNS)
    for i, run_cfg in enumerate(RUNS, 1):
        label = run_cfg["label"]
        print(f"[{i:2d}/{n}] {label}")
        t0 = time.time()
        try:
            r = run_one(
                price_data=price_data,
                indicator_data=indicator_data,
                universe=universe,
                price_store=price_store,
                signal_config=run_cfg["signal"],
                rm_config=run_cfg["rm"],
                allocator_config=run_cfg["alloc"],
                start_date=START,
                end_date=END,
                rebalance_freq=run_cfg["rebalance"],
                commission_bps=COMMISSION,
                min_hold_days=3,
                top_n=20,
            )
            r["label"] = label
            results.append(r)
            print(f"       Sharpe={r['sharpe']:.3f}  Ann={r['ann_return_pct']:.1f}%  "
                  f"MDD={r['mdd_pct']:.1f}%  Calmar={r['calmar']:.3f}  "
                  f"Exp={r['avg_exposure_pct']:.1f}%  Trades={r['n_trades']}  "
                  f"Hold={r['avg_hold_days']:.0f}d  ({time.time()-t0:.1f}s)")
        except Exception as e:
            print(f"       ERROR: {e}")
            import traceback; traceback.print_exc()

    print()
    print("=" * 70)
    print("SUMMARY (sorted by Sharpe)")
    print("=" * 70)
    print(f"{'Label':<52} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Exp%':>6} {'Trades':>7} {'Hold':>6}")
    print("-" * 100)
    for r in sorted(results, key=lambda x: x.get("sharpe", -99), reverse=True):
        print(f"{r.get('label',''):<52} "
              f"{r.get('sharpe',0):>7.3f} "
              f"{r.get('ann_return_pct',0):>7.1f} "
              f"{r.get('mdd_pct',0):>7.1f} "
              f"{r.get('calmar',0):>7.3f} "
              f"{r.get('avg_exposure_pct',0):>6.1f} "
              f"{r.get('n_trades',0):>7d} "
              f"{r.get('avg_hold_days',0):>6.0f}")

    # Save
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_csv = RESULTS_DIR / f"best_runs_{ts}.csv"
    out_json = RESULTS_DIR / f"best_runs_{ts}_benchmarks.json"
    pd.DataFrame(results).to_csv(out_csv, index=False)
    with open(out_json, "w") as f:
        json.dump(benchmarks, f, indent=2, default=str)
    print(f"\nSaved: {out_csv}")


if __name__ == "__main__":
    main()
