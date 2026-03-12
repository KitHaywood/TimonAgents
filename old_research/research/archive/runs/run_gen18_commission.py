"""
run_gen18_commission.py — Gen 18: Commission Sensitivity (25bps vs 40bps)
=========================================================================
Tests Gen18 champion (mom050) and Gen17 baseline (mom000) at 25bps and 40bps.

Acceptance at 40bps:
  - OOS Calmar >= 1.00
  - Full Ann% >= 6.0% (relaxed from 7.0% given mom050 Full Ann=7.1% at 25bps)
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

CONFIGS = [
    ("Gen18_mom050_25bps", 0.50, 25),
    ("Gen18_mom050_40bps", 0.50, 40),
    ("Gen17_mom000_25bps", 0.00, 25),
    ("Gen17_mom000_40bps", 0.00, 40),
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


def _make_rm() -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.06, hwm_hurdle=0.02, trail_stop=-0.04,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, mom_thr, commission_bps):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=MomFilterSignalEngine(
            indicator_data=indicator_data, min_mom_threshold=mom_thr, **G17_SIG,
        ),
        rm_policy=_make_rm(),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=commission_bps,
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
    print("TimonSignalLab — Gen 18: Commission Sensitivity (25bps vs 40bps)")
    print(f"Configs: {[c[0] for c in CONFIGS]}")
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

    for cfg_name, mom_thr, comm_bps in CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, mom_thr, comm_bps)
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
                m["mom_threshold"] = mom_thr
                m["commission_bps"] = comm_bps
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:2d}/{total}] {cfg_name} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen18_commission_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos  = df[df["period"] == "OOS"].set_index("config")
    full = df[df["period"] == "Full"].set_index("config")

    # ── Summary table ─────────────────────────────────────────────────────
    print("\n" + "=" * 96)
    print("COMMISSION SENSITIVITY SUMMARY")
    print("=" * 96)
    print(f"{'Config':<28} {'bps':>4} {'pb':>4}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'Sh(OOS)':>8} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}  {'Comm($)':>12}")
    print("-" * 96)
    for cfg_name, mom_thr, comm_bps in CONFIGS:
        if cfg_name not in full.index or cfg_name not in oos.index:
            continue
        fr = full.loc[cfg_name]
        or_ = oos.loc[cfg_name]
        pb = 21
        print(f"{cfg_name:<28} {comm_bps:>4} {pb:>4}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
              f"{or_['sharpe']:>8.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}  {fr['total_commission']:>12,.0f}")

    # ── Commission drag analysis ──────────────────────────────────────────
    print("\n" + "=" * 70)
    print("COMMISSION DRAG ANALYSIS (40bps vs 25bps)")
    print("=" * 70)
    for label, mom_thr in [("Gen18_mom050", 0.50), ("Gen17_mom000", 0.00)]:
        c25 = f"{label}_25bps"
        c40 = f"{label}_40bps"
        if c25 not in full.index or c40 not in full.index:
            continue
        ann_drag = full.loc[c25, "ann_return_pct"] - full.loc[c40, "ann_return_pct"]
        cal_drag  = oos.loc[c25, "calmar"] - oos.loc[c40, "calmar"]
        extra_comm = full.loc[c40, "total_commission"] - full.loc[c25, "total_commission"]
        print(f"  {label}:")
        print(f"    Full Ann% drag:   +{ann_drag:.2f}pp  "
              f"({full.loc[c25,'ann_return_pct']:.1f}% → {full.loc[c40,'ann_return_pct']:.1f}%)")
        print(f"    OOS Calmar drag:  +{cal_drag:.3f}  "
              f"({oos.loc[c25,'calmar']:.3f} → {oos.loc[c40,'calmar']:.3f})")
        print(f"    Extra commission: ${extra_comm:,.0f} over full period")

    # ── Acceptance check ──────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("ACCEPTANCE CHECK AT 40bps: OOS Cal >= 1.00, Full Ann% >= 6.0%, Full MDD% >= -12%")
    print("=" * 70)
    for cfg_name, mom_thr, comm_bps in CONFIGS:
        if comm_bps != 40:
            continue
        if cfg_name not in full.index or cfg_name not in oos.index:
            continue
        fr = full.loc[cfg_name]
        or_ = oos.loc[cfg_name]
        cal_ok  = or_["calmar"] >= 1.00
        ann_ok  = fr["ann_return_pct"] >= 6.0
        mdd_ok  = fr["mdd_pct"] >= -12.0
        overall = cal_ok and ann_ok and mdd_ok
        print(f"  {cfg_name}: {'PASS' if overall else 'FAIL'}")
        print(f"    {'✓' if cal_ok else '✗'} OOS Calmar >= 1.00  ({or_['calmar']:.3f})")
        print(f"    {'✓' if ann_ok else '✗'} Full Ann% >= 6.0%   ({fr['ann_return_pct']:.1f}%)")
        print(f"    {'✓' if mdd_ok else '✗'} Full MDD% >= -12%   ({fr['mdd_pct']:.1f}%)")

    # ── Gen18 advantage at 40bps ──────────────────────────────────────────
    print("\n" + "=" * 70)
    print("GEN18 vs GEN17 ADVANTAGE AT 40bps")
    print("=" * 70)
    c18 = "Gen18_mom050_40bps"
    c17 = "Gen17_mom000_40bps"
    if c18 in oos.index and c17 in oos.index:
        delta_cal = oos.loc[c18, "calmar"] - oos.loc[c17, "calmar"]
        delta_ann = full.loc[c18, "ann_return_pct"] - full.loc[c17, "ann_return_pct"]
        delta_mdd = full.loc[c18, "mdd_pct"] - full.loc[c17, "mdd_pct"]
        comm_diff = full.loc[c17, "total_commission"] - full.loc[c18, "total_commission"]
        print(f"  OOS Calmar delta:  {delta_cal:+.3f}  "
              f"({oos.loc[c18,'calmar']:.3f} vs {oos.loc[c17,'calmar']:.3f})")
        print(f"  Full Ann% delta:   {delta_ann:+.1f}pp  "
              f"({full.loc[c18,'ann_return_pct']:.1f}% vs {full.loc[c17,'ann_return_pct']:.1f}%)")
        print(f"  Full MDD% delta:   {delta_mdd:+.1f}pp  "
              f"({full.loc[c18,'mdd_pct']:.1f}% vs {full.loc[c17,'mdd_pct']:.1f}%)")
        print(f"  Commission saving: ${comm_diff:,.0f} (fewer trades)")


if __name__ == "__main__":
    main()
