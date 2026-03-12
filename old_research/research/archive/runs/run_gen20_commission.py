"""
run_gen20_commission.py — Gen 20: Commission Sensitivity (25bps vs 40bps)
=========================================================================
Tests Gen20 blend config (full_blend_g60_w04) and Gen19 baseline at 25bps and 40bps.

Acceptance at 40bps:
  - OOS Calmar >= 1.50
  - Full Ann% >= 7.0% (raised from 6.0% — Gen20 Full Ann=9.6% at 25bps)
  - Full MDD% >= -12%
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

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

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}

PERIODS = [
    ("Full", "2006-01-01", "2024-12-31"),
    ("IS",   "2006-01-01", "2015-12-31"),
    ("OOS",  "2016-01-01", "2024-12-31"),
]

G17_SIG_BASE = dict(
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)

MOM_TIMESCALES    = [(252, 21), (126, 21), (63, 5), (21, 2)]
MOM_BLEND_WEIGHTS = [0.4, 0.3, 0.2, 0.1]

# (name, blend_mode, gate_thr, rank_w, stop, hurdle, trail, comm_bps)
CONFIGS = [
    ("Gen20_s04h02t03_25bps", "full_blend", 0.60, 0.40, -0.04, 0.02, -0.03, 25),
    ("Gen20_s04h02t03_40bps", "full_blend", 0.60, 0.40, -0.04, 0.02, -0.03, 40),
    ("Gen19_mom050_25bps",    "gate_252d",  0.50, 0.60, -0.04, 0.05, -0.03, 25),
    ("Gen19_mom050_40bps",    "gate_252d",  0.50, 0.60, -0.04, 0.05, -0.03, 40),
]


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


def _make_rm(stop=-0.04, hurdle=0.05, trail=-0.03) -> CompositeRM:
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


def make_engine(price_store, indicator_data, universe, blend_mode, gate_thr, rank_w,
                stop, hurdle, trail, comm_bps):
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
        rm_policy=_make_rm(stop, hurdle, trail),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=comm_bps,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


def main():
    total = len(CONFIGS) * len(PERIODS)
    print("=" * 80)
    print("TimonSignalLab — Gen 20: Commission Sensitivity (25bps vs 40bps)")
    print(f"Total runs: {total}")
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
    run_idx = 0
    results = []

    for cfg_name, blend_mode, gate_thr, rank_w, stop, hurdle, trail, comm_bps in CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  blend_mode, gate_thr, rank_w, stop, hurdle, trail, comm_bps)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                if period_name == "Full":
                    print(f"[{run_idx:2d}/{total}] {cfg_name:<28} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"Comm=${m['total_commission']:,.0f} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:2d}/{total}] {cfg_name:<28} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_name
                m["period"] = period_name
                m["blend_mode"] = blend_mode
                m["commission_bps"] = comm_bps
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:2d}/{total}] {cfg_name} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen20_commission_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos  = df[df["period"] == "OOS"].set_index("config")
    full = df[df["period"] == "Full"].set_index("config")

    print("\n" + "=" * 104)
    print("COMMISSION SENSITIVITY SUMMARY")
    print("=" * 104)
    print(f"{'Config':<28} {'bps':>4}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'Sh(OOS)':>8} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}  {'Comm($)':>12}")
    print("-" * 104)
    for cfg_name, blend_mode, gate_thr, rank_w, stop, hurdle, trail, comm_bps in CONFIGS:
        if cfg_name not in full.index or cfg_name not in oos.index:
            continue
        fr = full.loc[cfg_name]
        or_ = oos.loc[cfg_name]
        print(f"{cfg_name:<28} {comm_bps:>4}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
              f"{or_['sharpe']:>8.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}  {fr['total_commission']:>12,.0f}")

    print("\n" + "=" * 70)
    print("COMMISSION DRAG ANALYSIS (40bps vs 25bps)")
    print("=" * 70)
    for lbl in ["Gen20_s04h02t03", "Gen19_mom050"]:
        c25 = f"{lbl}_25bps"
        c40 = f"{lbl}_40bps"
        if c25 not in full.index or c40 not in full.index:
            continue
        ann_drag   = full.loc[c25, "ann_return_pct"] - full.loc[c40, "ann_return_pct"]
        cal_drag   = oos.loc[c25, "calmar"] - oos.loc[c40, "calmar"]
        extra_comm = full.loc[c40, "total_commission"] - full.loc[c25, "total_commission"]
        print(f"  {lbl}:")
        print(f"    Full Ann% drag:   +{ann_drag:.2f}pp  "
              f"({full.loc[c25,'ann_return_pct']:.1f}% → {full.loc[c40,'ann_return_pct']:.1f}%)")
        print(f"    OOS Calmar drag:  +{cal_drag:.3f}  "
              f"({oos.loc[c25,'calmar']:.3f} → {oos.loc[c40,'calmar']:.3f})")
        print(f"    Extra commission: ${extra_comm:,.0f}")

    print("\n" + "=" * 70)
    print("ACCEPTANCE AT 40bps: OOS Cal >= 1.50, Full Ann% >= 7.0%, Full MDD% >= -12%")
    print("=" * 70)
    for cfg_name, blend_mode, gate_thr, rank_w, stop, hurdle, trail, comm_bps in CONFIGS:
        if comm_bps != 40:
            continue
        if cfg_name not in full.index or cfg_name not in oos.index:
            continue
        fr = full.loc[cfg_name]
        or_ = oos.loc[cfg_name]
        cal_ok  = or_["calmar"] >= 1.50
        ann_ok  = fr["ann_return_pct"] >= 7.0
        mdd_ok  = fr["mdd_pct"] >= -12.0
        overall = cal_ok and ann_ok and mdd_ok
        print(f"  {cfg_name}: {'PASS' if overall else 'FAIL'}")
        print(f"    {'✓' if cal_ok else '✗'} OOS Calmar >= 1.50  ({or_['calmar']:.3f})")
        print(f"    {'✓' if ann_ok else '✗'} Full Ann% >= 7.0%   ({fr['ann_return_pct']:.1f}%)")
        print(f"    {'✓' if mdd_ok else '✗'} Full MDD% >= -12%   ({fr['mdd_pct']:.1f}%)")

    print("\n" + "=" * 70)
    print("GEN20 vs GEN19 ADVANTAGE AT 40bps")
    print("=" * 70)
    c20 = "Gen20_s04h02t03_40bps"
    c19 = "Gen19_mom050_40bps"
    if c20 in oos.index and c19 in oos.index:
        delta_cal = oos.loc[c20, "calmar"] - oos.loc[c19, "calmar"]
        delta_ann = full.loc[c20, "ann_return_pct"] - full.loc[c19, "ann_return_pct"]
        delta_mdd = full.loc[c20, "mdd_pct"] - full.loc[c19, "mdd_pct"]
        comm_diff = full.loc[c20, "total_commission"] - full.loc[c19, "total_commission"]
        print(f"  OOS Calmar delta:  {delta_cal:+.3f}  "
              f"({oos.loc[c20,'calmar']:.3f} vs {oos.loc[c19,'calmar']:.3f})")
        print(f"  Full Ann% delta:   {delta_ann:+.1f}pp  "
              f"({full.loc[c20,'ann_return_pct']:.1f}% vs {full.loc[c19,'ann_return_pct']:.1f}%)")
        print(f"  Full MDD% delta:   {delta_mdd:+.1f}pp  "
              f"({full.loc[c20,'mdd_pct']:.1f}% vs {full.loc[c19,'mdd_pct']:.1f}%)")
        print(f"  Extra commission:  ${comm_diff:+,.0f}")


if __name__ == "__main__":
    main()
