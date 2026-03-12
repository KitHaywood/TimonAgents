"""
run_gen31.py — Gen 31: Score-Weighted + Multi-Signal Blend
============================================================
Gen30 showed structural limit of ~6-7 positions with VolParity normalise=False.
Gen31 introduces two key changes:

  1. ScoreWeighted allocator — uses signal score^concentration to determine
     weights, with optional vol-parity blend. Enforces min_positions=10.
  2. composite_v2 signal mode — adds ER rank, distance-from-high, and multi-TF
     agreement as partially uncorrelated signal components.

Targets (user-specified):
  - 20%+ AnnRet       (DEALBREAKER)
  - <15% MDD          (soft target)
  - <20% MDD          (DEALBREAKER)
  - ≥10 positions avg
  - Track churn (turnover)

Approach:
  A) ScoreWeighted allocator sweep (concentration × vol_blend × max_pct)
     with Gen29 composite_ewlsr signal (isolate allocator effect)
  B) composite_v2 signal weight mixes (isolate signal effect)
  C) Gate × Regime softness interaction
  D) RM re-optimisation for the new allocator
  E) Combined best ideas from A-D
"""
from __future__ import annotations

import time
from datetime import datetime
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
    compute_momentum_signal,
)
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

START, END = "2006-01-01", "2024-12-31"
OOS_START  = "2016-01-01"
INITIAL_NAV = 1_000_000


# ── Signal weight presets ──────────────────────────────────────────────

# Gen29 champion weights (composite_ewlsr)
SIG_G29 = dict(
    momentum_weight=0.6, pacman_weight=0.2,
    mario_weight=0.1, ewlsr_weight=0.1,
    er_rank_weight=0.0, dd_from_high_weight=0.0, multi_tf_weight=0.0,
)

# composite_v2 weight mixes (all sum to ~1.0)
SIG_V2_BALANCED = dict(
    momentum_weight=0.35, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.10, dd_from_high_weight=0.10, multi_tf_weight=0.15,
)
SIG_V2_MOM_HEAVY = dict(
    momentum_weight=0.45, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.05, dd_from_high_weight=0.10, multi_tf_weight=0.10,
)
SIG_V2_QUALITY = dict(
    momentum_weight=0.30, pacman_weight=0.10,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.15, dd_from_high_weight=0.15, multi_tf_weight=0.15,
)
SIG_V2_FRESH = dict(
    momentum_weight=0.35, pacman_weight=0.10,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.10, dd_from_high_weight=0.20, multi_tf_weight=0.10,
)
SIG_V2_AGREE = dict(
    momentum_weight=0.30, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.10, dd_from_high_weight=0.10, multi_tf_weight=0.20,
)
SIG_V2_MIN_ER = dict(
    momentum_weight=0.50, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.10, dd_from_high_weight=0.05, multi_tf_weight=0.05,
)
SIG_V2_MIN_MTF = dict(
    momentum_weight=0.45, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.00, dd_from_high_weight=0.05, multi_tf_weight=0.20,
)
SIG_V2_EVEN = dict(
    momentum_weight=0.25, pacman_weight=0.15,
    mario_weight=0.05, ewlsr_weight=0.10,
    er_rank_weight=0.15, dd_from_high_weight=0.15, multi_tf_weight=0.15,
)


# ── MomFilter subclass (same as Gen30) ────────────────────────────────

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


# ── Helpers ────────────────────────────────────────────────────────────

def _make_rm(stop, hurdle, trail, tighten_deg=0.40, tighten_bad=0.20,
             size_mult_bad=0.0):
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=size_mult_bad,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=stop, hwm_hurdle=hurdle, trail_stop=trail,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=tighten_deg, regime_tighten_bad=tighten_bad,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def _sw(conc, vb, mpp, min_pos=10, invest=0.95):
    """ScoreWeighted config."""
    return {"type": "score_weighted", "max_positions": 20,
            "min_positions": min_pos, "concentration": conc,
            "vol_blend": vb, "max_position_pct": mpp,
            "min_position_pct": 0.02, "invest_pct": invest}


