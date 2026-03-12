"""
run_gen16_commission.py — Gen 16: Commission Sensitivity
=========================================================
Tests Gen16 (pb21_flat) and Gen15_A (pb=0) at 25bps and 40bps commission
to validate robustness at higher transaction costs.

40bps represents a more conservative assumption for:
  - Larger position sizes (market impact)
  - Less liquid names in the universe
  - Wider bid-ask spreads in stressed markets

Acceptance at 40bps:
  - OOS Calmar >= 1.00 (Gen16 pb21_flat)
  - Full Ann% >= 7.0%
  - Full MDD% <= -12%
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM
from signals import SignalEngine, load_price_data, precompute_indicators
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

G15A_SIG = dict(
    mode="composite_ewlsr",
    momentum_lookback=252,
    momentum_skip=21,
    momentum_weight=0.6,
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)

CONFIGS = {
    "Gen16_pb21_25bps": (21, 25),
    "Gen16_pb21_40bps": (21, 40),
    "Gen15A_pb00_25bps": (0,  25),
    "Gen15A_pb00_40bps": (0,  40),
}


def _make_rm() -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.06, hwm_hurdle=0.03, trail_stop=-0.04,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, penalty_box_days, commission_bps):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(indicator_data=indicator_data, **G15A_SIG),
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
        penalty_box_days=penalty_box_days,
    )


def main():
    total = len(CONFIGS) * len(PERIODS)
    print("=" * 80)
    print("TimonSignalLab — Gen 16: Commission Sensitivity (25bps vs 40bps)")
    print(f"Configs: {list(CONFIGS.keys())}")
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

    for cfg_name, (pb_days, comm_bps) in CONFIGS.items():
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, pb_days, comm_bps)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                if period_name == "Full":
                    print(f"[{run_idx:2d}/{total}] {cfg_name:<26} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"Comm=${m['total_commission']:,.0f} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:2d}/{total}] {cfg_name:<26} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_name
                m["period"] = period_name
                m["penalty_box_days"] = pb_days
                m["commission_bps"] = comm_bps
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:2d}/{total}] {cfg_name}  {period_name}  ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen16_commission_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # ── Summary table ─────────────────────────────────────────────────────
    oos = df[df["period"] == "OOS"].set_index("config")
    full = df[df["period"] == "Full"].set_index("config")
    is_ = df[df["period"] == "IS"].set_index("config")

    print("\n" + "=" * 100)
    print("COMMISSION SENSITIVITY SUMMARY")
    print("=" * 100)
    print(f"{'Config':<28} {'bps':>4} {'pb':>4}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'Sh(IS)':>7} {'Cal(IS)':>8}  "
          f"{'Sh(OOS)':>8} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}  "
          f"{'Comm($)':>10}")
    print("-" * 100)

    for cfg in CONFIGS:
        if cfg not in full.index:
            continue
        fr = full.loc[cfg]
        ir = is_.loc[cfg] if cfg in is_.index else {}
        or_ = oos.loc[cfg] if cfg in oos.index else {}
        comm = fr.get("total_commission", 0)
        print(f"{cfg:<28} {fr['commission_bps']:>4.0f} {fr['penalty_box_days']:>4.0f}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
              f"{ir.get('sharpe', 0):>7.3f} {ir.get('calmar', 0):>8.3f}  "
              f"{or_.get('sharpe', 0):>8.3f} {or_.get('ann_return_pct', 0):>10.1f} "
              f"{or_.get('calmar', 0):>9.3f}  "
              f"{comm:>10,.0f}")

    # ── Commission drag analysis ──────────────────────────────────────────
    print("\n" + "=" * 80)
    print("COMMISSION DRAG ANALYSIS (40bps vs 25bps)")
    print("=" * 80)
    pairs = [
        ("Gen16_pb21",  "Gen16_pb21_25bps",  "Gen16_pb21_40bps"),
        ("Gen15A_pb00", "Gen15A_pb00_25bps", "Gen15A_pb00_40bps"),
    ]
    for label, cfg25, cfg40 in pairs:
        if cfg25 not in full.index or cfg40 not in full.index:
            continue
        f25 = full.loc[cfg25]
        f40 = full.loc[cfg40]
        o25 = oos.loc[cfg25] if cfg25 in oos.index else {}
        o40 = oos.loc[cfg40] if cfg40 in oos.index else {}
        comm_drag_ann = f25["ann_return_pct"] - f40["ann_return_pct"]
        oos_cal_drag  = o25.get("calmar", 0) - o40.get("calmar", 0)
        extra_comm    = f40.get("total_commission", 0) - f25.get("total_commission", 0)
        print(f"  {label}:")
        print(f"    Full Ann% drag:   {comm_drag_ann:+.2f}pp  ({f25['ann_return_pct']:.1f}% → {f40['ann_return_pct']:.1f}%)")
        print(f"    OOS Calmar drag:  {oos_cal_drag:+.3f}  ({o25.get('calmar',0):.3f} → {o40.get('calmar',0):.3f})")
        print(f"    Extra commission: ${extra_comm:,.0f} over full period")

    # ── Acceptance check at 40bps ─────────────────────────────────────────
    print("\n" + "=" * 80)
    print("ACCEPTANCE CHECK AT 40bps: OOS Cal >= 1.00, Full Ann% >= 7.0%, Full MDD% >= -12%")
    print("=" * 80)
    for cfg in ["Gen16_pb21_40bps", "Gen15A_pb00_40bps"]:
        if cfg not in full.index or cfg not in oos.index:
            continue
        fr = full.loc[cfg]
        or_ = oos.loc[cfg]
        checks = [
            ("OOS Calmar >= 1.00",    or_["calmar"] >= 1.00),
            ("Full Ann% >= 7.0%",     fr["ann_return_pct"] >= 7.0),
            ("Full MDD% >= -12%",     fr["mdd_pct"] >= -12.0),
        ]
        all_pass = all(p for _, p in checks)
        print(f"  {cfg}: {'PASS' if all_pass else 'FAIL'}")
        for desc, passed in checks:
            icon = "✓" if passed else "✗"
            print(f"    {icon} {desc}")


if __name__ == "__main__":
    main()
