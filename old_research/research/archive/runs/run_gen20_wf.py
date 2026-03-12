"""
run_gen20_wf.py — Gen 20: Walk-Forward Validation (multi-timescale blend)
=========================================================================
Validates full_blend_g60_w04 (Ann% alternative) vs Gen19 baseline across
16 rolling 3yr IS / 1yr OOS folds (2009-2024).

Question: Is full_blend_g60_w04's Full Ann=9.6% robust across all regimes,
or is it driven by a few exceptional years?

Acceptance for Ann% alternative:
  - Median OOS Calmar >= 1.50 (relaxed — this is an Ann% config, not Cal config)
  - Positive OOS Ann% in >= 10/16 folds
  - No OOS fold worse than -20% Ann%
  - Mean OOS Ann% >= 10% (the Ann% objective)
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
from signals import (
    SignalEngine, _cross_sectional_rank, load_price_data, precompute_indicators,
    compute_momentum_signal, compute_pacman_signal, compute_mario_signal,
    compute_ewlsr_signal,
)
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

G17_SIG_BASE = dict(
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}

IS_YEARS   = 3
OOS_YEARS  = 1
STEP_YEARS = 1
DATA_START = 2006
DATA_END   = 2024

MOM_TIMESCALES   = [(252, 21), (126, 21), (63, 5), (21, 2)]
MOM_BLEND_WEIGHTS = [0.4, 0.3, 0.2, 0.1]

CONFIGS_TO_TEST = {
    "gen20_blend":  ("full_blend", 0.60, 0.40),   # Ann% alternative
    "gen19_mom050": ("gate_252d",  0.50, 0.60),    # Gen19 baseline
}


def compute_blend_momentum(indicator_data, dt, eligible_tickers):
    all_raw = []
    for (lookback, skip), w in zip(MOM_TIMESCALES, MOM_BLEND_WEIGHTS):
        raw = compute_momentum_signal(
            indicator_data, dt, eligible_tickers,
            lookback_days=lookback, skip_days=skip,
        )
        all_raw.append((raw, w))
    common = set(all_raw[0][0].keys())
    for raw, _ in all_raw[1:]:
        common &= set(raw.keys())
    if not common:
        return {}
    eligible_common = [t for t in eligible_tickers if t in common]
    blend = {}
    for raw, w in all_raw:
        ranked = _cross_sectional_rank({t: raw[t] for t in eligible_common})
        for t, r in ranked.items():
            blend[t] = blend.get(t, 0.0) + w * r
    if blend:
        mn, mx = min(blend.values()), max(blend.values())
        rng = mx - mn
        if rng > 1e-10:
            blend = {t: (v - mn) / rng for t, v in blend.items()}
    return blend


class BlendMomSignalEngine(SignalEngine):
    def __init__(self, *args, blend_mode="gate_only",
                 blend_gate_threshold=0.60, blend_rank_weight=0.6, **kwargs):
        super().__init__(*args, **kwargs)
        self.blend_mode = blend_mode
        self.blend_gate_threshold = blend_gate_threshold
        self.blend_rank_weight = blend_rank_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        if self.blend_mode == "gate_252d":
            # Gen19: hard 252d gate
            raw_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=252, skip_days=21,
            )
            gated = [t for t in eligible_tickers
                     if raw_mom.get(t, -999) >= self.blend_gate_threshold]
            if not gated:
                return []
            return super().get_signals(dt, gated, top_n=top_n)

        blend = compute_blend_momentum(self.indicator_data, dt, eligible_tickers)
        if not blend:
            return []
        blend_eligible = list(blend.keys())

        if self.blend_mode == "full_blend":
            gated = [t for t in blend_eligible if blend[t] >= self.blend_gate_threshold]
            if not gated:
                return []
            pac = compute_pacman_signal(self.indicator_data, dt, gated)
            mar = compute_mario_signal(self.indicator_data, dt, gated)
            ewl = compute_ewlsr_signal(self.indicator_data, dt, gated, self.ewlsr_col)
            blend_g = {t: blend[t] for t in gated}
            pac_r = _cross_sectional_rank(pac)
            mar_r = _cross_sectional_rank(mar)
            ewl_r = _cross_sectional_rank(ewl)
            common = set(blend_g) & set(pac_r) & set(mar_r) & set(ewl_r)
            w_b = self.blend_rank_weight
            w_p = self.pacman_weight
            w_m = self.mario_weight
            w_e = self.ewlsr_weight
            total = w_b + w_p + w_m + w_e
            ranked = {
                t: (w_b * blend_g[t] + w_p * pac_r[t] + w_m * mar_r[t] + w_e * ewl_r[t]) / total
                for t in common
            }
            sorted_tickers = sorted(ranked, key=ranked.get, reverse=True)
            return [{"ticker": t, "score": ranked[t], "direction": "long"}
                    for t in sorted_tickers[:top_n]]
        return []


def _make_rm() -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.04, hwm_hurdle=0.05, trail_stop=-0.03,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, blend_mode, gate_thr, rank_w):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=BlendMomSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr",
            momentum_lookback=252,
            momentum_skip=21,
            momentum_weight=0.6,
            blend_mode=blend_mode,
            blend_gate_threshold=gate_thr,
            blend_rank_weight=rank_w,
            **G17_SIG_BASE,
        ),
        rm_policy=_make_rm(),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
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


def run_wf(price_store, indicator_data, universe, windows, label, blend_mode, gate_thr, rank_w):
    results = []
    n = len(windows)
    for i, (is_start, is_end, oos_start, oos_end) in enumerate(windows, 1):
        fold = oos_start[:4]
        t0 = time.time()
        try:
            eng_is = make_engine(price_store, indicator_data, universe, blend_mode, gate_thr, rank_w)
            res_is = eng_is.run(is_start, is_end, indicator_data)
            m_is = res_is["metrics"]

            eng_oos = make_engine(price_store, indicator_data, universe, blend_mode, gate_thr, rank_w)
            res_oos = eng_oos.run(oos_start, oos_end, indicator_data)
            m_oos = res_oos["metrics"]

            elapsed = time.time() - t0
            print(f"  [{i:2d}/{n}] {label} fold={fold}  "
                  f"IS: Ann={m_is['ann_return_pct']:.1f}% Cal={m_is['calmar']:.3f} T={m_is['n_trades']}  "
                  f"OOS: Ann={m_oos['ann_return_pct']:.1f}% Cal={m_oos['calmar']:.3f} "
                  f"WR={m_oos.get('win_rate_pct',0):.1f}% T={m_oos['n_trades']} ({elapsed:.0f}s)")

            results.append({
                "label": label, "fold": fold,
                "is_ann": m_is["ann_return_pct"], "is_calmar": m_is["calmar"],
                "is_trades": m_is["n_trades"],
                "oos_ann": m_oos["ann_return_pct"], "oos_mdd": m_oos["mdd_pct"],
                "oos_calmar": m_oos["calmar"], "oos_wr": m_oos.get("win_rate_pct", 0),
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

    print(f"\n{'─'*85}")
    print(f"  {label} — Per-fold")
    print(f"{'─'*85}")
    print(f"  {'Fold':>5}  {'IS Ann%':>8} {'IS Cal':>7} {'IS T':>5}  "
          f"{'OOS Ann%':>9} {'OOS MDD%':>9} {'OOS Cal':>8} {'OOS WR%':>8} {'OOS T':>6}")
    print(f"  {'─'*83}")
    for _, r in df.iterrows():
        print(f"  {r['fold']:>5}  "
              f"{r['is_ann']:>8.1f} {r['is_calmar']:>7.3f} {r['is_trades']:>5.0f}  "
              f"{r['oos_ann']:>9.1f} {r['oos_mdd']:>9.1f} "
              f"{r['oos_calmar']:>8.3f} {r['oos_wr']:>8.1f} {r['oos_trades']:>6.0f}")

    print(f"\n  Aggregate ({label}):")
    print(f"    OOS Calmar: median={median_cal:.3f}  mean={mean_cal:.3f}  "
          f"min={min(oos_cals):.3f}  max={max(oos_cals):.3f}")
    print(f"    OOS Ann%:   mean={mean_ann:.1f}%  worst={worst_ann:.1f}%")
    print(f"    Positive OOS folds: {n_pos}/{n_folds} ({100*n_pos/n_folds:.0f}%)")
    print(f"    IS/OOS Calmar ratio: {is_oos_ratio:.2f}x")

    print(f"\n  Acceptance checks ({label}) — Ann% alternative:")
    checks = [
        ("Median OOS Calmar >= 1.50",           median_cal >= 1.50),
        ("Positive OOS Ann% in >= 10/16 folds", n_pos >= 10),
        ("No OOS fold worse than -20% Ann%",    worst_ann >= -20.0),
        ("Mean OOS Ann% >= 10%",                mean_ann >= 10.0),
    ]
    all_pass = True
    for desc, passed in checks:
        icon = "✓" if passed else "✗"
        print(f"    {icon} {desc}: {'PASS' if passed else 'FAIL'}")
        if not passed:
            all_pass = False
    print(f"  → {'ALL PASS' if all_pass else 'SOME CHECKS FAILED'}")

    return {
        "label": label, "median_oos_calmar": median_cal, "mean_oos_calmar": mean_cal,
        "mean_oos_ann": mean_ann, "worst_oos_ann": worst_ann,
        "n_positive_folds": n_pos, "n_folds": n_folds,
        "is_oos_ratio": is_oos_ratio, "all_pass": all_pass,
    }


def main():
    windows = build_wf_windows()
    n_windows = len(windows)

    print("=" * 80)
    print("TimonSignalLab — Gen 20: Walk-Forward Validation (blend vs Gen19)")
    print(f"IS={IS_YEARS}yr / OOS={OOS_YEARS}yr / Step={STEP_YEARS}yr  |  {n_windows} folds")
    print("Acceptance (Ann% alternative): Median OOS Cal >= 1.50, Mean OOS Ann% >= 10%")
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

    for label, (blend_mode, gate_thr, rank_w) in CONFIGS_TO_TEST.items():
        print(f"\n{'='*80}")
        print(f"Running {label} ({blend_mode}, gate={gate_thr}, rw={rank_w})...")
        print(f"{'='*80}")
        r = run_wf(price_store, indicator_data, universe, windows,
                   label, blend_mode, gate_thr, rank_w)
        all_results.extend(r)

    df_all = pd.DataFrame(all_results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen20_walkforward_{ts}.csv"
    df_all.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    print(f"\n{'='*85}")
    print("WALK-FORWARD SUMMARY")
    print(f"{'='*85}")
    summaries = {}
    for label in CONFIGS_TO_TEST:
        s = print_summary(all_results, label)
        summaries[label] = s

    # Head-to-head
    print(f"\n{'='*85}")
    print("HEAD-TO-HEAD COMPARISON")
    print(f"{'='*85}")
    metrics = [
        ("Median OOS Calmar",  "median_oos_calmar", ".3f"),
        ("Mean OOS Calmar",    "mean_oos_calmar",   ".3f"),
        ("Mean OOS Ann%",      "mean_oos_ann",      ".1f"),
        ("Worst OOS Ann%",     "worst_oos_ann",     ".1f"),
        ("Positive folds",     "n_positive_folds",  "d"),
        ("IS/OOS ratio",       "is_oos_ratio",      ".2f"),
        ("All pass",           "all_pass",          ""),
    ]
    labels = list(CONFIGS_TO_TEST.keys())
    header = f"  {'Metric':<28}" + "".join(f" {l:>18}" for l in labels)
    print(header)
    print(f"  {'─'*68}")
    for name, key, fmt in metrics:
        row = f"  {name:<28}"
        for l in labels:
            v = summaries.get(l, {}).get(key, "N/A")
            if fmt == "":
                row += f" {'PASS' if v else 'FAIL':>18}"
            elif fmt == "d":
                row += f" {v:>18d}" if isinstance(v, int) else f" {'N/A':>18}"
            else:
                row += f" {v:>18{fmt}}" if isinstance(v, (int, float)) else f" {'N/A':>18}"
        print(row)

    # Per-fold comparison
    dfs = {l: pd.DataFrame([r for r in all_results if r["label"] == l]).set_index("fold")
           for l in CONFIGS_TO_TEST}
    common_folds = sorted(set.intersection(*[set(d.index) for d in dfs.values()]))
    print(f"\n  Per-fold OOS Calmar:")
    header2 = f"  {'Fold':>5}" + "".join(f" {l:>18}" for l in labels) + f"  {'Best':>16}"
    print(header2)
    print(f"  {'─'*65}")
    for fold in common_folds:
        vals = {l: dfs[l].loc[fold, "oos_calmar"] for l in labels}
        best = max(vals, key=vals.get)
        row = f"  {fold:>5}" + "".join(f" {vals[l]:>18.3f}" for l in labels) + f"  {best:>16}"
        print(row)

    print(f"\n  Per-fold OOS Ann%:")
    header3 = f"  {'Fold':>5}" + "".join(f" {l:>18}" for l in labels)
    print(header3)
    print(f"  {'─'*45}")
    for fold in common_folds:
        row = f"  {fold:>5}" + "".join(f" {dfs[l].loc[fold,'oos_ann']:>18.1f}" for l in labels)
        print(row)

    print(f"\n  Fold wins (OOS Calmar):")
    for l in labels:
        wins = sum(1 for fold in common_folds
                   if dfs[l].loc[fold, "oos_calmar"] == max(dfs[ll].loc[fold, "oos_calmar"] for ll in labels))
        print(f"    {l}: {wins}/{len(common_folds)} folds")


if __name__ == "__main__":
    main()
