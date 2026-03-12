"""
run_gen23_commission.py — Gen 23: Commission Sensitivity (25bps vs 40bps)
=========================================================================
Tests Gen23 champion (mom045 weekly) and Gen19 baseline (mom050 monthly)
at 25bps and 40bps.

Acceptance at 40bps:
  - OOS Calmar >= 1.50
  - Full Ann% >= 6.0%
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
from signals import SignalEngine, load_price_data, precompute_indicators, compute_momentum_signal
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

# (label, mom_threshold, rebalance_freq, stop, hurdle, trail, commission_bps)
CONFIGS = [
    ("Gen23_mom045_weekly_25bps",  0.45, "weekly",  -0.04, 0.05, -0.03, 25),
    ("Gen23_mom045_weekly_40bps",  0.45, "weekly",  -0.04, 0.05, -0.03, 40),
    ("Gen19_mom050_monthly_25bps", 0.50, "monthly", -0.04, 0.05, -0.03, 25),
    ("Gen19_mom050_monthly_40bps", 0.50, "monthly", -0.04, 0.05, -0.03, 40),
]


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


def _make_rm(stop, hurdle, trail) -> CompositeRM:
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


def make_engine(price_store, indicator_data, universe, mom_threshold, rebalance_freq,
                stop, hurdle, trail, commission_bps):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=MomFilterSignalEngine(
            indicator_data=indicator_data, min_mom_threshold=mom_threshold, **G17_SIG,
        ),
        rm_policy=_make_rm(stop, hurdle, trail),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=commission_bps,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=rebalance_freq,
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


def main():
    total = len(CONFIGS) * len(PERIODS)
    print("=" * 90)
    print("TimonSignalLab — Gen 23: Commission Sensitivity (25bps vs 40bps)")
    print(f"Total runs: {total}")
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
    run_idx = 0
    results = []

    for cfg_name, mom_thr, rebal, stop, hurdle, trail, comm_bps in CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  mom_thr, rebal, stop, hurdle, trail, comm_bps)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                if period_name == "Full":
                    print(f"[{run_idx:2d}/{total}] {cfg_name:<35} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"Comm=${m['total_commission']:,.0f} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:2d}/{total}] {cfg_name:<35} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_name
                m["period"] = period_name
                m["mom_threshold"] = mom_thr
                m["rebalance_freq"] = rebal
                m["stop"] = stop
                m["hurdle"] = hurdle
                m["trail"] = trail
                m["commission_bps"] = comm_bps
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:2d}/{total}] {cfg_name} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen23_commission_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos  = df[df["period"] == "OOS"].set_index("config")
    full = df[df["period"] == "Full"].set_index("config")

    print("\n" + "=" * 110)
    print("COMMISSION SENSITIVITY SUMMARY")
    print("=" * 110)
    print(f"{'Config':<35} {'bps':>4}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'Sh(OOS)':>8} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}  {'Comm($)':>12}")
    print("-" * 110)
    for cfg_name, mom_thr, rebal, stop, hurdle, trail, comm_bps in CONFIGS:
        if cfg_name not in full.index or cfg_name not in oos.index:
            continue
        fr = full.loc[cfg_name]
        or_ = oos.loc[cfg_name]
        print(f"{cfg_name:<35} {comm_bps:>4}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
              f"{or_['sharpe']:>8.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}  {fr['total_commission']:>12,.0f}")

    print("\n" + "=" * 80)
    print("COMMISSION DRAG ANALYSIS (40bps vs 25bps)")
    print("=" * 80)
    for label, c25_name, c40_name in [
        ("Gen23 (mom045 weekly)", "Gen23_mom045_weekly_25bps", "Gen23_mom045_weekly_40bps"),
        ("Gen19 (mom050 monthly)", "Gen19_mom050_monthly_25bps", "Gen19_mom050_monthly_40bps"),
    ]:
        if c25_name not in full.index or c40_name not in full.index:
            continue
        ann_drag  = full.loc[c25_name, "ann_return_pct"] - full.loc[c40_name, "ann_return_pct"]
        cal_drag  = oos.loc[c25_name, "calmar"] - oos.loc[c40_name, "calmar"]
        extra_comm = full.loc[c40_name, "total_commission"] - full.loc[c25_name, "total_commission"]
        print(f"  {label}:")
        print(f"    Full Ann% drag:   +{ann_drag:.2f}pp  "
              f"({full.loc[c25_name,'ann_return_pct']:.1f}% → {full.loc[c40_name,'ann_return_pct']:.1f}%)")
        print(f"    OOS Calmar drag:  +{cal_drag:.3f}  "
              f"({oos.loc[c25_name,'calmar']:.3f} → {oos.loc[c40_name,'calmar']:.3f})")
        print(f"    Extra commission: ${extra_comm:,.0f}")

    print("\n" + "=" * 80)
    print("ACCEPTANCE CHECK AT 40bps: OOS Cal >= 1.50, Full Ann% >= 6.0%, Full MDD% >= -12%")
    print("=" * 80)
    for cfg_name, mom_thr, rebal, stop, hurdle, trail, comm_bps in CONFIGS:
        if comm_bps != 40:
            continue
        if cfg_name not in full.index or cfg_name not in oos.index:
            continue
        fr = full.loc[cfg_name]
        or_ = oos.loc[cfg_name]
        cal_ok  = or_["calmar"] >= 1.50
        ann_ok  = fr["ann_return_pct"] >= 6.0
        mdd_ok  = fr["mdd_pct"] >= -12.0
        overall = cal_ok and ann_ok and mdd_ok
        print(f"  {cfg_name}: {'PASS' if overall else 'FAIL'}")
        print(f"    {'✓' if cal_ok else '✗'} OOS Calmar >= 1.50  ({or_['calmar']:.3f})")
        print(f"    {'✓' if ann_ok else '✗'} Full Ann% >= 6.0%   ({fr['ann_return_pct']:.1f}%)")
        print(f"    {'✓' if mdd_ok else '✗'} Full MDD% >= -12%   ({fr['mdd_pct']:.1f}%)")

    print("\n" + "=" * 80)
    print("GEN23 vs GEN19 ADVANTAGE AT 40bps")
    print("=" * 80)
    c23 = "Gen23_mom045_weekly_40bps"
    c19 = "Gen19_mom050_monthly_40bps"
    if c23 in oos.index and c19 in oos.index:
        delta_cal = oos.loc[c23, "calmar"] - oos.loc[c19, "calmar"]
        delta_ann_oos = oos.loc[c23, "ann_return_pct"] - oos.loc[c19, "ann_return_pct"]
        delta_ann_full = full.loc[c23, "ann_return_pct"] - full.loc[c19, "ann_return_pct"]
        delta_mdd = full.loc[c23, "mdd_pct"] - full.loc[c19, "mdd_pct"]
        print(f"  OOS Calmar delta:  {delta_cal:+.3f}  "
              f"({oos.loc[c23,'calmar']:.3f} vs {oos.loc[c19,'calmar']:.3f})")
        print(f"  OOS Ann% delta:    {delta_ann_oos:+.1f}pp  "
              f"({oos.loc[c23,'ann_return_pct']:.1f}% vs {oos.loc[c19,'ann_return_pct']:.1f}%)")
        print(f"  Full Ann% delta:   {delta_ann_full:+.1f}pp  "
              f"({full.loc[c23,'ann_return_pct']:.1f}% vs {full.loc[c19,'ann_return_pct']:.1f}%)")
        print(f"  Full MDD% delta:   {delta_mdd:+.1f}pp  "
              f"({full.loc[c23,'mdd_pct']:.1f}% vs {full.loc[c19,'mdd_pct']:.1f}%)")


if __name__ == "__main__":
    main()
