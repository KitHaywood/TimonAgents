"""
sweep.py — Parameter Sweep Harness
=====================================
Runs a grid of backtest configurations and reports results in a standardised
table. Always benchmarks against S&P B&H and EW B&H.

Usage:
    python sweep.py --mode baseline          # momentum-only baseline
    python sweep.py --mode signal_sweep      # sweep signal modes
    python sweep.py --mode rm_sweep          # sweep RM policies
    python sweep.py --mode full_sweep        # all combinations
    python sweep.py --start 2006-01-01 --end 2024-12-31

Output:
    results/sweep_<mode>_<timestamp>.csv     — full results table
    results/sweep_<mode>_<timestamp>.txt     — human-readable summary
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from universe import Universe
from signals import SignalEngine, load_price_data, precompute_indicators
from engine import BacktestEngine, PriceStore, compute_metrics, compute_benchmark, compute_ew_benchmark
from rm_policy import build_rm_policy
from allocator import build_allocator
from indicators import DEFAULT_SCALES

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
PRICES_DIR = HERE / "data" / "prices"


# ---------------------------------------------------------------------------
# Sweep configurations
# ---------------------------------------------------------------------------

SIGNAL_MODES = [
    {"mode": "momentum",          "momentum_weight": 1.0, "pacman_weight": 0.0, "mario_weight": 0.0},
    {"mode": "pacman",            "momentum_weight": 0.0, "pacman_weight": 1.0, "mario_weight": 0.0},
    {"mode": "kalman",            "momentum_weight": 0.0, "pacman_weight": 0.0, "mario_weight": 0.0},
    {"mode": "momentum_pacman",   "momentum_weight": 0.6, "pacman_weight": 0.4, "mario_weight": 0.0},
    {"mode": "composite",         "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
    {"mode": "composite",         "momentum_weight": 0.7, "pacman_weight": 0.2, "mario_weight": 0.1},
    {"mode": "momentum_d2exit",   "momentum_weight": 0.6, "pacman_weight": 0.3, "mario_weight": 0.1},
]

RM_CONFIGS = [
    {"type": "none"},
    {"type": "flat", "stop_loss": -0.10},
    {"type": "flat", "stop_loss": -0.15},
    {"type": "atr", "k": 1.5, "trail": False},
    {"type": "atr", "k": 2.0, "trail": False},
    {"type": "atr", "k": 2.0, "trail": True},
    {"type": "consec_close", "n_bars": 3},
    {"type": "consec_close", "n_bars": 4},
    {"type": "d2_reversal", "er_threshold": 0.3},
    {"type": "d2_reversal", "er_threshold": 0.4},
    {"type": "composite", "policies": [{"type": "atr", "k": 2.0}, {"type": "consec_close", "n_bars": 3}]},
    {"type": "composite", "policies": [{"type": "d2_reversal", "er_threshold": 0.3}, {"type": "flat", "stop_loss": -0.15}]},
]

ALLOCATOR_CONFIGS = [
    {"type": "equal_weight", "max_positions": 20},
    {"type": "conviction_weight", "max_positions": 20},
    {"type": "vol_parity", "max_positions": 20},
    {"type": "salami_v2", "max_positions": 20},
]

REBALANCE_FREQS = ["monthly", "weekly"]

MOMENTUM_PARAMS = [
    {"lookback_days": 252, "skip_days": 21},
    {"lookback_days": 189, "skip_days": 21},
    {"lookback_days": 126, "skip_days": 21},
]


# ---------------------------------------------------------------------------
# Single run
# ---------------------------------------------------------------------------

def run_one(
    price_data: dict,
    indicator_data: dict,
    universe: Universe,
    price_store: PriceStore,
    signal_config: dict,
    rm_config: dict,
    allocator_config: dict,
    start_date: str,
    end_date: str,
    rebalance_freq: str = "monthly",
    commission_bps: float = 25,
    min_hold_days: int = 3,
    top_n: int = 20,
    initial_nav: float = 1_000_000,
    penalty_box_days: int = 0,
    verbose: bool = False,
) -> dict:
    """Run a single backtest configuration. Returns metrics dict."""

    signal_engine = SignalEngine(
        indicator_data=indicator_data,
        mode=signal_config["mode"],
        momentum_lookback=signal_config.get("momentum_lookback", 252),
        momentum_skip=signal_config.get("momentum_skip", 21),
        momentum_weight=signal_config.get("momentum_weight", 1.0),
        pacman_weight=signal_config.get("pacman_weight", 0.0),
        mario_weight=signal_config.get("mario_weight", 0.0),
        er_threshold=signal_config.get("er_threshold", 0.0),
        pacman_agree_threshold=signal_config.get("pacman_agree_threshold", 0.0),
        active_universe_window=signal_config.get("active_universe_window", 0),
        active_universe_top_n=signal_config.get("active_universe_top_n", 30),
        active_universe_dd_penalty=signal_config.get("active_universe_dd_penalty", 0.5),
        active_universe_mom_weight=signal_config.get("active_universe_mom_weight", 0.5),
    )

    rm_policy = build_rm_policy(rm_config)
    allocator = build_allocator(allocator_config)

    engine = BacktestEngine(
        price_store=price_store,
        signal_engine=signal_engine,
        rm_policy=rm_policy,
        allocator=allocator,
        universe=universe,
        initial_nav=initial_nav,
        commission_bps=commission_bps,
        min_hold_days=min_hold_days,
        top_n_signals=top_n,
        rebalance_freq=rebalance_freq,
        fill_at_close=True,
        verbose=verbose,
        penalty_box_days=penalty_box_days,
        penalty_box_exclude_trails=False,     # legacy — use trail_cooldown_days in RM
        use_reentry_sizing=False,             # opt-in graduated re-entry sizing
    )

    results = engine.run(start_date, end_date, indicator_data)
    metrics = results["metrics"]

    # Tag with config info
    metrics["signal_mode"] = signal_config["mode"]
    metrics["rm_policy"] = rm_policy.name()
    metrics["allocator"] = allocator.name()
    metrics["rebalance_freq"] = rebalance_freq
    metrics["commission_bps"] = commission_bps
    metrics["start_date"] = start_date
    metrics["end_date"] = end_date

    return metrics


# ---------------------------------------------------------------------------
# Benchmark computation
# ---------------------------------------------------------------------------

def compute_benchmarks(price_data: dict, universe: Universe, start_date: str, end_date: str) -> dict:
    spy_bh = compute_benchmark(price_data, "SPY", start_date, end_date)
    all_equity = [t for t in universe.all_tickers_ever() if not universe.is_defensive(t)]
    ew_bh = compute_ew_benchmark(price_data, all_equity, start_date, end_date)
    return {"spy_bh": spy_bh, "ew_bh": ew_bh}


# ---------------------------------------------------------------------------
# Results formatting
# ---------------------------------------------------------------------------

RESULT_COLUMNS = [
    "signal_mode", "rm_policy", "allocator", "rebalance_freq",
    "sharpe", "ann_return_pct", "mdd_pct", "calmar", "sortino",
    "avg_exposure_pct", "n_trades", "avg_hold_days",
    "win_rate_pct", "win_loss_ratio", "total_commission",
]


def format_results_table(results: list[dict], benchmarks: dict) -> str:
    lines = []
    lines.append("=" * 120)
    lines.append("BACKTEST RESULTS")
    lines.append("=" * 120)

    # Benchmarks
    spy = benchmarks.get("spy_bh", {})
    ew = benchmarks.get("ew_bh", {})
    lines.append(f"\nBENCHMARKS:")
    lines.append(f"  S&P B&H (SPY):  Sharpe={spy.get('sharpe','n/a'):.3f}  Ann%={spy.get('ann_return_pct','n/a'):.1f}%  MDD={spy.get('mdd_pct','n/a'):.1f}%  Calmar={spy.get('calmar','n/a'):.3f}  Exposure=100%")
    lines.append(f"  EW B&H:         Sharpe={ew.get('sharpe','n/a'):.3f}  Ann%={ew.get('ann_return_pct','n/a'):.1f}%  MDD={ew.get('mdd_pct','n/a'):.1f}%  Calmar={ew.get('calmar','n/a'):.3f}  Exposure=100%")
    lines.append("")

    # Results table header
    hdr = (
        f"{'Signal':<22} {'RM':<35} {'Alloc':<25} {'Freq':<8} "
        f"{'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Sortino':>7} "
        f"{'Exp%':>6} {'Trades':>7} {'Hold':>6} {'WR%':>6} {'W/L':>6}"
    )
    lines.append(hdr)
    lines.append("-" * 120)

    # Sort by Sharpe descending
    sorted_results = sorted(results, key=lambda x: x.get("sharpe", -99), reverse=True)

    for r in sorted_results:
        row = (
            f"{str(r.get('signal_mode','')):<22} "
            f"{str(r.get('rm_policy','')):<35} "
            f"{str(r.get('allocator','')):<25} "
            f"{str(r.get('rebalance_freq','')):<8} "
            f"{r.get('sharpe', 0):>7.3f} "
            f"{r.get('ann_return_pct', 0):>7.1f} "
            f"{r.get('mdd_pct', 0):>7.1f} "
            f"{r.get('calmar', 0):>7.3f} "
            f"{r.get('sortino', 0):>7.3f} "
            f"{r.get('avg_exposure_pct', 0):>6.1f} "
            f"{r.get('n_trades', 0):>7d} "
            f"{r.get('avg_hold_days', 0):>6.1f} "
            f"{r.get('win_rate_pct', 0):>6.1f} "
            f"{r.get('win_loss_ratio', 0):>6.3f}"
        )
        lines.append(row)

    lines.append("=" * 120)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Sweep modes
# ---------------------------------------------------------------------------

def run_baseline(price_data, indicator_data, universe, price_store, start_date, end_date, **kwargs) -> list[dict]:
    """Momentum-only baseline on expanded universe."""
    print("Running baseline: momentum-only, equal-weight, no RM")
    result = run_one(
        price_data=price_data,
        indicator_data=indicator_data,
        universe=universe,
        price_store=price_store,
        signal_config={"mode": "momentum", "momentum_lookback": 252, "momentum_skip": 21},
        rm_config={"type": "none"},
        allocator_config={"type": "equal_weight", "max_positions": 20},
        start_date=start_date,
        end_date=end_date,
        **kwargs,
    )
    return [result]


def run_signal_sweep(price_data, indicator_data, universe, price_store, start_date, end_date, **kwargs) -> list[dict]:
    """Sweep all signal modes with no RM and equal-weight allocation."""
    results = []
    n = len(SIGNAL_MODES)
    for i, sig_cfg in enumerate(SIGNAL_MODES, 1):
        print(f"  [{i}/{n}] signal={sig_cfg['mode']}")
        try:
            r = run_one(
                price_data=price_data,
                indicator_data=indicator_data,
                universe=universe,
                price_store=price_store,
                signal_config=sig_cfg,
                rm_config={"type": "none"},
                allocator_config={"type": "equal_weight", "max_positions": 20},
                start_date=start_date,
                end_date=end_date,
                **kwargs,
            )
            results.append(r)
        except Exception as e:
            print(f"    ERROR: {e}")
    return results


def run_rm_sweep(price_data, indicator_data, universe, price_store, start_date, end_date, signal_mode: str = "composite", **kwargs) -> list[dict]:
    """Sweep all RM policies with the given signal mode and equal-weight allocation."""
    # Best composite config from signal sweep
    signal_configs = {
        "momentum":    {"mode": "momentum",  "momentum_lookback": 252, "momentum_skip": 21},
        "composite":   {"mode": "composite", "momentum_lookback": 252, "momentum_skip": 21,
                        "momentum_weight": 0.5, "pacman_weight": 0.3, "mario_weight": 0.2},
        "momentum_d2exit": {"mode": "momentum_d2exit", "momentum_lookback": 252, "momentum_skip": 21,
                            "momentum_weight": 0.6, "pacman_weight": 0.3, "mario_weight": 0.1},
    }
    sig_cfg = signal_configs.get(signal_mode, signal_configs["composite"])
    results = []
    n = len(RM_CONFIGS)
    for i, rm_cfg in enumerate(RM_CONFIGS, 1):
        print(f"  [{i}/{n}] signal={signal_mode} rm={rm_cfg['type']}")
        try:
            r = run_one(
                price_data=price_data,
                indicator_data=indicator_data,
                universe=universe,
                price_store=price_store,
                signal_config=sig_cfg,
                rm_config=rm_cfg,
                allocator_config={"type": "equal_weight", "max_positions": 20},
                start_date=start_date,
                end_date=end_date,
                **kwargs,
            )
            results.append(r)
        except Exception as e:
            print(f"    ERROR: {e}")
    return results


def run_allocator_sweep(price_data, indicator_data, universe, price_store, start_date, end_date, **kwargs) -> list[dict]:
    """Sweep all allocators with momentum signal and no RM."""
    results = []
    n = len(ALLOCATOR_CONFIGS)
    for i, alloc_cfg in enumerate(ALLOCATOR_CONFIGS, 1):
        print(f"  [{i}/{n}] allocator={alloc_cfg['type']}")
        try:
            r = run_one(
                price_data=price_data,
                indicator_data=indicator_data,
                universe=universe,
                price_store=price_store,
                signal_config={"mode": "momentum", "momentum_lookback": 252, "momentum_skip": 21},
                rm_config={"type": "none"},
                allocator_config=alloc_cfg,
                start_date=start_date,
                end_date=end_date,
                **kwargs,
            )
            results.append(r)
        except Exception as e:
            print(f"    ERROR: {e}")
    return results


def run_full_sweep(price_data, indicator_data, universe, price_store, start_date, end_date, **kwargs) -> list[dict]:
    """Full grid: top signal modes × top RM policies × equal-weight."""
    top_signals = SIGNAL_MODES[:4]  # limit for speed
    top_rm = RM_CONFIGS[:6]
    results = []
    total = len(top_signals) * len(top_rm)
    i = 0
    for sig_cfg in top_signals:
        for rm_cfg in top_rm:
            i += 1
            print(f"  [{i}/{total}] signal={sig_cfg['mode']} rm={rm_cfg['type']}")
            try:
                r = run_one(
                    price_data=price_data,
                    indicator_data=indicator_data,
                    universe=universe,
                    price_store=price_store,
                    signal_config=sig_cfg,
                    rm_config=rm_cfg,
                    allocator_config={"type": "equal_weight", "max_positions": 20},
                    start_date=start_date,
                    end_date=end_date,
                    **kwargs,
                )
                results.append(r)
            except Exception as e:
                print(f"    ERROR: {e}")
    return results


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="TimonSignalLab parameter sweep")
    parser.add_argument("--mode", default="baseline",
                        choices=["baseline", "signal_sweep", "rm_sweep", "allocator_sweep", "full_sweep"],
                        help="Sweep mode")
    parser.add_argument("--start", default="2006-01-01", help="Backtest start date")
    parser.add_argument("--end",   default="2024-12-31", help="Backtest end date")
    parser.add_argument("--commission", type=float, default=25.0, help="Commission in bps (default 25)")
    parser.add_argument("--top-n", type=int, default=20, help="Top N signals to trade")
    parser.add_argument("--rebalance", default="monthly", choices=["daily", "weekly", "monthly"])
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--no-save", action="store_true", help="Don't save results to disk")
    parser.add_argument("--signal", default="composite", help="Signal mode for rm_sweep/allocator_sweep")
    args = parser.parse_args()

    assert args.commission >= 15, "Commission must be >= 15bps"

    RESULTS_DIR.mkdir(exist_ok=True)

    print("=" * 60)
    print("TimonSignalLab — Parameter Sweep")
    print("=" * 60)
    print(f"Mode       : {args.mode}")
    print(f"Period     : {args.start} → {args.end}")
    print(f"Commission : {args.commission}bps")
    print(f"Top-N      : {args.top_n}")
    print(f"Rebalance  : {args.rebalance}")
    print()

    # Load universe
    print("Loading universe...")
    universe = Universe()

    # Load price data
    print("Loading price data...")
    all_tickers = universe.all_tickers_ever()
    price_data = load_price_data(all_tickers, start_date=args.start, end_date=args.end)
    print(f"  Loaded {len(price_data)} tickers")

    # Precompute indicators
    print("Precomputing indicators (this takes a minute)...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    print(f"  Done in {time.time() - t0:.1f}s")

    # Build price store
    price_store = PriceStore(price_data)

    # Compute benchmarks
    print("Computing benchmarks...")
    benchmarks = compute_benchmarks(price_data, universe, args.start, args.end)
    spy = benchmarks["spy_bh"]
    ew = benchmarks["ew_bh"]
    print(f"  SPY B&H: Sharpe={spy.get('sharpe',0):.3f}  Ann={spy.get('ann_return_pct',0):.1f}%  MDD={spy.get('mdd_pct',0):.1f}%")
    print(f"  EW  B&H: Sharpe={ew.get('sharpe',0):.3f}  Ann={ew.get('ann_return_pct',0):.1f}%  MDD={ew.get('mdd_pct',0):.1f}%")
    print()

    # Run sweep
    common_kwargs = dict(
        commission_bps=args.commission,
        min_hold_days=3,
        top_n=args.top_n,
        rebalance_freq=args.rebalance,
        verbose=args.verbose,
    )

    print(f"Running {args.mode}...")
    t0 = time.time()

    if args.mode == "baseline":
        results = run_baseline(price_data, indicator_data, universe, price_store, args.start, args.end, **common_kwargs)
    elif args.mode == "signal_sweep":
        results = run_signal_sweep(price_data, indicator_data, universe, price_store, args.start, args.end, **common_kwargs)
    elif args.mode == "rm_sweep":
        results = run_rm_sweep(price_data, indicator_data, universe, price_store, args.start, args.end, signal_mode=args.signal, **common_kwargs)
    elif args.mode == "allocator_sweep":
        results = run_allocator_sweep(price_data, indicator_data, universe, price_store, args.start, args.end, **common_kwargs)
    elif args.mode == "full_sweep":
        results = run_full_sweep(price_data, indicator_data, universe, price_store, args.start, args.end, **common_kwargs)
    else:
        raise ValueError(f"Unknown mode: {args.mode}")

    elapsed = time.time() - t0
    print(f"\nCompleted {len(results)} runs in {elapsed:.1f}s")

    # Format and print results
    table = format_results_table(results, benchmarks)
    print()
    print(table)

    # Save results
    if not args.no_save:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = RESULTS_DIR / f"sweep_{args.mode}_{ts}.csv"
        txt_path = RESULTS_DIR / f"sweep_{args.mode}_{ts}.txt"
        bench_path = RESULTS_DIR / f"sweep_{args.mode}_{ts}_benchmarks.json"

        results_df = pd.DataFrame(results)
        results_df.to_csv(csv_path, index=False)

        with open(txt_path, "w") as f:
            f.write(table)

        with open(bench_path, "w") as f:
            json.dump(benchmarks, f, indent=2, default=str)

        print(f"\nResults saved:")
        print(f"  {csv_path}")
        print(f"  {txt_path}")
        print(f"  {bench_path}")


if __name__ == "__main__":
    main()