def _vp_nf(mpp, tv=0.020):
    """VolParity normalise=False config (Gen29 reference)."""
    return {"type": "vol_parity", "max_positions": 20,
            "target_vol_pct": tv, "normalise": False,
            "max_position_pct": mpp, "min_position_pct": 0.01}


# ── Config builder ─────────────────────────────────────────────────────

def build_configs():
    configs = []
    seen = set()

    def _add(label, cfg):
        if label not in seen:
            seen.add(label)
            configs.append((label, cfg))

    # ══════════════════════════════════════════════════════════════════════
    # REFERENCE — Gen29 champion with VolParity nF (comparison baseline)
    # ══════════════════════════════════════════════════════════════════════
    _add("REF_g29_vpnf_mpp25", dict(
        mode="composite_ewlsr", sig_weights=SIG_G29,
        mom_thr=0.15, abs_pos=True,
        alloc_cfg=_vp_nf(0.25),
        stop=-0.04, hurdle=0.03, trail=-0.03,
        tighten_deg=0.40, tighten_bad=0.20,
        size_mult_bad=0.0,
        rebalance_freq="weekly", pb=21,
    ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE A: ScoreWeighted allocator sweep with Gen29 signal
    # Isolate allocator effect — same composite_ewlsr, new allocator
    # Gate lowered to 0.10 to widen candidate pool for 10+ names
    # ══════════════════════════════════════════════════════════════════════
    for conc in [1.0, 1.5, 2.0]:
        for vb in [0.0, 0.20]:
            for mpp in [0.15, 0.20, 0.25]:
                _add(f"A_c{int(conc*10):02d}_vb{int(vb*100):02d}_mpp{int(mpp*100):02d}",
                     dict(
                    mode="composite_ewlsr", sig_weights=SIG_G29,
                    mom_thr=0.10, abs_pos=True,
                    alloc_cfg=_sw(conc, vb, mpp),
                    stop=-0.04, hurdle=0.03, trail=-0.03,
                    tighten_deg=0.40, tighten_bad=0.20,
                    size_mult_bad=0.0,
                    rebalance_freq="weekly", pb=21,
                ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE B: composite_v2 signal weight mixes (isolate signal effect)
    # Fixed allocator: conc=1.5, vb=0.2, mpp=0.20 (reasonable default)
    # ══════════════════════════════════════════════════════════════════════
    alloc_b = _sw(1.5, 0.2, 0.20)
    for name, weights in [
        ("balanced",  SIG_V2_BALANCED),
        ("mom_heavy", SIG_V2_MOM_HEAVY),
        ("quality",   SIG_V2_QUALITY),
        ("fresh",     SIG_V2_FRESH),
        ("agree",     SIG_V2_AGREE),
        ("min_er",    SIG_V2_MIN_ER),
        ("min_mtf",   SIG_V2_MIN_MTF),
        ("even",      SIG_V2_EVEN),
    ]:
        _add(f"B_{name}", dict(
            mode="composite_v2", sig_weights=weights,
            mom_thr=0.10, abs_pos=True,
            alloc_cfg=alloc_b,
            stop=-0.04, hurdle=0.03, trail=-0.03,
            tighten_deg=0.40, tighten_bad=0.20,
            size_mult_bad=0.0,
            rebalance_freq="weekly", pb=21,
        ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE C: Gate × Regime softness interaction
    # composite_v2 balanced + ScoreWeighted conc=1.5, vb=0.2, mpp=0.20
    # ══════════════════════════════════════════════════════════════════════
    alloc_c = _sw(1.5, 0.2, 0.20)
    for gate in [0.0, 0.05, 0.10, 0.15]:
        for smb in [0.0, 0.25]:
            for abs_pos in [True, False]:
                tag = "abs" if abs_pos else "noabs"
                _add(f"C_g{int(gate*100):02d}_smb{int(smb*100):02d}_{tag}",
                     dict(
                    mode="composite_v2", sig_weights=SIG_V2_BALANCED,
                    mom_thr=gate, abs_pos=abs_pos,
                    alloc_cfg=alloc_c,
                    stop=-0.04, hurdle=0.03, trail=-0.03,
                    tighten_deg=0.40, tighten_bad=0.20,
                    size_mult_bad=smb,
                    rebalance_freq="weekly", pb=21,
                ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE D: RM re-optimisation for new allocator
    # composite_v2 balanced + ScoreWeighted + gate=0.10
    # ══════════════════════════════════════════════════════════════════════
    alloc_d = _sw(1.5, 0.2, 0.20)
    for stop in [-0.03, -0.04, -0.05, -0.06]:
        for trail in [-0.02, -0.03, -0.04]:
            for hurdle in [0.02, 0.03]:
                _add(f"D_s{int(abs(stop)*100):02d}_h{int(hurdle*100):02d}_t{int(abs(trail)*100):02d}",
                     dict(
                    mode="composite_v2", sig_weights=SIG_V2_BALANCED,
                    mom_thr=0.10, abs_pos=True,
                    alloc_cfg=alloc_d,
                    stop=stop, hurdle=hurdle, trail=trail,
                    tighten_deg=0.40, tighten_bad=0.20,
                    size_mult_bad=0.0,
                    rebalance_freq="weekly", pb=21,
                ))

    # ══════════════════════════════════════════════════════════════════════
    # PHASE E: Combined best ideas
    # ══════════════════════════════════════════════════════════════════════
    # E1-E4: High concentration + composite_v2 balanced + low gate
    for conc in [2.0, 2.5]:
        for mpp in [0.20, 0.25]:
            _add(f"E_c{int(conc*10):02d}_mpp{int(mpp*100):02d}_v2bal",
                 dict(
                mode="composite_v2", sig_weights=SIG_V2_BALANCED,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=_sw(conc, 0.2, mpp),
                stop=-0.04, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.0,
                rebalance_freq="weekly", pb=21,
            ))

    # E5-E8: Quality signal + various concentration + regime softness
    for conc in [1.5, 2.0]:
        for smb in [0.0, 0.25]:
            _add(f"E_c{int(conc*10):02d}_qual_smb{int(smb*100):02d}",
                 dict(
                mode="composite_v2", sig_weights=SIG_V2_QUALITY,
                mom_thr=0.05, abs_pos=False,
                alloc_cfg=_sw(conc, 0.15, 0.20),
                stop=-0.05, hurdle=0.03, trail=-0.03,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=smb,
                rebalance_freq="weekly", pb=21,
            ))

    # E9-E12: Wider stops + soft regime + balanced signal
    for stop, trail in [(-0.05, -0.04), (-0.06, -0.04)]:
        for gate in [0.05, 0.10]:
            _add(f"E_s{int(abs(stop)*100):02d}_t{int(abs(trail)*100):02d}_g{int(gate*100):02d}_soft",
                 dict(
                mode="composite_v2", sig_weights=SIG_V2_BALANCED,
                mom_thr=gate, abs_pos=True,
                alloc_cfg=_sw(2.0, 0.2, 0.20),
                stop=stop, hurdle=0.03, trail=trail,
                tighten_deg=0.40, tighten_bad=0.20,
                size_mult_bad=0.25,
                rebalance_freq="weekly", pb=21,
            ))

    return configs


# ── Periods ────────────────────────────────────────────────────────────

PERIODS = [
    ("Full", START, END),
    ("OOS",  OOS_START, END),
]


# ── Engine builder ─────────────────────────────────────────────────────

def make_engine(price_store, indicator_data, universe, cfg):
    sig_eng = MomFilterSignalEngine(
        indicator_data=indicator_data,
        min_mom_threshold=cfg["mom_thr"],
        require_abs_positive=cfg["abs_pos"],
        mode=cfg["mode"],
        momentum_lookback=252, momentum_skip=21,
        ewlsr_col="ewlsr_w10_l01",
        **cfg["sig_weights"],
    )
    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=_make_rm(
            cfg["stop"], cfg["hurdle"], cfg["trail"],
            cfg["tighten_deg"], cfg["tighten_bad"],
            cfg["size_mult_bad"],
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


# ── Main ───────────────────────────────────────────────────────────────

def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    print("=" * 120)
    print("TimonSignalLab — Gen 31: Score-Weighted + Multi-Signal Blend")
    print(f"  Targets: 20%+ Ann (DEALBREAKER) | <15% MDD (soft) | <20% MDD (DEALBREAKER) | ≥10 names")
    print(f"  Configs: {len(configs)}  |  Periods: {len(PERIODS)}  |  Total runs: {total}")
    print("=" * 120)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...", flush=True)
    price_data = load_price_data(all_tickers, start_date=START, end_date=END)
    print(f"Loaded {len(price_data)} tickers", flush=True)

    print("Precomputing indicators (102 tickers, ~3-5 min)...", flush=True)
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    print(f"Precompute done: {time.time()-t0:.1f}s\n", flush=True)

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

                # Churn: trades per year
                n_years = max((pd.Timestamp(end) - pd.Timestamp(start)).days / 365.25, 0.5)
                trades_per_yr = m["n_trades"] / n_years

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
                    "trades_yr": round(trades_per_yr, 1),
                }
                results.append(row)

                # Target flags
                meets_ann = m["ann_return_pct"] >= 20
                meets_mdd_soft = m["mdd_pct"] >= -15
                meets_mdd_hard = m["mdd_pct"] >= -20
                meets_pos = avg_pos >= 9.5  # ~10 names
                tag = ("★" if meets_ann and meets_mdd_soft and meets_pos and period_name == "Full"
                       else "✓" if meets_ann and meets_mdd_hard and meets_pos and period_name == "Full"
                       else "▸" if meets_ann and period_name == "Full"
                       else " ")

                print(f"[{run_idx:3d}/{total}]{tag} {cfg_label:45s} {period_name:5s}  "
                      f"Ann={m['ann_return_pct']:5.1f}% MDD={m['mdd_pct']:6.1f}% "
                      f"Cal={m['calmar']:6.3f} Sh={m['sharpe']:5.3f} "
                      f"WR={m['win_rate_pct']:4.1f}% T={m['n_trades']:4d} "
                      f"Pos={avg_pos:4.1f}/{min_pos} Exp={m['avg_exposure_pct']:4.0f}% "
                      f"Churn={trades_per_yr:4.0f}/yr ({elapsed:.0f}s)")
            except Exception as e:
                import traceback
                print(f"[{run_idx:3d}/{total}]  {cfg_label:45s} {period_name:5s}  ERROR: {e}")
                traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS_DIR / f"gen31_score_weighted_{ts}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved: {csv_path}")

    # ── Summary tables ─────────────────────────────────────────────────
    full = df[df["period"] == "Full"].copy()
    oos  = df[df["period"] == "OOS"].copy()

    # ★ All targets met: Ann≥20%, MDD≥-15%, Pos≥10
    print("\n" + "=" * 120)
    print("★ ALL TARGETS: Full Ann% ≥ 20% AND MDD ≥ -15% AND Avg Pos ≥ 10")
    print("=" * 120)
    hits = full[(full["ann_pct"] >= 20) & (full["mdd_pct"] >= -15) & (full["avg_pos"] >= 9.5)]
    if len(hits) > 0:
        for _, r in hits.sort_values("calmar", ascending=False).iterrows():
            print(f"  ★ {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                  f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  Pos={r['avg_pos']:4.1f}/{r['min_pos']}  "
                  f"WR={r['wr_pct']:4.1f}%  Churn={r['trades_yr']:4.0f}/yr  Hold={r['avg_hold']:.0f}d")
    else:
        print("  No configs hit all targets.")

    # ✓ Dealbreakers pass: Ann≥20%, MDD≥-20%, Pos≥10
    print("\n" + "=" * 120)
    print("✓ DEALBREAKERS PASS: Full Ann% ≥ 20% AND MDD ≥ -20% AND Avg Pos ≥ 10")
    print("=" * 120)
    passing = full[(full["ann_pct"] >= 20) & (full["mdd_pct"] >= -20) & (full["avg_pos"] >= 9.5)]
    if len(passing) > 0:
        for _, r in passing.sort_values("ann_pct", ascending=False).head(25).iterrows():
            tag = "★" if r["mdd_pct"] >= -15 else "✓"
            print(f"  {tag} {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
                  f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  Pos={r['avg_pos']:4.1f}/{r['min_pos']}  "
                  f"Churn={r['trades_yr']:4.0f}/yr  Hold={r['avg_hold']:.0f}d")
    else:
        print("  No configs pass dealbreakers.")

    # Closest to target (weighted gap score)
    print("\n" + "=" * 120)
    print("CLOSEST TO TARGET (gap score — lower = better)")
    print("=" * 120)
    full_scored = full.copy()
    full_scored["gap"] = (
        (20 - full_scored["ann_pct"]).clip(lower=0) * 3.0     # Ann is dealbreaker ×3
        + (-15 - full_scored["mdd_pct"]).clip(lower=0) * 1.0  # MDD soft ×1
        + (9.5 - full_scored["avg_pos"]).clip(lower=0) * 1.0  # Pos target ×1
    )
    for _, r in full_scored.sort_values("gap").head(25).iterrows():
        tag = ("★" if r["ann_pct"] >= 20 and r["mdd_pct"] >= -15 and r["avg_pos"] >= 9.5
               else "✓" if r["ann_pct"] >= 20 and r["mdd_pct"] >= -20
               else " ")
        print(f"  {tag} {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Cal={r['calmar']:6.3f}  "
              f"Churn={r['trades_yr']:4.0f}/yr  gap={r['gap']:.2f}")

    # Phase A breakdown — allocator effect
    print("\n" + "=" * 120)
    print("PHASE A: Allocator effect (ScoreWeighted vs Gen29 VolParity nF)")
    print("=" * 120)
    phase_a = full[full["config"].str.startswith(("A_", "REF_"))].sort_values("ann_pct", ascending=False)
    for _, r in phase_a.iterrows():
        print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Cal={r['calmar']:6.3f}  "
              f"Churn={r['trades_yr']:4.0f}/yr  Exp={r['avg_exp']:4.0f}%")

    # Phase B — signal effect
    print("\n" + "=" * 120)
    print("PHASE B: Signal effect (composite_v2 weight mixes)")
    print("=" * 120)
    phase_b = full[full["config"].str.startswith("B_")].sort_values("ann_pct", ascending=False)
    for _, r in phase_b.iterrows():
        print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Cal={r['calmar']:6.3f}  "
              f"Churn={r['trades_yr']:4.0f}/yr  Exp={r['avg_exp']:4.0f}%")

    # Phase C — gate × regime
    print("\n" + "=" * 120)
    print("PHASE C: Gate × Regime (top 15 by Ann%)")
    print("=" * 120)
    phase_c = full[full["config"].str.startswith("C_")].sort_values("ann_pct", ascending=False)
    for _, r in phase_c.head(15).iterrows():
        print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Cal={r['calmar']:6.3f}  "
              f"Churn={r['trades_yr']:4.0f}/yr")

    # Phase D — RM
    print("\n" + "=" * 120)
    print("PHASE D: RM re-optimisation (top 15 by Calmar)")
    print("=" * 120)
    phase_d = full[full["config"].str.startswith("D_")].sort_values("calmar", ascending=False)
    for _, r in phase_d.head(15).iterrows():
        print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  "
              f"Pos={r['avg_pos']:4.1f}/{r['min_pos']}  Churn={r['trades_yr']:4.0f}/yr")

    # OOS performance
    print("\n" + "=" * 120)
    print("OOS PERFORMANCE — Top 20 by Ann%")
    print("=" * 120)
    for _, r in oos.sort_values("ann_pct", ascending=False).head(20).iterrows():
        print(f"  {r['config']:45s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  "
              f"Cal={r['calmar']:6.3f}  Sh={r['sharpe']:5.3f}  Pos={r['avg_pos']:4.1f}  "
              f"Churn={r['trades_yr']:4.0f}/yr")


if __name__ == "__main__":
    main()
