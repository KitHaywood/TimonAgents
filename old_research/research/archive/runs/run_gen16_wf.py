"""
run_gen16_wf.py — Gen 16: Walk-Forward Validation
===================================================
Rolling walk-forward for Gen16 champion (pb21_flat):
  - IS window:  3 years
  - OOS window: 1 year
  - Step:       1 year
  - Coverage:   2006-2024 (18 years → 15 IS folds, 15 OOS years)

Also runs the same walk-forward for Gen15_A (pb=0, old engine) as a
direct comparison baseline.

Walk-forward windows (IS start → IS end | OOS start → OOS end):
  2006-2008 | 2009
  2007-2009 | 2010
  2008-2010 | 2011
  ...
  2018-2020 | 2021
  2019-2021 | 2022
  2020-2022 | 2023
  2021-2023 | 2024

Acceptance criterion:
  - Median OOS Calmar >= 0.80 (robust across regimes)
  - Positive OOS return in >= 10/15 folds (66%+)
  - No OOS fold worse than -20% Ann%
  - IS/OOS Calmar ratio <= 2.5 (no severe overfitting)
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM
from signals import SignalEngine, load_price_data, precompute_indicators
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}

G15A_SIG = dict(
    mode="composite_ewlsr",
    momentum_lookback=252,
    momentum_skip=21,
    momentum_weight=0.6,
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)

IS_YEARS  = 3
OOS_YEARS = 1
STEP_YEARS = 1
DATA_START = 2006
DATA_END   = 2024


def _make_rm(penalty_box_days: int) -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(
    price_store: PriceStore,
    indicator_data: dict,
    universe,
    penalty_box_days: int,
) -> BacktestEngine:
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(indicator_data=indicator_data, **G15A_SIG),
        rm_policy=_make_rm(penalty_box_days),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=penalty_box_days,
    )


def build_wf_windows() -> list[tuple[str, str, str, str]]:
    """
    Build rolling walk-forward windows.
    Returns list of (is_start, is_end, oos_start, oos_end) as ISO date strings.
    """
    windows = []
    year = DATA_START
    while True:
        is_start = year
        is_end   = year + IS_YEARS - 1
        oos_start = is_end + 1
        oos_end   = oos_start + OOS_YEARS - 1
        if oos_end > DATA_END:
            break
        windows.append((
            f"{is_start}-01-01", f"{is_end}-12-31",
            f"{oos_start}-01-01", f"{oos_end}-12-31",
        ))
        year += STEP_YEARS
    return windows


def run_wf(
    price_store: PriceStore,
    indicator_data: dict,
    universe,
    windows: list,
    penalty_box_days: int,
    label: str,
) -> list[dict]:
    """Run walk-forward for a single config across all windows."""
    results = []
    n = len(windows)
    for i, (is_start, is_end, oos_start, oos_end) in enumerate(windows, 1):
        fold_label = f"{oos_start[:4]}"  # OOS year as fold name
        t0 = time.time()
        try:
            # IS run
            eng_is = make_engine(price_store, indicator_data, universe, penalty_box_days)
            res_is = eng_is.run(is_start, is_end, indicator_data)
            m_is = res_is["metrics"]

            # OOS run (fresh engine, same params)
            eng_oos = make_engine(price_store, indicator_data, universe, penalty_box_days)
            res_oos = eng_oos.run(oos_start, oos_end, indicator_data)
            m_oos = res_oos["metrics"]

            elapsed = time.time() - t0
            print(f"  [{i:2d}/{n}] {label} fold={fold_label}  "
                  f"IS({is_start[:4]}-{is_end[:4]}): Sh={m_is['sharpe']:.3f} "
                  f"Ann={m_is['ann_return_pct']:.1f}% Cal={m_is['calmar']:.3f}  "
                  f"OOS({oos_start[:4]}): Sh={m_oos['sharpe']:.3f} "
                  f"Ann={m_oos['ann_return_pct']:.1f}% Cal={m_oos['calmar']:.3f}  "
                  f"({elapsed:.0f}s)")

            results.append({
                "label": label,
                "fold": fold_label,
                "is_start": is_start, "is_end": is_end,
                "oos_start": oos_start, "oos_end": oos_end,
                "penalty_box_days": penalty_box_days,
                "is_sharpe": m_is["sharpe"], "is_ann": m_is["ann_return_pct"],
                "is_mdd": m_is["mdd_pct"], "is_calmar": m_is["calmar"],
                "oos_sharpe": m_oos["sharpe"], "oos_ann": m_oos["ann_return_pct"],
                "oos_mdd": m_oos["mdd_pct"], "oos_calmar": m_oos["calmar"],
                "oos_wr": m_oos.get("win_rate_pct", 0),
                "oos_trades": m_oos["n_trades"],
            })
        except Exception as e:
            print(f"  [{i:2d}/{n}] {label} fold={fold_label}  ERROR: {e}")
            import traceback; traceback.print_exc()
    return results


def print_wf_summary(results: list[dict], label: str) -> dict:
    """Print per-fold table and aggregate statistics. Returns summary dict."""
    df = pd.DataFrame([r for r in results if r["label"] == label])
    if df.empty:
        print(f"  No results for {label}")
        return {}

    print(f"\n{'─'*90}")
    print(f"  {label} — Per-fold results")
    print(f"{'─'*90}")
    print(f"  {'Fold':>5}  {'IS period':<12}  {'IS Ann%':>8} {'IS Cal':>7}  "
          f"{'OOS Ann%':>9} {'OOS MDD%':>9} {'OOS Cal':>8} {'OOS WR%':>8} {'T':>5}")
    print(f"  {'─'*85}")
    for _, r in df.iterrows():
        is_period = f"{r['is_start'][:4]}-{r['is_end'][:4]}"
        print(f"  {r['fold']:>5}  {is_period:<12}  "
              f"{r['is_ann']:>8.1f} {r['is_calmar']:>7.3f}  "
              f"{r['oos_ann']:>9.1f} {r['oos_mdd']:>9.1f} "
              f"{r['oos_calmar']:>8.3f} {r['oos_wr']:>8.1f} {r['oos_trades']:>5.0f}")

    # Aggregate stats
    oos_cals = df["oos_calmar"].values
    oos_anns = df["oos_ann"].values
    oos_mdds = df["oos_mdd"].values
    is_cals  = df["is_calmar"].values

    n_pos = int((oos_anns > 0).sum())
    n_folds = len(df)
    median_cal = float(np.median(oos_cals))
    mean_cal   = float(np.mean(oos_cals))
    worst_ann  = float(np.min(oos_anns))
    best_ann   = float(np.max(oos_anns))
    mean_ann   = float(np.mean(oos_anns))
    worst_mdd  = float(np.min(oos_mdds))
    is_oos_ratio = float(np.mean(is_cals) / max(mean_cal, 1e-6))

    print(f"\n  Aggregate ({label}):")
    print(f"    OOS Calmar:  median={median_cal:.3f}  mean={mean_cal:.3f}  "
          f"min={min(oos_cals):.3f}  max={max(oos_cals):.3f}")
    print(f"    OOS Ann%:    mean={mean_ann:.1f}%  worst={worst_ann:.1f}%  best={best_ann:.1f}%")
    print(f"    OOS MDD%:    worst={worst_mdd:.1f}%")
    print(f"    Positive OOS folds: {n_pos}/{n_folds} ({100*n_pos/n_folds:.0f}%)")
    print(f"    IS/OOS Calmar ratio: {is_oos_ratio:.2f}x")

    # Acceptance checks
    print(f"\n  Acceptance checks ({label}):")
    checks = [
        ("Median OOS Calmar >= 0.80",   median_cal >= 0.80),
        ("Positive OOS Ann% in >= 10/15 folds", n_pos >= 10),
        ("No OOS fold worse than -20% Ann%",    worst_ann >= -20.0),
        ("IS/OOS Calmar ratio <= 2.5",  is_oos_ratio <= 2.5),
    ]
    all_pass = True
    for desc, passed in checks:
        icon = "✓" if passed else "✗"
        print(f"    {icon} {desc}: {'PASS' if passed else 'FAIL'}")
        if not passed:
            all_pass = False
    print(f"  → {'ALL PASS' if all_pass else 'SOME CHECKS FAILED'}")

    return {
        "label": label,
        "median_oos_calmar": median_cal,
        "mean_oos_calmar": mean_cal,
        "mean_oos_ann": mean_ann,
        "worst_oos_ann": worst_ann,
        "worst_oos_mdd": worst_mdd,
        "n_positive_folds": n_pos,
        "n_folds": n_folds,
        "is_oos_ratio": is_oos_ratio,
        "all_pass": all_pass,
    }


def main():
    windows = build_wf_windows()
    n_windows = len(windows)

    print("=" * 80)
    print("TimonSignalLab — Gen 16: Walk-Forward Validation")
    print(f"IS={IS_YEARS}yr / OOS={OOS_YEARS}yr / Step={STEP_YEARS}yr  |  {n_windows} folds")
    print(f"OOS years: {windows[0][2][:4]} → {windows[-1][2][:4]}")
    print("Configs: Gen16 (pb21_flat) vs Gen15_A (pb=0, baseline)")
    print("=" * 80)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print(f"Loaded {len(price_data)} tickers")

    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=False)
    print(f"Precompute done: {time.time()-t0:.1f}s")

    price_store = PriceStore(price_data)

    all_results = []

    # Gen16: pb=21
    print(f"\n{'='*80}")
    print("Running Gen16 (pb=21) walk-forward...")
    print(f"{'='*80}")
    r16 = run_wf(price_store, indicator_data, universe, windows, 21, "Gen16_pb21")
    all_results.extend(r16)

    # Gen15_A baseline: pb=0
    print(f"\n{'='*80}")
    print("Running Gen15_A (pb=0) walk-forward...")
    print(f"{'='*80}")
    r15 = run_wf(price_store, indicator_data, universe, windows, 0, "Gen15A_pb00")
    all_results.extend(r15)

    # Save raw results
    df = pd.DataFrame(all_results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen16_walkforward_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # Summary tables
    print(f"\n{'='*90}")
    print("WALK-FORWARD SUMMARY")
    print(f"{'='*90}")
    s16 = print_wf_summary(all_results, "Gen16_pb21")
    s15 = print_wf_summary(all_results, "Gen15A_pb00")

    # Head-to-head comparison
    if s16 and s15:
        print(f"\n{'='*80}")
        print("HEAD-TO-HEAD: Gen16 (pb=21) vs Gen15_A (pb=0)")
        print(f"{'='*80}")
        metrics = [
            ("Median OOS Calmar", "median_oos_calmar", ".3f"),
            ("Mean OOS Calmar",   "mean_oos_calmar",   ".3f"),
            ("Mean OOS Ann%",     "mean_oos_ann",      ".1f"),
            ("Worst OOS Ann%",    "worst_oos_ann",     ".1f"),
            ("Worst OOS MDD%",    "worst_oos_mdd",     ".1f"),
            ("Positive folds",    "n_positive_folds",  "d"),
            ("IS/OOS ratio",      "is_oos_ratio",      ".2f"),
        ]
        print(f"  {'Metric':<25} {'Gen16':>10} {'Gen15_A':>10} {'Delta':>10}")
        print(f"  {'─'*58}")
        for name, key, fmt in metrics:
            v16 = s16.get(key, 0)
            v15 = s15.get(key, 0)
            delta = v16 - v15
            sign = "+" if delta >= 0 else ""
            if fmt == "d":
                print(f"  {name:<25} {v16:>10d} {v15:>10d} {sign}{delta:>9d}")
            else:
                print(f"  {name:<25} {v16:>10{fmt}} {v15:>10{fmt}} {sign}{delta:>9{fmt}}")

    # Per-fold OOS Calmar comparison
    df16 = pd.DataFrame([r for r in all_results if r["label"] == "Gen16_pb21"]).set_index("fold")
    df15 = pd.DataFrame([r for r in all_results if r["label"] == "Gen15A_pb00"]).set_index("fold")
    if not df16.empty and not df15.empty:
        print(f"\n  Per-fold OOS Calmar comparison:")
        print(f"  {'Fold':>5}  {'Gen16 Cal':>10} {'Gen15 Cal':>10} {'Delta':>8} {'Winner':>8}")
        print(f"  {'─'*48}")
        for fold in sorted(df16.index):
            if fold not in df15.index:
                continue
            c16 = df16.loc[fold, "oos_calmar"]
            c15 = df15.loc[fold, "oos_calmar"]
            delta = c16 - c15
            winner = "Gen16" if delta > 0 else "Gen15"
            sign = "+" if delta >= 0 else ""
            print(f"  {fold:>5}  {c16:>10.3f} {c15:>10.3f} {sign}{delta:>7.3f} {winner:>8}")

        gen16_wins = sum(1 for f in df16.index if f in df15.index and df16.loc[f, "oos_calmar"] > df15.loc[f, "oos_calmar"])
        total_folds = sum(1 for f in df16.index if f in df15.index)
        print(f"\n  Gen16 wins: {gen16_wins}/{total_folds} folds")


if __name__ == "__main__":
    main()
