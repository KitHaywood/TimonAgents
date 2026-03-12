"""
run_gen14.py — Gen 14: Conviction-Weighted Sizing + Reduced Positions
======================================================================
Hypothesis:
    VolParity with 20 positions dilutes alpha — all positions get equal
    risk weight regardless of signal quality. ConvictionWeight tiers
    (strong/standard/weak) concentrate capital in the highest-conviction
    entries. Reducing max_positions from 20 to 10-15 further concentrates.

    Target: Ann return > EW B&H (14.2%) while keeping MDD manageable.

Sweep design:
    Signal: composite_ewlsr (Gen12_B champion: mom=0.6, sg=0.2, mar=0.1, ewl=0.1)
    RM:     AP_E (unchanged — AdaptivePositionRM + D2Rev + RegimeFilter)
    Allocators tested:
        Baseline_VP20   — VolParity(n=20)  [Gen12_B baseline]
        VP_n15          — VolParity(n=15)
        VP_n12          — VolParity(n=12)
        VP_n10          — VolParity(n=10)
        CW_n20_*        — ConvictionWeight(n=20, various tier pcts)
        CW_n15_*        — ConvictionWeight(n=15, various tier pcts)
        CW_n12_*        — ConvictionWeight(n=12, various tier pcts)
        CW_n10_*        — ConvictionWeight(n=10, various tier pcts)

    Tier pct combos (strong/standard/weak):
        tight:  8% / 5% / 3%
        medium: 10% / 7% / 4%
        wide:   12% / 8% / 5%

Acceptance criterion: Ann return > 10% AND OOS Calmar >= Gen12_B (1.002)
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

PERIODS = [
    ("Full", "2006-01-01", "2024-12-31"),
    ("IS",   "2006-01-01", "2015-12-31"),
    ("OOS",  "2016-01-01", "2024-12-31"),
]

# Gen12_B signal config — fixed for all runs
G12B_SIG = dict(
    mode="composite_ewlsr",
    momentum_lookback=252,
    momentum_skip=21,
    momentum_weight=0.6,
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)


def _make_ap_e_rm():
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.08, hwm_hurdle=0.03, trail_stop=-0.06,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, alloc_cfg, comm_bps, start, end):
    rm = _make_ap_e_rm()
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(indicator_data=indicator_data, **G12B_SIG),
        rm_policy=rm,
        allocator=build_allocator(alloc_cfg),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=comm_bps,
        min_hold_days=3,
        top_n_signals=alloc_cfg.get("max_positions", 20),
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
    )


def build_configs():
    """Returns dict of {name: (alloc_cfg, label)}."""
    c = {}

    # VolParity baselines at various position counts
    for n in [20, 15, 12, 10]:
        tag = f"VP_n{n}" if n != 20 else "Baseline_VP20"
        c[tag] = (
            {"type": "vol_parity", "max_positions": n,
             "target_vol_pct": 0.005, "normalise": True},
            f"VolParity n={n}",
        )

    # ConvictionWeight: n x tier combos
    tiers = {
        "tight":  (0.08, 0.05, 0.03),
        "medium": (0.10, 0.07, 0.04),
        "wide":   (0.12, 0.08, 0.05),
    }
    for n in [20, 15, 12, 10]:
        for tier_name, (strong, std, weak) in tiers.items():
            tag = f"CW_n{n}_{tier_name}"
            c[tag] = (
                {"type": "conviction_weight", "max_positions": n,
                 "strong_pct": strong, "standard_pct": std, "weak_pct": weak,
                 "max_position_pct": 0.20},
                f"ConvictionWeight n={n} {tier_name} ({strong:.0%}/{std:.0%}/{weak:.0%})",
            )

    return c


def main():
    print("=" * 72)
    print("TimonSignalLab — Gen 14: Conviction Weighting + Reduced Positions")
    print("Signal: Gen12_B (composite_ewlsr, mom=0.6/sg=0.2/mar=0.1/ewl=0.1)")
    print("Target: Ann > 10%, OOS Calmar >= 1.002")
    print("=" * 72)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print(f"Loaded {len(price_data)} tickers")
    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    print(f"Precompute done: {time.time()-t0:.1f}s")

    price_store = PriceStore(price_data)
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    i = 0
    results = []

    print(f"\nRunning {len(configs)} allocator configs x {len(PERIODS)} periods = {total} runs")
    print("=" * 72)

    for cfg_name, (alloc_cfg, label) in configs.items():
        for period_name, start, end in PERIODS:
            i += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, alloc_cfg, 25, start, end)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                daily = res["daily"]
                avg_pos = pd.to_numeric(daily["n_positions"]).mean()
                elapsed = time.time() - t0
                if period_name == "Full":
                    print(f"[{i:3d}/{total}] {cfg_name:<22} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"AvgPos={avg_pos:.1f} ({elapsed:.0f}s)")
                else:
                    print(f"[{i:3d}/{total}] {cfg_name:<22} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")
                m["config"] = cfg_name
                m["label"] = label
                m["period"] = period_name
                m["commission_bps"] = 25
                m["avg_positions"] = round(avg_pos, 1)
                m["alloc_type"] = alloc_cfg["type"]
                m["max_positions"] = alloc_cfg.get("max_positions", 20)
                results.append(m)
            except Exception as e:
                print(f"[{i:3d}/{total}] {cfg_name:<22} {period_name:<5} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen14_conviction_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # ── Full period table ─────────────────────────────────────────────────
    print("\n" + "=" * 88)
    print("FULL PERIOD — TOP 20 BY ANN RETURN (25bps, 2006-2024)")
    print("=" * 88)
    full_df = df[df["period"] == "Full"].sort_values("ann_return_pct", ascending=False).head(20)
    print(f"{'Config':<24} {'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} "
          f"{'WR%':>6} {'Trades':>7} {'AvgPos':>7}")
    print("-" * 78)
    for _, r in full_df.iterrows():
        print(f"{r['config']:<24} {r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
              f"{r.get('win_rate_pct',0):>6.1f} {r['n_trades']:>7.0f} "
              f"{r['avg_positions']:>7.1f}")

    # ── OOS table ─────────────────────────────────────────────────────────
    print("\n" + "=" * 88)
    print("OOS PERIOD — TOP 20 BY OOS CALMAR (25bps, 2016-2024)")
    print("=" * 88)
    oos_df = df[df["period"] == "OOS"].sort_values("calmar", ascending=False).head(20)
    print(f"{'Config':<24} {'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 68)
    for _, r in oos_df.iterrows():
        print(f"{r['config']:<24} {r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} {r['n_trades']:>7.0f}")

    # ── Verdict ───────────────────────────────────────────────────────────
    print("\n" + "=" * 88)
    print("VERDICT: configs beating Gen12_B on BOTH Ann>10% AND OOS Calmar>=1.002")
    print("=" * 88)
    g12b_oos = df[(df["config"] == "Baseline_VP20") & (df["period"] == "OOS")]
    baseline_cal = g12b_oos["calmar"].values[0] if not g12b_oos.empty else 1.002
    g12b_full = df[(df["config"] == "Baseline_VP20") & (df["period"] == "Full")]
    baseline_ann = g12b_full["ann_return_pct"].values[0] if not g12b_full.empty else 8.5

    oos_calmars = df[df["period"] == "OOS"].set_index("config")["calmar"]
    full_anns = df[df["period"] == "Full"].set_index("config")["ann_return_pct"]
    full_mdds = df[df["period"] == "Full"].set_index("config")["mdd_pct"]

    winners = []
    for cfg in configs:
        cal = oos_calmars.get(cfg, 0)
        ann = full_anns.get(cfg, 0)
        mdd = full_mdds.get(cfg, 0)
        if cal >= baseline_cal and ann >= 10.0:
            winners.append((cfg, ann, mdd, cal))

    if not winners:
        print(f"  No configs beat both thresholds (Ann>=10%, OOS Cal>={baseline_cal:.3f})")
        print(f"  Baseline_VP20: Ann={baseline_ann:.1f}%, OOS Cal={baseline_cal:.3f}")
        # Show best by ann return anyway
        print("\n  Best by Ann return (full period):")
        for _, r in full_df.head(5).iterrows():
            oos_cal = oos_calmars.get(r["config"], float("nan"))
            print(f"    {r['config']:<22} Ann={r['ann_return_pct']:.1f}% "
                  f"MDD={r['mdd_pct']:.1f}% OOS_Cal={oos_cal:.3f}")
    else:
        winners.sort(key=lambda x: x[1], reverse=True)
        for cfg, ann, mdd, cal in winners:
            print(f"  ✓ {cfg:<22} Ann={ann:.1f}% MDD={mdd:.1f}% OOS_Cal={cal:.3f}")

    print(f"\nTotal runs: {total}")


if __name__ == "__main__":
    main()
