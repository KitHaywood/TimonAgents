"""
run_gen22_wf.py — Gen 22: Walk-Forward Validation (normalise=False champions)
==============================================================================
Validates the top normalise=False configs across 16 rolling 3yr IS / 1yr OOS folds.

Configs from Gen22 sweep:
  Gen20 nF tv=0.3% weekly: OOS Ann=25.2%, OOS Cal=3.299, MDD=-20.1%
  Gen19 nF tv=0.5% weekly: OOS Ann=24.2%, OOS Cal=2.899, MDD=-16.1%

Key question: Is the massive IS/OOS divergence a sign of overfit, or robust alpha?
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

MOM_TS = [(252, 21), (126, 21), (63, 5), (21, 2)]
MOM_W  = [0.4, 0.3, 0.2, 0.1]

# (label, signal_type, mom_threshold, alloc_config, rebalance_freq, stop, hurdle, trail)
CONFIGS_TO_TEST = {
    "gen20_nF_tv003_w": {
        "signal": "blend", "gate": 0.60, "rank_w": 0.40,
        "alloc": {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.003,
                  "normalise": False, "max_position_pct": 0.15, "min_position_pct": 0.01},
        "rebal": "weekly", "stop": -0.04, "hurdle": 0.02, "trail": -0.03,
    },
    "gen19_nF_tv005_w": {
        "signal": "mom_gate", "gate": 0.50,
        "alloc": {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                  "normalise": False, "max_position_pct": 0.15, "min_position_pct": 0.01},
        "rebal": "weekly", "stop": -0.04, "hurdle": 0.05, "trail": -0.03,
    },
    "gen20_normT_w": {
        "signal": "blend", "gate": 0.60, "rank_w": 0.40,
        "alloc": {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005,
                  "normalise": True},
        "rebal": "weekly", "stop": -0.04, "hurdle": 0.02, "trail": -0.03,
    },
}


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
            lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
        )
        filtered = [s for s in signals if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]
        return filtered[:top_n]


def _blend_mom(indicator_data, dt, eligible):
    all_raw = [(compute_momentum_signal(indicator_data, dt, eligible,
                                        lookback_days=lb, skip_days=sk), w)
               for (lb, sk), w in zip(MOM_TS, MOM_W)]
    common = set(all_raw[0][0].keys())
    for raw, _ in all_raw[1:]:
        common &= set(raw.keys())
    if not common:
        return {}
    ec = [t for t in eligible if t in common]
    blend: dict[str, float] = {}
    for raw, w in all_raw:
        ranked = _cross_sectional_rank({t: raw[t] for t in ec})
        for t, r in ranked.items():
            blend[t] = blend.get(t, 0.0) + w * r
    mn, mx = min(blend.values()), max(blend.values())
    rng = mx - mn
    if rng > 1e-10:
        blend = {t: (v - mn) / rng for t, v in blend.items()}
    return blend


class BlendMomSignalEngine(SignalEngine):
    def __init__(self, *args, blend_gate_threshold=0.60, blend_rank_weight=0.40, **kwargs):
        super().__init__(*args, **kwargs)
        self.blend_gate_threshold = blend_gate_threshold
        self.blend_rank_weight = blend_rank_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        blend = _blend_mom(self.indicator_data, dt, eligible_tickers)
        if not blend:
            return []
        gated = [t for t in blend if blend[t] >= self.blend_gate_threshold]
        if not gated:
            return []
        pac = compute_pacman_signal(self.indicator_data, dt, gated)
        mar = compute_mario_signal(self.indicator_data, dt, gated)
        ewl = compute_ewlsr_signal(self.indicator_data, dt, gated, self.ewlsr_col)
        bg  = {t: blend[t] for t in gated}
        pr  = _cross_sectional_rank(pac)
        mr  = _cross_sectional_rank(mar)
        er  = _cross_sectional_rank(ewl)
        common = set(bg) & set(pr) & set(mr) & set(er)
        wb = self.blend_rank_weight
        wp, wm, we = self.pacman_weight, self.mario_weight, self.ewlsr_weight
        tot = wb + wp + wm + we
        ranked = {t: (wb*bg[t] + wp*pr[t] + wm*mr[t] + we*er[t]) / tot for t in common}
        st = sorted(ranked, key=ranked.get, reverse=True)
        return [{"ticker": t, "score": ranked[t], "direction": "long"} for t in st[:top_n]]


def _make_rm(stop, hurdle, trail):
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=stop, hwm_hurdle=hurdle, trail_stop=trail,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, cfg):
    if cfg["signal"] == "blend":
        sig_eng = BlendMomSignalEngine(
            indicator_data=indicator_data, mode="composite_ewlsr",
            momentum_lookback=252, momentum_skip=21, momentum_weight=0.6,
            blend_gate_threshold=cfg["gate"], blend_rank_weight=cfg["rank_w"],
            **{k: v for k, v in G17_SIG.items() if k not in ("mode", "momentum_lookback", "momentum_skip", "momentum_weight")},
        )
    else:
        sig_eng = MomFilterSignalEngine(
            indicator_data=indicator_data, min_mom_threshold=cfg["gate"], **G17_SIG,
        )
    return BacktestEngine(
        price_store=price_store, signal_engine=sig_eng,
        rm_policy=_make_rm(cfg["stop"], cfg["hurdle"], cfg["trail"]),
        allocator=build_allocator(cfg["alloc"]),
        universe=universe, initial_nav=1_000_000, commission_bps=25,
        min_hold_days=3, top_n_signals=20, rebalance_freq=cfg["rebal"],
        fill_at_close=True, verbose=False, penalty_box_days=21,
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


def run_wf(price_store, indicator_data, universe, windows, label, cfg):
    results = []
    n = len(windows)
    for i, (is_start, is_end, oos_start, oos_end) in enumerate(windows, 1):
        fold = oos_start[:4]
        t0 = time.time()
        try:
            eng_is = make_engine(price_store, indicator_data, universe, cfg)
            res_is = eng_is.run(is_start, is_end, indicator_data)
            m_is = res_is["metrics"]

            eng_oos = make_engine(price_store, indicator_data, universe, cfg)
            res_oos = eng_oos.run(oos_start, oos_end, indicator_data)
            m_oos = res_oos["metrics"]

            elapsed = time.time() - t0
            print(f"  [{i:2d}/{n}] {label} fold={fold}  "
                  f"IS({is_start[:4]}-{is_end[:4]}): Ann={m_is['ann_return_pct']:.1f}% "
                  f"Cal={m_is['calmar']:.3f} T={m_is['n_trades']}  "
                  f"OOS({oos_start[:4]}): Ann={m_oos['ann_return_pct']:.1f}% "
                  f"Cal={m_oos['calmar']:.3f} MDD={m_oos['mdd_pct']:.1f}% "
                  f"T={m_oos['n_trades']} ({elapsed:.0f}s)")

            results.append({
                "label": label, "fold": fold,
                "is_start": is_start, "is_end": is_end,
                "oos_start": oos_start, "oos_end": oos_end,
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
    oos_mdds = df["oos_mdd"].values
    is_cals  = df["is_calmar"].values
    n_pos    = int((oos_anns > 0).sum())
    n_folds  = len(df)
    median_cal = float(np.median(oos_cals))
    mean_cal   = float(np.mean(oos_cals))
    mean_ann   = float(np.mean(oos_anns))
    worst_ann  = float(np.min(oos_anns))
    worst_mdd  = float(np.min(oos_mdds))
    is_oos_ratio = float(np.mean(is_cals) / max(mean_cal, 1e-6))

    print(f"\n{'─'*90}")
    print(f"  {label} — Per-fold")
    print(f"{'─'*90}")
    print(f"  {'Fold':>5}  {'IS period':<12}  {'IS Ann%':>8} {'IS Cal':>7} {'IS T':>5}  "
          f"{'OOS Ann%':>9} {'OOS MDD%':>9} {'OOS Cal':>8} {'OOS T':>6}")
    print(f"  {'─'*80}")
    for _, r in df.iterrows():
        ip = f"{r['is_start'][:4]}-{r['is_end'][:4]}"
        print(f"  {r['fold']:>5}  {ip:<12}  "
              f"{r['is_ann']:>8.1f} {r['is_calmar']:>7.3f} {r['is_trades']:>5.0f}  "
              f"{r['oos_ann']:>9.1f} {r['oos_mdd']:>9.1f} "
              f"{r['oos_calmar']:>8.3f} {r['oos_trades']:>6.0f}")

    print(f"\n  Aggregate ({label}):")
    print(f"    OOS Calmar: median={median_cal:.3f}  mean={mean_cal:.3f}")
    print(f"    OOS Ann%:   mean={mean_ann:.1f}%  worst={worst_ann:.1f}%")
    print(f"    OOS MDD%:   worst={worst_mdd:.1f}%")
    print(f"    Positive OOS folds: {n_pos}/{n_folds}")
    print(f"    IS/OOS Calmar ratio: {is_oos_ratio:.2f}x")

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
    }


def main():
    windows = build_wf_windows()
    n_windows = len(windows)

    print("=" * 90)
    print("TimonSignalLab — Gen 22: Walk-Forward Validation (normalise=False champions)")
    print(f"IS={IS_YEARS}yr / OOS={OOS_YEARS}yr / Step={STEP_YEARS}yr  |  {n_windows} folds")
    print(f"Configs: {list(CONFIGS_TO_TEST.keys())}")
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

    for label, cfg in CONFIGS_TO_TEST.items():
        print(f"\n{'='*90}")
        print(f"Running {label} walk-forward...")
        print(f"{'='*90}")
        r = run_wf(price_store, indicator_data, universe, windows, label, cfg)
        all_results.extend(r)

    # Save
    df_all = pd.DataFrame(all_results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen22_walkforward_{ts}.csv"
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
    labels = list(CONFIGS_TO_TEST.keys())
    metrics = [
        ("Median OOS Calmar", "median_oos_calmar", ".3f"),
        ("Mean OOS Calmar",   "mean_oos_calmar",   ".3f"),
        ("Mean OOS Ann%",     "mean_oos_ann",       ".1f"),
        ("Worst OOS Ann%",    "worst_oos_ann",     ".1f"),
        ("Worst OOS MDD%",    "worst_oos_mdd",     ".1f"),
        ("Positive folds",    "n_positive_folds",  "d"),
        ("IS/OOS ratio",      "is_oos_ratio",      ".2f"),
    ]
    header = f"  {'Metric':<24}" + "".join(f" {l:>20}" for l in labels)
    print(header)
    print(f"  {'─'*90}")
    for name, key, fmt in metrics:
        row = f"  {name:<24}"
        for l in labels:
            v = summaries.get(l, {}).get(key, "N/A")
            if fmt == "d":
                row += f" {v:>20d}" if isinstance(v, int) else f" {'N/A':>20}"
            else:
                row += f" {v:>20{fmt}}" if isinstance(v, (int, float)) else f" {'N/A':>20}"
        print(row)

    print(f"\n{'='*90}")
    print("FINAL VERDICT")
    print(f"{'='*90}")
    best_label = max(summaries, key=lambda l: summaries[l].get("median_oos_calmar", 0))
    best_s = summaries[best_label]
    print(f"  Best config by median OOS Calmar: {best_label}")
    print(f"  Median OOS Cal={best_s['median_oos_calmar']:.3f}  "
          f"Mean OOS Ann={best_s['mean_oos_ann']:.1f}%  "
          f"Worst MDD={best_s['worst_oos_mdd']:.1f}%  "
          f"IS/OOS={best_s['is_oos_ratio']:.2f}x")


if __name__ == "__main__":
    main()
