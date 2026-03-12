"""
run_gen30.py — Gen 30: Diversified Alpha — 20%+ Ann / ≤15% MDD / ≥8 names
============================================================================
Gen29 champion (D_g15_mpp25_td40_tb20) delivers 21.2% Ann / -11.0% MDD but
with only 5-8 concentrated positions (mpp=25%). Too aggressive.

Target: 20%+ Ann, ≤15% MDD, ≥8 positions at all times (mpp ≤ 12.5%).

Approach — sweep across all levers:
  A) Allocator: mpp={10,11.5,12.5,14,15}% with normalise=False, tv=2.0%
     → find which diversification level still hits 20%+ Ann
  B) Gate sweep: lower gates (0.05-0.20) to widen opportunity set
  C) RM sweep: stop/hurdle/trail re-optimisation for diversified portfolio
     (wider stops may work because each position contributes less to MDD)
  D) Regime tightening sweep: td/tb combos for MDD control
  E) Cadence: weekly vs biweekly
  F) Penalty box: 14/21/42 days
  G) EqualWeight alternative: compare vol-parity nF vs equal-weight
  H) Combined best ideas
"""
from __future__ import annotations

import time
from datetime import datetime
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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
OOS_START  = "2016-01-01"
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


def _make_rm(stop, hurdle, trail, tighten_deg=0.40, tighten_bad=0.20):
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


def _vp_nf(mpp, tv=0.020):
    """VolParity normalise=False config."""
    return {"type": "vol_parity", "max_positions": 20,
            "target_vol_pct": tv, "normalise": False,
            "max_position_pct": mpp, "min_position_pct": 0.01}


def _ew(n, mpp):
    """EqualWeight config."""
    return {"type": "equal_weight", "max_positions": n,
            "max_position_pct": mpp, "min_position_pct": 0.01,
            "scale_up_when_few": True}


