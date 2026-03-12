"""
run_gen23_wf.py — Gen 23: Walk-Forward Validation (mom045 weekly champion)
==========================================================================
Validates the Gen23 champion (mom>=0.45, weekly rebalance) across 16 rolling
3yr IS / 1yr OOS folds.

Champion from Gen23 sweep:
  mom045_weekly: gate=0.45, weekly, stop=-4%, hurdle=+5%, trail=-3%
  → OOS Cal=3.403, OOS Ann=19.6%, MDD=-5.8%

Comparison configs:
  mom050_monthly: Gen19 baseline (gate=0.50, monthly) → OOS Cal=2.661
  mom045_monthly: gate=0.45, monthly → OOS Cal=2.625
  mom050_weekly:  gate=0.50, weekly  → OOS Cal=2.649

Acceptance:
  - Median OOS Calmar >= 2.661 (beat Gen19 WF baseline)
  - Positive OOS Ann% in >= 10/16 folds
  - No OOS fold worse than -20% Ann%
  - IS/OOS Calmar ratio <= 3.0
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
from signals import SignalEngine, load_price_data, precompute_indicators, compute_momentum_signal
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}

G17_SIG = dict(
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

CONFIGS_TO_TEST = {
    "mom045_weekly":  (0.45, "weekly"),    # Gen23 champion
    "mom050_weekly":  (0.50, "weekly"),    # Gen19 weekly
    "mom045_monthly": (0.45, "monthly"),   # Gen23 monthly variant
    "mom050_monthly": (0.50, "monthly"),   # Gen19 baseline
}

STOP, HURDLE, TRAIL = -0.04, 0.05, -0.03


class MomFilterSignalEngine(SignalEngine):
    def __init__(self, *args, min_mom_threshold: float = 0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold

    def get_signals(self, dt, eligible_tickers, top_n=20):
        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))
        if self.min_mom_threshold <= 0.0:
            return signals[:top_n]
        raw_mom = compute_momentum_signal(
            self.indicator_data, dt, eligible_tickers,
            lookback_days=self.momentum_lookback,
            skip_days=self.momentum_skip,
        )
        filtered = [s for s in signals if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]
        return filtered[:top_n]


def _make_rm() -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=STOP, hwm_hurdle=HURDLE, trail_stop=TRAIL,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, mom_threshold, rebalance_freq):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=MomFilterSignalEngine(
            indicator_data=indicator_data,
            min_mom_threshold=mom_threshold,
            **G17_SIG,
        ),
        rm_policy=_make_rm(),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=rebalance_freq,
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


def build_wf_windows():
    windows = []
    year = DATA_START
    while True:
        is_start  = year
        is_end    = year + IS_YEARS - 1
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


def run_wf(price_store, indicator_data, universe, windows, label, mom_threshold, rebalance_freq):
    results = []
    n = len(windows)
    for i, (is_start, is_end, oos_start, oos_end) in enumerate(windows, 1):
        fold = oos_start[:4]
        t0 = time.time()
        try:
            eng_is = make_engine(price_store, indicator_data, universe, mom_threshold, rebalance_freq)
            res_is = eng_is.run(is_start, is_end, indicator_data)
            m_is = res_is["metrics"]

            eng_oos = make_engine(price_store, indicator_data, universe, mom_threshold, rebalance_freq)
            res_oos = eng_oos.run(oos_start, oos_end, indicator_data)
            m_oos = res_oos["metrics"]

            elapsed = time.time() - t0
            print(f"  [{i:2d}/{n}] {label} fold={fold}  "
                  f"IS({is_start[:4]}-{is_end[:4]}): Ann={m_is['ann_return_pct']:.1f}% "
                  f"Cal={m_is['calmar']:.3f} T={m_is['n_trades']}  "
                  f"OOS({oos_start[:4]}): Ann={m_oos['ann_return_pct']:.1f}% "
                  f"Cal={m_oos['calmar']:.3f} WR={m_oos.get('win_rate_pct',0):.1f}% "
                  f"T={m_oos['n_trades']} ({elapsed:.0f}s)")

            results.append({
                "label": label, "fold": fold,
                "is_start": is_start, "is_end": is_end,
                "oos_start": oos_start, "oos_end": oos_end,
                "mom_threshold": mom_threshold, "rebalance_freq": rebalance_freq,
                "is_sharpe": m_is["sharpe"], "is_ann": m_is["ann_return_pct"],
                "is_mdd": m_is["mdd_pct"], "is_calmar": m_is["calmar"],
                "is_trades": m_is["n_trades"],
                "oos_sharpe": m_oos["sharpe"], "oos_ann": m_oos["ann_return_pct"],
                "oos_mdd": m_oos["mdd_pct"], "oos_calmar": m_oos["calmar"],
                "oos_wr": m_oos.get("win_rate_pct", 0),
                "oos_trades": m_oos["n_trades"],
            })
        except Exception as e:
            print(f"  [{i:2d}/{n}] {label} fold={fold}  ERROR: {e}")
            import traceback; traceback.print_exc()
    return results


def print_summary(results, label):
    df = pd.DataFrame([r for r in results if r["label"] == label])
    if df.empty:
        return {}

    oos_cals = df["oos_calmar"].values
    oos_anns = df["oos_ann"].values
    is_cals  = df["is_calmar"].values
    n_pos    = int((oos_anns > 0).sum())
    n_folds  = len(df)
    median_cal = float(np.median(oos_cals))
    mean_cal   = float(np.mean(oos_cals))
    mean_ann   = float(np.mean(oos_anns))
    worst_ann  = float(np.min(oos_anns))
    is_oos_ratio = float(np.mean(is_cals) / max(mean_cal, 1e-6))

    print(f"\n{'─'*90}")
    print(f"  {label} — Per-fold")
    print(f"{'─'*90}")
    print(f"  {'Fold':>5}  {'IS period':<12}  {'IS Ann%':>8} {'IS Cal':>7} {'IS T':>5}  "
          f"{'OOS Ann%':>9} {'OOS MDD%':>9} {'OOS Cal':>8} {'OOS WR%':>8} {'OOS T':>6}")
    print(f"  {'─'*88}")
    for _, r in df.iterrows():
        ip = f"{r['is_start'][:4]}-{r['is_end'][:4]}"
        print(f"  {r['fold']:>5}  {ip:<12}  "
              f"{r['is_ann']:>8.1f} {r['is_calmar']:>7.3f} {r['is_trades']:>5.0f}  "
              f"{r['oos_ann']:>9.1f} {r['oos_mdd']:>9.1f} "
              f"{r['oos_calmar']:>8.3f} {r['oos_wr']:>8.1f} {r['oos_trades']:>6.0f}")

    print(f"\n  Aggregate ({label}):")
    print(f"    OOS Calmar: median={median_cal:.3f}  mean={mean_cal:.3f}  "
          f"min={min(oos_cals):.3f}  max={max(oos_cals):.3f}")
    print(f"    OOS Ann%:   mean={mean_ann:.1f}%  worst={worst_ann:.1f}%")
    print(f"    Positive OOS folds: {n_pos}/{n_folds} ({100*n_pos/n_folds:.0f}%)")
    print(f"    IS/OOS Calmar ratio: {is_oos_ratio:.2f}x")

    GEN19_WF_MEDIAN = 3.206
    print(f"\n  Acceptance checks ({label}):")
    checks = [
        (f"Median OOS Calmar >= {GEN19_WF_MEDIAN} (beat Gen19 WF)", median_cal >= GEN19_WF_MEDIAN),
        ("Positive OOS Ann% in >= 10/16 folds",                      n_pos >= 10),
        ("No OOS fold worse than -20% Ann%",                         worst_ann >= -20.0),
        ("IS/OOS Calmar ratio <= 3.0",                               is_oos_ratio <= 3.0),
    ]
    all_pass = True
    for desc, passed in checks:
        icon = "✓" if passed else "✗"
        print(f"    {icon} {desc}: {'PASS' if passed else 'FAIL'}")
        if not passed:
            all_pass = False
    print(f"  → {'ALL PASS — NEW CHAMPION' if all_pass else 'SOME CHECKS FAILED'}")

    return {
        "label": label,
        "median_oos_calmar": median_cal,
        "mean_oos_calmar": mean_cal,
        "mean_oos_ann": mean_ann,
        "worst_oos_ann": worst_ann,
        "n_positive_folds": n_pos,
        "n_folds": n_folds,
        "is_oos_ratio": is_oos_ratio,
        "all_pass": all_pass,
    }


def main():
    windows = build_wf_windows()
    n_windows = len(windows)

    print("=" * 90)
    print("TimonSignalLab — Gen 23: Walk-Forward Validation (mom045 weekly champion)")
    print(f"IS={IS_YEARS}yr / OOS={OOS_YEARS}yr / Step={STEP_YEARS}yr  |  {n_windows} folds")
    print(f"Configs: {list(CONFIGS_TO_TEST.keys())}")
    print(f"RM: stop={STOP*100:.0f}%, hurdle={HURDLE*100:.0f}%, trail={TRAIL*100:.0f}%, pb=21")
    print(f"Acceptance: Median OOS Cal >= 3.206 (Gen19 WF baseline)")
    print("=" * 90)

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

    for label, (mom_thr, rebal) in CONFIGS_TO_TEST.items():
        print(f"\n{'='*90}")
        print(f"Running {label} (gate={mom_thr}, rebal={rebal}) walk-forward...")
        print(f"{'='*90}")
        r = run_wf(price_store, indicator_data, universe, windows, label, mom_thr, rebal)
        all_results.extend(r)

    # Save
    df_all = pd.DataFrame(all_results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen23_walkforward_{ts}.csv"
    df_all.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # Summaries
    print(f"\n{'='*90}")
    print("WALK-FORWARD SUMMARY")
    print(f"{'='*90}")
    summaries = {}
    for label in CONFIGS_TO_TEST:
        s = print_summary(all_results, label)
        summaries[label] = s

    # Head-to-head
    print(f"\n{'='*90}")
    print("HEAD-TO-HEAD COMPARISON")
    print(f"{'='*90}")
    metrics = [
        ("Median OOS Calmar", "median_oos_calmar", ".3f"),
        ("Mean OOS Calmar",   "mean_oos_calmar",   ".3f"),
        ("Mean OOS Ann%",     "mean_oos_ann",       ".1f"),
        ("Worst OOS Ann%",    "worst_oos_ann",     ".1f"),
        ("Positive folds",    "n_positive_folds",  "d"),
        ("IS/OOS ratio",      "is_oos_ratio",      ".2f"),
        ("All pass",          "all_pass",          ""),
    ]
    labels = list(CONFIGS_TO_TEST.keys())
    header = f"  {'Metric':<32}" + "".join(f" {l:>16}" for l in labels)
    print(header)
    print(f"  {'─'*100}")
    for name, key, fmt in metrics:
        row = f"  {name:<32}"
        for l in labels:
            v = summaries.get(l, {}).get(key, "N/A")
            if fmt == "":
                row += f" {'PASS' if v else 'FAIL':>16}"
            elif fmt == "d":
                row += f" {v:>16d}" if isinstance(v, int) else f" {'N/A':>16}"
            else:
                row += f" {v:>16{fmt}}" if isinstance(v, (int, float)) else f" {'N/A':>16}"
        print(row)

    # Per-fold OOS Calmar comparison
    dfs = {l: pd.DataFrame([r for r in all_results if r["label"] == l]).set_index("fold")
           for l in CONFIGS_TO_TEST}
    common_folds = sorted(set.intersection(*[set(d.index) for d in dfs.values()]))

    print(f"\n  Per-fold OOS Calmar:")
    header2 = f"  {'Fold':>5}" + "".join(f" {l:>16}" for l in labels) + f"  {'Best':>16}"
    print(header2)
    print(f"  {'─'*90}")
    for fold in common_folds:
        vals = {l: dfs[l].loc[fold, "oos_calmar"] for l in labels}
        best = max(vals, key=vals.get)
        row = f"  {fold:>5}" + "".join(f" {vals[l]:>16.3f}" for l in labels) + f"  {best:>16}"
        print(row)

    print(f"\n  Fold wins:")
    for l in labels:
        wins = sum(1 for fold in common_folds
                   if dfs[l].loc[fold, "oos_calmar"] == max(dfs[ll].loc[fold, "oos_calmar"] for ll in labels))
        print(f"    {l}: {wins}/{len(common_folds)} folds")

    # Final verdict
    print(f"\n{'='*90}")
    print("FINAL VERDICT")
    print(f"{'='*90}")
    best_label = max(summaries, key=lambda l: summaries[l].get("median_oos_calmar", 0))
    best_s = summaries[best_label]
    print(f"  Best config by median OOS Calmar: {best_label}")
    print(f"  Median OOS Cal={best_s['median_oos_calmar']:.3f}  "
          f"Mean OOS Cal={best_s['mean_oos_calmar']:.3f}  "
          f"Mean OOS Ann={best_s['mean_oos_ann']:.1f}%  "
          f"IS/OOS={best_s['is_oos_ratio']:.2f}x  "
          f"{'ALL PASS' if best_s['all_pass'] else 'SOME FAIL'}")


if __name__ == "__main__":
    main()
