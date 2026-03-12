"""
run_gen28.py — Gen 28: Push normalise=False configs toward 22% CAGR
====================================================================
Build on Gen27 findings:
  - E1_nF_tv0.010_dual020: Full 15.1%, MDD -14.0%, OOS 24.2%
  - E4_nF_tv0.010_dual045: Full 11.6%, MDD -6.6%, OOS 21.1%
  - Best regime tightening: td=0.30, tb=0.15

Experiments:
  A) Higher exposure on E1: max_position_pct {15%,20%,25%}, target_vol {1.0%,1.5%,2.0%}
     with regime tightening td=0.30,tb=0.15 to control MDD
  B) Same on E4 (gate=0.45): safer base, can push exposure harder
  C) Hurdle sweep: 0.02 vs 0.05 on best E1/E4 configs
  D) Combined: best exposure + regime + hurdle + wider trail on nF
"""
from __future__ import annotations

import time
from datetime import datetime
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import (
    AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM,
)
from signals import (
    SignalEngine, _cross_sectional_rank, load_price_data, precompute_indicators,
    compute_momentum_signal, compute_pacman_signal, compute_mario_signal,
    compute_ewlsr_signal,
)
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

START, END = "2006-01-01", "2024-12-31"
INITIAL_NAV = 1_000_000

G17_BASE = dict(pacman_weight=0.2, mario_weight=0.1,
                ewlsr_weight=0.1, ewlsr_col="ewlsr_w10_l01")


class MomFilterSignalEngine(SignalEngine):
    """Momentum-gated composite signal with optional absolute return filter."""
    def __init__(self, *args, min_mom_threshold=0.0,
                 require_abs_positive=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold
        self.require_abs_positive = require_abs_positive

    def get_signals(self, dt, eligible_tickers, top_n=20):
        if self.require_abs_positive:
            abs_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=252, skip_days=0,
            )
            eligible_tickers = [t for t in eligible_tickers
                                if abs_mom.get(t, -999) > 0.0]

        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))

        if self.min_mom_threshold > 0.0:
            raw_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
            )
            signals = [s for s in signals
                       if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]

        return signals[:top_n]


def _make_rm(stop, hurdle, trail, tighten_deg=0.15, tighten_bad=0.25):
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=stop, hwm_hurdle=hurdle, trail_stop=trail,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=tighten_deg, regime_tighten_bad=tighten_bad,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def build_configs():
    configs = []

    # ── Phase A: E1 base (gate=0.20, abs filter) — push exposure ───────
    for tv, mpp in product([0.010, 0.015, 0.020, 0.030],
                           [0.15, 0.20, 0.25]):
        alloc = {"type": "vol_parity", "max_positions": 20,
                 "target_vol_pct": tv, "normalise": False,
                 "max_position_pct": mpp, "min_position_pct": 0.01}
        label = f"A_e1_tv{tv:.3f}_mpp{int(mpp*100)}"
        configs.append((label, dict(
            mom_thr=0.20, alloc_cfg=alloc, hurdle=0.05, trail=-0.03,
            tighten_deg=0.30, tighten_bad=0.15,
        )))

    # ── Phase B: E4 base (gate=0.45, abs filter) — push exposure ───────
    for tv, mpp in product([0.010, 0.015, 0.020, 0.030],
                           [0.15, 0.20, 0.25]):
        alloc = {"type": "vol_parity", "max_positions": 20,
                 "target_vol_pct": tv, "normalise": False,
                 "max_position_pct": mpp, "min_position_pct": 0.01}
        label = f"B_e4_tv{tv:.3f}_mpp{int(mpp*100)}"
        configs.append((label, dict(
            mom_thr=0.45, alloc_cfg=alloc, hurdle=0.05, trail=-0.03,
            tighten_deg=0.30, tighten_bad=0.15,
        )))

    # ── Phase C: Hurdle sweep on best E1/E4 combos ─────────────────────
    for hurdle in [0.02, 0.03, 0.07, 0.10]:
        for gate, prefix in [(0.20, "C_e1"), (0.45, "C_e4")]:
            for mpp in [0.20, 0.25]:
                alloc = {"type": "vol_parity", "max_positions": 20,
                         "target_vol_pct": 0.020, "normalise": False,
                         "max_position_pct": mpp, "min_position_pct": 0.01}
                label = f"{prefix}_h{int(hurdle*100):02d}_mpp{int(mpp*100)}"
                configs.append((label, dict(
                    mom_thr=gate, alloc_cfg=alloc, hurdle=hurdle, trail=-0.03,
                    tighten_deg=0.30, tighten_bad=0.15,
                )))

    # ── Phase D: Combined best — wider trail on high-exposure nF ───────
    for trail_val in [-0.04, -0.05, -0.06]:
        for gate, prefix in [(0.20, "D_e1"), (0.45, "D_e4")]:
            alloc = {"type": "vol_parity", "max_positions": 20,
                     "target_vol_pct": 0.020, "normalise": False,
                     "max_position_pct": 0.25, "min_position_pct": 0.01}
            label = f"{prefix}_trail{abs(trail_val)*100:.0f}_mpp25"
            configs.append((label, dict(
                mom_thr=gate, alloc_cfg=alloc, hurdle=0.05, trail=trail_val,
                tighten_deg=0.30, tighten_bad=0.15,
            )))

    # ── Phase E: Gate sweep on nF high exposure ────────────────────────
    for gate in [0.10, 0.30, 0.35, 0.40]:
        alloc = {"type": "vol_parity", "max_positions": 20,
                 "target_vol_pct": 0.020, "normalise": False,
                 "max_position_pct": 0.25, "min_position_pct": 0.01}
        label = f"E_gate{gate:.2f}_tv020_mpp25"
        configs.append((label, dict(
            mom_thr=gate, alloc_cfg=alloc, hurdle=0.05, trail=-0.03,
            tighten_deg=0.30, tighten_bad=0.15,
        )))

    return configs