def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # ══════════════════════════════════════════════════════════════════════
    # BASELINE — Gen29 champion reference (for comparison)
    # ══════════════════════════════════════════════════════════════════════
    _add("REF_g29_mpp25", dict(
        mom_thr=0.15, abs_pos=True, alloc_cfg=_vp_nf(0.25),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        rebalance_freq="weekly", pb=21,
    ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE A: mpp sweep — how much Ann% do we lose per mpp step?
    # Fixed: gate=0.15, abs=True, Gen29 RM, weekly, pb=21
    # ══════════════════════════════════════════════════════════════════════
    for mpp in [0.10, 0.115, 0.125, 0.14, 0.15, 0.18, 0.20]:
        _add(f"A_mpp{int(mpp*1000):03d}", dict(
            mom_thr=0.15, abs_pos=True, alloc_cfg=_vp_nf(mpp),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            rebalance_freq="weekly", pb=21,
        ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE B: Gate sweep at key mpp values
    # Lower gate → more names pass filter → more positions → more exposure
    # ══════════════════════════════════════════════════════════════════════
    for mpp in [0.10, 0.125, 0.14]:
        for gate in [0.05, 0.08, 0.10, 0.12, 0.20]:
            for abs_pos in [True, False]:
                tag = "abs" if abs_pos else "noabs"
                _add(f"B_mpp{int(mpp*1000):03d}_g{int(gate*100):02d}_{tag}", dict(
                    mom_thr=gate, abs_pos=abs_pos, alloc_cfg=_vp_nf(mpp),
                    stop=-0.04, hurdle=0.03, trail=-0.03,
                    tighten_deg=0.40, tighten_bad=0.20,
                    rebalance_freq="weekly", pb=21,
                ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE C: RM sweep at mpp=12.5% (the 8-name target)
    # With more positions, each contributes less to MDD → can afford
    # wider stops to let winners run
    # ══════════════════════════════════════════════════════════════════════
    for stop in [-0.03, -0.04, -0.05, -0.06, -0.08]:
        for hurdle in [0.02, 0.03, 0.05]:
            for trail in [-0.02, -0.03, -0.04, -0.05]:
                _add(f"C_s{int(abs(stop)*100):02d}_h{int(hurdle*100):02d}_t{int(abs(trail)*100):02d}", dict(
                    mom_thr=0.15, abs_pos=True, alloc_cfg=_vp_nf(0.125),
                    stop=stop, hurdle=hurdle, trail=trail,
                    tighten_deg=0.40, tighten_bad=0.20,
                    rebalance_freq="weekly", pb=21,
                ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE D: Regime tightening sweep at mpp=12.5%
    # ══════════════════════════════════════════════════════════════════════
    for td, tb in [(0.20, 0.10), (0.30, 0.15), (0.35, 0.20),
                   (0.50, 0.25), (0.60, 0.30)]:
        _add(f"D_td{int(td*100):02d}_tb{int(tb*100):02d}", dict(
            mom_thr=0.15, abs_pos=True, alloc_cfg=_vp_nf(0.125),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=td, tighten_bad=tb,
            rebalance_freq="weekly", pb=21,
        ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE E: Cadence + penalty box
    # ══════════════════════════════════════════════════════════════════════
    for freq in ["weekly", "biweekly"]:
        for pb in [14, 21, 42]:
            _add(f"E_{freq[:2]}_pb{pb}", dict(
                mom_thr=0.15, abs_pos=True, alloc_cfg=_vp_nf(0.125),
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                rebalance_freq=freq, pb=pb,
            ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE F: EqualWeight alternative at various position counts
    # ══════════════════════════════════════════════════════════════════════
    for n in [8, 10, 12, 15]:
        mpp = round(1.0 / n, 4)
        _add(f"F_ew_n{n}", dict(
            mom_thr=0.15, abs_pos=True,
            alloc_cfg=_ew(n, min(mpp, 0.125)),
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            rebalance_freq="weekly", pb=21,
        ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE G: Combined best ideas — lower gate + wider RM at mpp=12.5%
    # Hypothesis: lower gate fills more slots; wider RM lets them breathe
    # ══════════════════════════════════════════════════════════════════════
    for gate in [0.05, 0.10, 0.15]:
        for stop, trail in [(-0.05, -0.04), (-0.06, -0.05), (-0.08, -0.05)]:
            for td, tb in [(0.40, 0.20), (0.50, 0.25)]:
                _add(f"G_g{int(gate*100):02d}_s{int(abs(stop)*100):02d}_t{int(abs(trail)*100):02d}_td{int(td*100):02d}", dict(
                    mom_thr=gate, abs_pos=True, alloc_cfg=_vp_nf(0.125),
                    stop=stop, hurdle=0.03, trail=trail,
                    tighten_deg=td, tighten_bad=tb,
                    rebalance_freq="weekly", pb=21,
                ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE H: "Best of both" — mpp=14% (slightly above 12.5%, still ~7-8 names)
    #   with lower gate + wider stops + tighter regime
    # ══════════════════════════════════════════════════════════════════════
    for gate in [0.10, 0.15]:
        for stop, trail in [(-0.05, -0.04), (-0.06, -0.05)]:
            for td, tb in [(0.40, 0.20), (0.50, 0.25)]:
                _add(f"H_mpp140_g{int(gate*100):02d}_s{int(abs(stop)*100):02d}_t{int(abs(trail)*100):02d}_td{int(td*100):02d}", dict(
                    mom_thr=gate, abs_pos=True, alloc_cfg=_vp_nf(0.14),
                    stop=stop, hurdle=0.03, trail=trail,
                    tighten_deg=td, tighten_bad=tb,
                    rebalance_freq="weekly", pb=21,
                ))

    return configs


PERIODS = [
    ("Full", START, END),
    ("OOS",  OOS_START, END),
]


def make_engine(price_store, indicator_data, universe, cfg):
    sig_eng = MomFilterSignalEngine(
        indicator_data=indicator_data,
        min_mom_threshold=cfg["mom_thr"],
        require_abs_positive=cfg["abs_pos"],
        mode="composite_ewlsr", momentum_lookback=252, momentum_skip=21,
        momentum_weight=0.6, **G17_BASE,
    )
    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=_make_rm(
            cfg["stop"], cfg["hurdle"], cfg["trail"],
            cfg["tighten_deg"], cfg["tighten_bad"],
        ),
        allocator=build_allocator(cfg["alloc_cfg"]),
        universe=universe,
        initial_nav=INITIAL_NAV,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=cfg["rebalance_freq"],
        fill_at_close=True,
        verbose=False,
        penalty_box_days=cfg["pb"],
    )


def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    print("=" * 110)
    print("TimonSignalLab — Gen 30: Diversified Alpha — 20%+ Ann / ≤15% MDD / ≥8 names")
    print(f"Configs: {len(configs)}  |  Periods: {len(PERIODS)}  |  Total runs: {total}")
    print("=" * 110)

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
                daily_df = result["daily"]
                avg_pos = float(daily_df["n_positions"].mean()) if "n_positions" in daily_df.columns else 0.0
                min_pos = int(daily_df["n_positions"].min()) if "n_positions" in daily_df.columns else 0
                med_pos = float(daily_df["n_positions"].median()) if "n_positions" in daily_df.columns else 0.0
                elapsed = time.time() - t0
                row = {
                    "config": cfg_label, "period": period_name,
                    "sharpe": m["sharpe"], "ann_pct": m["ann_return_pct"],
                    "mdd_pct": m["mdd_pct"], "calmar": m["calmar"],
                    "wr_pct": m["win_rate_pct"], "n_trades": m["n_trades"],
                    "avg_exp": m["avg_exposure_pct"],
                    "avg_pos": round(avg_pos, 1),
                    "min_pos": min_pos,
                    "med_pos": round(med_pos, 1),
                    "avg_hold": m["avg_hold_days"],
                }
                results.append(row)

                # Flag configs meeting all three targets
                meets_ann = m["ann_return_pct"] >= 20
                meets_mdd = m["mdd_pct"] >= -15
                meets_pos = avg_pos >= 7.5  # ~8 names on average
                tag = "★" if meets_ann and meets_mdd and meets_pos and period_name == "Full" else \
                      "✓" if meets_ann and meets_mdd and period_name == "Full" else " "

                print(f"[{run_idx:3d}/{total}]{tag} {cfg_label:45s} {period_name:5s}  "
                      f"Ann={m['ann_return_pct']:5.1f}% MDD={m['mdd_pct']:6.1f}% "
                      f"Cal={m['calmar']:6.3f} Sh={m['sharpe']:5.3f} "
                      f"WR={m['win_rate_pct']:4.1f}% T={m['n_trades']:4d} "
                      f"Pos={avg_pos:4.1f}/{min_pos} Exp={m['avg_exposure_pct']:4.0f}% ({elapsed:.0f}s)")
            except Exception as e:
                print(f"[{run_idx:3d}/{total}]  {cfg_label:45s} {period_name:5s}  ERROR: {e}")

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS_DIR / f"gen30_diversified_{ts}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved: {csv_path}")

    # ── Summary tables ─────────────────────────────────────────────────
    full = df[df["period"] == "Full"].copy()
    oos  = df[df["period"] == "OOS"].copy()

    # Triple-target hits: Ann≥20%, MDD≥-15%, Pos≥7.5
    print("\n" + "=" * 110)
    print("★ TRIPLE TARGET: Full Ann% ≥ 20% AND MDD ≥ -15% AND Avg Pos ≥ 8")
    print("=" * 110)
    hits = full[(full["ann_pct"] >= 20) & (full["mdd_pct"] >= -15) & (full["avg_pos"] >= 7.5)]
    if len(hits) > 0:
        for _, r in hits.sort_values("calmar", ascending=False).iterrows():
            print(f"  ★ {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                  f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  Pos={r['avg_pos']:4.1f}/{r['min_pos']}  "
                  f"WR={r['wr_pct']:4.1f}%  Exp={r['avg_exp']:4.0f}%")
    else:
        print("  No configs hit all three targets.")

    # Closest to target
    print("\n" + "=" * 110)
    print("CLOSEST TO TARGET (weighted gap score, lower = better)")
    print("=" * 110)
    full_scored = full.copy()
    full_scored["gap"] = (
        (20 - full_scored["ann_pct"]).clip(lower=0) * 2 +
        (-15 - full_scored["mdd_pct"]).clip(lower=0) * 3 +
        (7.5 - full_scored["avg_pos"]).clip(lower=0) * 1
    )
    for _, r in full_scored.sort_values("gap").head(25).iterrows():
        tag = "★" if r["ann_pct"] >= 20 and r["mdd_pct"] >= -15 and r["avg_pos"] >= 7.5 else \
              "✓" if r["ann_pct"] >= 20 and r["mdd_pct"] >= -15 else " "
        print(f"  {tag} {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  "
              f"WR={r['wr_pct']:4.1f}%  Exp={r['avg_exp']:4.0f}%  gap={r['gap']:.2f}")

    # Phase A breakdown — mpp impact
    print("\n" + "=" * 110)
    print("PHASE A BREAKDOWN — Ann% vs mpp (diversification cost curve)")
    print("=" * 110)
    phase_a = full[full["config"].str.startswith(("A_", "REF_"))].sort_values("ann_pct", ascending=False)
    for _, r in phase_a.iterrows():
        bar = "█" * max(1, int(r["ann_pct"]))
        print(f"  {r['config']:25s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Cal={r['calmar']:6.3f}  {bar}")

    # MDD-compliant at ≥8 positions
    print("\n" + "=" * 110)
    print("MDD-COMPLIANT (≥ -15%) WITH ≥8 AVG POS: Top 15 by Ann%")
    print("=" * 110)
    compliant = full[(full["mdd_pct"] >= -15) & (full["avg_pos"] >= 7.5)].sort_values("ann_pct", ascending=False)
    for _, r in compliant.head(15).iterrows():
        tag = "★" if r["ann_pct"] >= 20 else "✓"
        print(f"  {tag} {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  "
              f"WR={r['wr_pct']:4.1f}%  Exp={r['avg_exp']:4.0f}%")

    # OOS performance of top full-period configs
    print("\n" + "=" * 110)
    print("OOS PERFORMANCE — Top 20 by Ann%")
    print("=" * 110)
    for _, r in oos.sort_values("ann_pct", ascending=False).head(20).iterrows():
        print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  Pos={r['avg_pos']:4.1f}  "
              f"WR={r['wr_pct']:4.1f}%  Exp={r['avg_exp']:4.0f}%")


if __name__ == "__main__":
    main()
