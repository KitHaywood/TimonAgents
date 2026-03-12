"""
run_gen27.py — Gen 27: Regime Sweep + Dual Momentum + Trim Trail + Dip Entry
=============================================================================
Target: 22% CAGR full period (from first signal ~2007), MDD ≤ -14%.

Experiments:
  A) Regime tightening sweep (16 combos on Gen23 normalise=True)
  B) Dual momentum absolute filter (require abs 252d return > 0)
     - Tested at multiple gate thresholds (0.0, 0.10, 0.20, 0.30, 0.45)
  C) Partial trail exit (trim 50% on first trail, full exit on second)
  D) Dip entry filter (only enter when close < 5d high)
  E) Best combos on normalise=False (where MDD budget allows higher returns)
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

ALLOC_NT = {"type": "vol_parity", "max_positions": 20,
            "target_vol_pct": 0.005, "normalise": True}

G17_BASE = dict(pacman_weight=0.2, mario_weight=0.1,
                ewlsr_weight=0.1, ewlsr_col="ewlsr_w10_l01")

MOM_TS = [(252, 21), (126, 21), (63, 5), (21, 2)]
MOM_W  = [0.4, 0.3, 0.2, 0.1]


# ── Signal engines ────────────────────────────────────────────────────────

class MomFilterSignalEngine(SignalEngine):
    """Momentum-gated composite signal with optional absolute return filter and dip entry."""
    def __init__(self, *args, min_mom_threshold=0.0,
                 require_abs_positive=False, dip_entry_days=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold
        self.require_abs_positive = require_abs_positive
        self.dip_entry_days = dip_entry_days

    def get_signals(self, dt, eligible_tickers, top_n=20):
        # Absolute momentum filter: require 252d return > 0
        if self.require_abs_positive:
            abs_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=252, skip_days=0,
            )
            eligible_tickers = [t for t in eligible_tickers
                                if abs_mom.get(t, -999) > 0.0]

        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))

        # Cross-sectional momentum gate
        if self.min_mom_threshold > 0.0:
            raw_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
            )
            signals = [s for s in signals
                       if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]

        # Dip entry filter: only enter if close < N-day high
        if self.dip_entry_days > 0:
            filtered = []
            for s in signals:
                df = self.indicator_data.get(s["ticker"])
                if df is None:
                    continue
                idx = df.index[df["date"] <= dt]
                if len(idx) < self.dip_entry_days + 1:
                    filtered.append(s)  # not enough data, allow entry
                    continue
                recent_highs = df.loc[idx[-self.dip_entry_days:], "high"].values
                cur_close = df.loc[idx[-1], "close"]
                if cur_close < np.max(recent_highs):
                    filtered.append(s)  # stock has dipped from recent high
            signals = filtered

        return signals[:top_n]


class BlendMomSignalEngine(SignalEngine):
    """Multi-timescale blend with optional absolute filter and dip entry."""
    def __init__(self, *args, blend_gate_threshold=0.60, blend_rank_weight=0.40,
                 require_abs_positive=False, dip_entry_days=0, **kwargs):
        super().__init__(*args, **kwargs)
        self.blend_gate_threshold = blend_gate_threshold
        self.blend_rank_weight = blend_rank_weight
        self.require_abs_positive = require_abs_positive
        self.dip_entry_days = dip_entry_days

    def get_signals(self, dt, eligible_tickers, top_n=20):
        if self.require_abs_positive:
            abs_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=252, skip_days=0,
            )
            eligible_tickers = [t for t in eligible_tickers
                                if abs_mom.get(t, -999) > 0.0]

        blend = _blend_mom(self.indicator_data, dt, eligible_tickers)
        if not blend:
            return []
        gated = [t for t in blend if blend[t] >= self.blend_gate_threshold]
        if not gated:
            return []

        pac = compute_pacman_signal(self.indicator_data, dt, gated)
        mar = compute_mario_signal(self.indicator_data, dt, gated)
        ewl = compute_ewlsr_signal(self.indicator_data, dt, gated, self.ewlsr_col)
        bg = {t: blend[t] for t in gated}
        pr = _cross_sectional_rank(pac)
        mr = _cross_sectional_rank(mar)
        er = _cross_sectional_rank(ewl)
        common = set(bg) & set(pr) & set(mr) & set(er)
        wb = self.blend_rank_weight
        wp, wm, we = self.pacman_weight, self.mario_weight, self.ewlsr_weight
        tot = wb + wp + wm + we
        ranked = {t: (wb*bg[t] + wp*pr[t] + wm*mr[t] + we*er[t]) / tot for t in common}
        st = sorted(ranked, key=ranked.get, reverse=True)

        signals = []
        for t in st[:top_n * 2]:  # over-fetch for dip filter
            df = self.indicator_data.get(t)
            indicators = self._get_latest_indicators(df, dt)
            conviction = self._compute_conviction(indicators, ranked[t])
            signals.append({"ticker": t, "score": ranked[t], "direction": "long",
                            "conviction": conviction, "indicators": indicators})

        # Dip entry filter
        if self.dip_entry_days > 0:
            filtered = []
            for s in signals:
                df = self.indicator_data.get(s["ticker"])
                if df is None:
                    continue
                idx = df.index[df["date"] <= dt]
                if len(idx) < self.dip_entry_days + 1:
                    filtered.append(s)
                    continue
                recent_highs = df.loc[idx[-self.dip_entry_days:], "high"].values
                cur_close = df.loc[idx[-1], "close"]
                if cur_close < np.max(recent_highs):
                    filtered.append(s)
            signals = filtered

        return signals[:top_n]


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
    blend = {}
    for raw, w in all_raw:
        ranked = _cross_sectional_rank({t: raw[t] for t in ec})
        for t, r in ranked.items():
            blend[t] = blend.get(t, 0.0) + w * r
    mn, mx = min(blend.values()), max(blend.values())
    rng = mx - mn
    if rng > 1e-10:
        blend = {t: (v - mn) / rng for t, v in blend.items()}
    return blend


# ── RM builder ────────────────────────────────────────────────────────────

def _make_rm(stop, hurdle, trail, tighten_deg=0.15, tighten_bad=0.25, trail_trim=1.0):
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=stop, hwm_hurdle=hurdle, trail_stop=trail,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=tighten_deg, regime_tighten_bad=tighten_bad,
        trail_trim_pct=trail_trim,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


# ── Config definitions ────────────────────────────────────────────────────

def build_configs():
    """Build all experiment configs. Returns list of (label, kwargs_dict)."""
    configs = []

    # ── Phase A: Regime tightening sweep on Gen23 (normalise=True) ──────
    for td, tb in product([0.0, 0.10, 0.20, 0.30], [0.0, 0.15, 0.35, 0.50]):
        label = f"A_regime_td{td:.2f}_tb{tb:.2f}"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=0.45, alloc_cfg=ALLOC_NT,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
            tighten_deg=td, tighten_bad=tb, trail_trim=1.0,
            abs_positive=False, dip_days=0,
        )))

    # ── Phase B: Dual momentum (abs filter) at varied gates ─────────────
    for gate in [0.0, 0.10, 0.20, 0.30, 0.45]:
        label = f"B_dual_mom_gate{gate:.2f}"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=gate, alloc_cfg=ALLOC_NT,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=1.0,
            abs_positive=True, dip_days=0,
        )))

    # ── Phase C: Trim trail (50% trim) on Gen23 ────────────────────────
    for trim in [0.50, 0.33]:
        label = f"C_trim{int(trim*100)}_gen23"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=0.45, alloc_cfg=ALLOC_NT,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=trim,
            abs_positive=False, dip_days=0,
        )))

    # ── Phase D: Dip entry (5d) on Gen23 ───────────────────────────────
    label = "D_dip5_gen23"
    configs.append((label, dict(
        sig_type="mom_gate", mom_thr=0.45, alloc_cfg=ALLOC_NT,
        rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
        tighten_deg=0.15, tighten_bad=0.25, trail_trim=1.0,
        abs_positive=False, dip_days=5,
    )))

    # ── Phase E: Best combos on normalise=False (targeting 22% CAGR) ───
    for tv in [0.005, 0.007, 0.010]:
        alloc_nf = {"type": "vol_parity", "max_positions": 20,
                    "target_vol_pct": tv, "normalise": False,
                    "max_position_pct": 0.15, "min_position_pct": 0.01}

        # E1: nF + dual momentum (abs filter) at gate 0.20
        label = f"E1_nF_tv{tv:.3f}_dual020"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=0.20, alloc_cfg=alloc_nf,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=1.0,
            abs_positive=True, dip_days=0,
        )))

        # E2: nF + dual momentum + trim trail 50%
        label = f"E2_nF_tv{tv:.3f}_dual020_trim50"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=0.20, alloc_cfg=alloc_nf,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=0.50,
            abs_positive=True, dip_days=0,
        )))

        # E3: nF + dual momentum + trim trail + dip entry
        label = f"E3_nF_tv{tv:.3f}_dual020_trim50_dip5"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=0.20, alloc_cfg=alloc_nf,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=0.50,
            abs_positive=True, dip_days=5,
        )))

        # E4: nF + dual momentum at gate 0.45 (original Gen23 gate)
        label = f"E4_nF_tv{tv:.3f}_dual045"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=0.45, alloc_cfg=alloc_nf,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=-0.03,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=1.0,
            abs_positive=True, dip_days=0,
        )))

    # E5: Gen20w blend + nF + dual momentum + trim
    for tv in [0.005, 0.007, 0.010]:
        alloc_nf = {"type": "vol_parity", "max_positions": 20,
                    "target_vol_pct": tv, "normalise": False,
                    "max_position_pct": 0.15, "min_position_pct": 0.01}
        label = f"E5_blend_nF_tv{tv:.3f}_dual_trim50"
        configs.append((label, dict(
            sig_type="blend", mom_thr=None, alloc_cfg=alloc_nf,
            rebal="weekly", stop=-0.04, hurdle=0.02, trail=-0.03,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=0.50,
            abs_positive=True, dip_days=0,
        )))

    # ── Phase F: Wider trail + trim on nF (give positions more room) ───
    for trail_val in [-0.04, -0.05, -0.06]:
        alloc_nf = {"type": "vol_parity", "max_positions": 20,
                    "target_vol_pct": 0.007, "normalise": False,
                    "max_position_pct": 0.15, "min_position_pct": 0.01}
        label = f"F_nF_tv007_dual020_trail{abs(trail_val)*100:.0f}_trim50"
        configs.append((label, dict(
            sig_type="mom_gate", mom_thr=0.20, alloc_cfg=alloc_nf,
            rebal="weekly", stop=-0.04, hurdle=0.05, trail=trail_val,
            tighten_deg=0.15, tighten_bad=0.25, trail_trim=0.50,
            abs_positive=True, dip_days=0,
        )))

    return configs


PERIODS = [
    ("Full", START, END),
    ("OOS",  "2016-01-01", END),
]


def make_engine(price_store, indicator_data, universe, cfg):
    if cfg["sig_type"] == "mom_gate":
        sig_eng = MomFilterSignalEngine(
            indicator_data=indicator_data, min_mom_threshold=cfg["mom_thr"],
            require_abs_positive=cfg["abs_positive"],
            dip_entry_days=cfg["dip_days"],
            mode="composite_ewlsr", momentum_lookback=252, momentum_skip=21,
            momentum_weight=0.6, **G17_BASE,
        )
    elif cfg["sig_type"] == "blend":
        sig_eng = BlendMomSignalEngine(
            indicator_data=indicator_data,
            require_abs_positive=cfg["abs_positive"],
            dip_entry_days=cfg["dip_days"],
            mode="composite_ewlsr", momentum_lookback=252, momentum_skip=21,
            momentum_weight=0.6, blend_gate_threshold=0.60, blend_rank_weight=0.40,
            **G17_BASE,
        )
    else:
        raise ValueError(f"Unknown sig_type: {cfg['sig_type']}")

    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=_make_rm(
            cfg["stop"], cfg["hurdle"], cfg["trail"],
            cfg["tighten_deg"], cfg["tighten_bad"], cfg["trail_trim"],
        ),
        allocator=build_allocator(cfg["alloc_cfg"]),
        universe=universe,
        initial_nav=INITIAL_NAV,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=cfg["rebal"],
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    print("=" * 95)
    print("TimonSignalLab — Gen 27: Regime Sweep + Dual Mom + Trim Trail + Dip Entry")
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
                print(f"[{run_idx:3d}/{total}]{tag} {cfg_label:42s} {period_name:5s}  "
                      f"Ann={m['ann_return_pct']:5.1f}% MDD={m['mdd_pct']:6.1f}% "
                      f"Cal={m['calmar']:6.3f} Sh={m['sharpe']:5.3f} "
                      f"WR={m['win_rate_pct']:4.1f}% T={m['n_trades']:4d} "
                      f"Exp={m['avg_exposure_pct']:4.0f}% ({elapsed:.0f}s)")
            except Exception as e:
                print(f"[{run_idx:3d}/{total}]  {cfg_label:42s} {period_name:5s}  ERROR: {e}")

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS_DIR / f"gen27_mega_{ts}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved: {csv_path}")

    # ── Summary tables ────────────────────────────────────────────────────
    print("\n" + "=" * 95)
    print("PHASE A: REGIME TIGHTENING SWEEP (Full period, sorted by Calmar)")
    print("=" * 95)
    phase_a = df[(df["config"].str.startswith("A_")) & (df["period"] == "Full")].sort_values("calmar", ascending=False)
    for _, r in phase_a.head(10).iterrows():
        print(f"  {r['config']:42s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}")

    print("\n" + "=" * 95)
    print("PHASE B: DUAL MOMENTUM SWEEP (Full & OOS)")
    print("=" * 95)
    phase_b = df[df["config"].str.startswith("B_")]
    for _, r in phase_b.iterrows():
        print(f"  {r['config']:42s} {r['period']:5s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}")

    print("\n" + "=" * 95)
    print("PHASE C-D: TRIM TRAIL + DIP ENTRY (Full & OOS)")
    print("=" * 95)
    phase_cd = df[df["config"].str.startswith(("C_", "D_"))]
    for _, r in phase_cd.iterrows():
        print(f"  {r['config']:42s} {r['period']:5s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}")

    print("\n" + "=" * 95)
    print("PHASE E-F: normalise=False COMBOS (Full period, sorted by Ann%)")
    print("=" * 95)
    phase_ef_full = df[(df["config"].str.startswith(("E", "F"))) & (df["period"] == "Full")].sort_values("ann_pct", ascending=False)
    for _, r in phase_ef_full.head(20).iterrows():
        flag = "✓" if r["ann_pct"] >= 18 and r["mdd_pct"] >= -14 else " "
        print(f"  {flag} {r['config']:42s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}  Exp={r['avg_exp']:4.0f}%")

    print("\n" + "=" * 95)
    print("TARGET HITS: Full Ann% ≥ 18% AND Full MDD ≥ -14%")
    print("=" * 95)
    hits = df[(df["period"] == "Full") & (df["ann_pct"] >= 18) & (df["mdd_pct"] >= -14)]
    if len(hits) > 0:
        for _, r in hits.sort_values("ann_pct", ascending=False).iterrows():
            print(f"  ★ {r['config']:42s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}")
    else:
        print("  No configs hit the target. Closest:")
        close = df[(df["period"] == "Full") & (df["mdd_pct"] >= -14)].sort_values("ann_pct", ascending=False)
        for _, r in close.head(5).iterrows():
            print(f"    {r['config']:42s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}")
        close2 = df[(df["period"] == "Full") & (df["ann_pct"] >= 18)].sort_values("mdd_pct", ascending=False)
        if len(close2) > 0:
            print("  Configs with Ann% ≥ 18% (MDD exceeded):")
            for _, r in close2.head(5).iterrows():
                print(f"    {r['config']:42s}  Ann={r['ann_pct']:5.1f}%  MDD={r['mdd_pct']:6.1f}%  Cal={r['calmar']:6.3f}")


if __name__ == "__main__":
    main()