PERIODS = [
    ("Full", START, END),
    ("OOS",  "2016-01-01", END),
]


def make_engine(price_store, indicator_data, universe, cfg):
    sig_eng = MomFilterSignalEngine(
        indicator_data=indicator_data, min_mom_threshold=cfg["mom_thr"],
        require_abs_positive=True,
        mode="composite_ewlsr", momentum_lookback=252, momentum_skip=21,
        momentum_weight=0.6, **G17_BASE,
    )
    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=_make_rm(
            -0.04, cfg["hurdle"], cfg["trail"],
            cfg["tighten_deg"], cfg["tighten_bad"],
        ),
        allocator=build_allocator(cfg["alloc_cfg"]),
        universe=universe,
        initial_nav=INITIAL_NAV,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="weekly",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    print("=" * 95)
    print("TimonSignalLab — Gen 28: Push nF toward 22% CAGR")
    print(f"Configs: {len(configs)}  |  Periods: {len(PERIODS)}  |  Total runs: {total}")
    print("=" * 95)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date=START, end_date=END)
    print(f"Loaded {len(price_data)} tickers")

    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=False)
    print(f"Precompute done: {time.time()-t0:.1f}s\n")

    price_store = PriceStore(price_data)
    run_idx = 0
    results = []

    for cfg_label, cfg in configs:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, cfg)
                result = eng.run(start, end, indicator_data)
                m = result["metrics"]
                elapsed = time.time() - t0
                row = {
                    "config": cfg_label, "period": period_name,
                    "sharpe": m["sharpe"], "ann_pct": m["ann_return_pct"],
                    "mdd_pct": m["mdd_pct"], "calmar": m["calmar"],
                    "wr_pct": m["win_rate_pct"], "n_trades": m["n_trades"],
                    "avg_exp": m["avg_exposure_pct"],
                }
                results.append(row)
                tag = "*" if period_name == "Full" and m["ann_return_pct"] >= 18 else " "
                print(f"[{run_idx:3d}/{total}]{tag} {cfg_label:35s} {period_name:5s}  "
                      f"Ann={m['ann_return_pct']:5.1f}% MDD={m['mdd_pct']:6.1f}% "
                      f"Cal={m['calmar']:6.3f} Sh={m['sharpe']:5.3f} "
                      f"WR={m['win_rate_pct']:4.1f}% T={m['n_trades']:4d} "
                      f"Exp={m['avg_exposure_pct']:4.0f}% ({elapsed:.0f}s)")
            except Exception as e:
                print(f"[{run_idx:3d}/{total}]  {cfg_label:35s} {period_name:5s}  ERROR: {e}")

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS_DIR / f"gen28_push_{ts}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved: {csv_path}")

    # Summary
    print("\n" + "=" * 95)
    print("FULL PERIOD — Top 20 by Ann% (with MDD ≥ -20%)")
    print("=" * 95)
    top = df[(df["period"] == "Full") & (df["mdd_pct"] >= -20)].sort_values("ann_pct", ascending=False)
    for _, r in top.head(20).iterrows():
        flag = "★" if r["ann_pct"] >= 18 and r["mdd_pct"] >= -14 else "✓" if r["ann_pct"] >= 15 else " "
        print(f"  {flag} {r['config']:35s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}  Exp={r['avg_exp']:4.0f}%")

    print("\n" + "=" * 95)
    print("OOS PERIOD — Top 20 by Ann%")
    print("=" * 95)
    top_oos = df[df["period"] == "OOS"].sort_values("ann_pct", ascending=False)
    for _, r in top_oos.head(20).iterrows():
        flag = "★" if r["ann_pct"] >= 25 else "✓" if r["ann_pct"] >= 20 else " "
        print(f"  {flag} {r['config']:35s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}  Exp={r['avg_exp']:4.0f}%")

    print("\n" + "=" * 95)
    print("TARGET HITS: Full Ann% ≥ 18% AND Full MDD ≥ -14%")
    print("=" * 95)
    hits = df[(df["period"] == "Full") & (df["ann_pct"] >= 18) & (df["mdd_pct"] >= -14)]
    if len(hits) > 0:
        for _, r in hits.sort_values("calmar", ascending=False).iterrows():
            print(f"  ★ {r['config']:35s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}  Exp={r['avg_exp']:4.0f}%")
    else:
        print("  No configs hit 18%/−14%. Closest to target:")
        close = df[(df["period"] == "Full")].copy()
        close["gap"] = (18 - close["ann_pct"]).clip(lower=0) + (-14 - close["mdd_pct"]).clip(lower=0) * 2
        for _, r in close.sort_values("gap").head(10).iterrows():
            print(f"    {r['config']:35s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}  Exp={r['avg_exp']:4.0f}%")


if __name__ == "__main__":
    main()
