"""
run_gen15c.py — Gen 15C: Aggressive RM Sweep (Let Winners Run)
===============================================================
Hypothesis:
    Gen 15 found trail=-4% is the dominant improvement. But the user's insight
    is that trail should always fire IN PROFIT: |trail| < hurdle. This means
    the trail can only trigger once you've already made money (HWM > entry +
    hurdle), and even after a trail drawdown you still exit above entry.

    Key constraint: trail < hurdle  (absolute values)
      e.g. hurdle=+5%, trail=-4%  → trail arms at +5% HWM, fires at -4% from
           HWM → worst-case exit at +1% net. Always a winner.
      e.g. hurdle=+10%, trail=-6% → worst-case exit at +4% net.

    This sweep explores HIGHER hurdles (let it run before arming) and LOOSER
    stops (more room for initial volatility before the flat stop fires).

Sweep grid:
    stop:   -8%, -10%, -12%, -15%          (looser flat stop for more room)
    hurdle: +5%, +7%, +10%, +15%           (higher hurdle = let it run more)
    trail:  -3%, -4%, -6%, -8%             (trail < hurdle enforced)
    Constraint 1: trail < hurdle  (|trail| < hurdle — fires in profit only)
    Constraint 2: |stop| >= |trail| + 1pp  (stop is the backstop)

Signal + Allocator fixed: Gen12_B (composite_ewlsr, VolParity n=20)
Baseline (Gen15_A): stop=-6%, hurdle=+3%, trail=-4% → Ann=8.6%, OOS Cal=1.252
Baseline (Gen12_B): stop=-8%, hurdle=+3%, trail=-6% → Ann=8.5%, OOS Cal=1.004
Target: Ann% > 9.5% full-period, OOS Calmar >= 0.95
Stretch: Ann% > 10.5% full-period, OOS Calmar >= 0.85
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

# Aggressive grid: higher hurdles, trail < hurdle (fires in profit only)
STOPS   = [-0.08, -0.10, -0.12, -0.15]
HURDLES = [ 0.05,  0.07,  0.10,  0.15]
TRAILS  = [-0.03, -0.04, -0.06, -0.08]


def _make_rm(stop: float, hurdle: float, trail: float) -> CompositeRM:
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


def make_engine(price_store, indicator_data, universe, stop, hurdle, trail, start, end):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(indicator_data=indicator_data, **G12B_SIG),
        rm_policy=_make_rm(stop, hurdle, trail),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
    )


def build_configs():
    """
    Generate valid (stop, hurdle, trail) combos.
    Constraint 1: |trail| < hurdle  (trail fires in profit territory only)
    Constraint 2: |stop| >= |trail| + 0.01  (stop is looser than trail)
    """
    configs = {}
    for stop in STOPS:
        for hurdle in HURDLES:
            for trail in TRAILS:
                # Constraint 1: trail fires in profit (|trail| < hurdle)
                if abs(trail) >= hurdle:
                    continue
                # Constraint 2: stop must be looser than trail
                if abs(stop) < abs(trail) + 0.01:
                    continue
                tag = (f"s{int(abs(stop)*100):02d}_h{int(hurdle*100):02d}"
                       f"_t{int(abs(trail)*100):02d}")
                configs[tag] = (stop, hurdle, trail)
    return configs


def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)

    print("=" * 80)
    print("TimonSignalLab — Gen 15C: Aggressive RM (trail < hurdle, let winners run)")
    print(f"Grid: stop={[int(s*100) for s in STOPS]}%  "
          f"hurdle={[int(h*100) for h in HURDLES]}%  "
          f"trail={[int(t*100) for t in TRAILS]}%")
    print(f"Constraints: |trail| < hurdle (fires in profit)  AND  |stop| >= |trail|+1pp")
    print(f"Valid combos: {len(configs)}  |  Total runs: {total}")
    print(f"Baseline Gen15_A: stop=-6%, hurdle=+3%, trail=-4%  →  Ann=8.6%, OOS Cal=1.252")
    print(f"Baseline Gen12_B: stop=-8%, hurdle=+3%, trail=-6%  →  Ann=8.5%, OOS Cal=1.004")
    print(f"Target: Ann% > 9.5% (full), OOS Calmar >= 0.95")
    print(f"Stretch: Ann% > 10.5% (full), OOS Calmar >= 0.85")
    print("=" * 80)

    # Print the valid combo table so we can see what we're testing
    print("\nValid combos:")
    for tag, (stop, hurdle, trail) in configs.items():
        net_worst = hurdle + trail  # worst-case net exit (trail fires from HWM=hurdle)
        print(f"  {tag}  stop={stop*100:.0f}%  hurdle={hurdle*100:.0f}%  "
              f"trail={trail*100:.0f}%  worst-case-net={net_worst*100:+.0f}%")
    print()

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
    i = 0
    results = []

    for cfg_name, (stop, hurdle, trail) in configs.items():
        for period_name, start, end in PERIODS:
            i += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  stop, hurdle, trail, start, end)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0
                if period_name == "Full":
                    print(f"[{i:4d}/{total}] {cfg_name}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                else:
                    print(f"[{i:4d}/{total}] {cfg_name}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")
                m["config"] = cfg_name
                m["period"] = period_name
                m["stop"] = stop
                m["hurdle"] = hurdle
                m["trail"] = trail
                results.append(m)
            except Exception as e:
                print(f"[{i:4d}/{total}] {cfg_name}  {period_name:<5} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen15c_rm_sweep_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # ── Full period: top 20 by Ann return ────────────────────────────────
    print("\n" + "=" * 92)
    print("FULL PERIOD — TOP 20 BY ANN RETURN (25bps, 2006-2024)")
    print("=" * 92)
    full_df = df[df["period"] == "Full"].sort_values("ann_return_pct", ascending=False).head(20)
    print(f"{'Config':<28} {'stop':>5} {'hurdle':>7} {'trail':>6} {'worst%':>7} "
          f"{'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'WR%':>6} {'Trades':>7}")
    print("-" * 92)
    for _, r in full_df.iterrows():
        net = (r['hurdle'] + r['trail']) * 100
        print(f"{r['config']:<28} {r['stop']*100:>5.0f}% {r['hurdle']*100:>6.0f}% "
              f"{r['trail']*100:>5.0f}%  {net:>+6.0f}%  "
              f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
              f"{r.get('win_rate_pct',0):>6.1f} {r['n_trades']:>7.0f}")

    # ── OOS: top 20 by Calmar ─────────────────────────────────────────────
    print("\n" + "=" * 92)
    print("OOS PERIOD — TOP 20 BY OOS CALMAR (25bps, 2016-2024)")
    print("=" * 92)
    oos_df = df[df["period"] == "OOS"].sort_values("calmar", ascending=False).head(20)
    print(f"{'Config':<28} {'stop':>5} {'hurdle':>7} {'trail':>6} {'worst%':>7} "
          f"{'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 88)
    for _, r in oos_df.iterrows():
        net = (r['hurdle'] + r['trail']) * 100
        print(f"{r['config']:<28} {r['stop']*100:>5.0f}% {r['hurdle']*100:>6.0f}% "
              f"{r['trail']*100:>5.0f}%  {net:>+6.0f}%  "
              f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} {r['n_trades']:>7.0f}")

    # ── Pareto: Ann% > 9.5% AND OOS Calmar >= 0.95 ───────────────────────
    print("\n" + "=" * 92)
    print("TARGET: Full Ann% > 9.5% AND OOS Calmar >= 0.95")
    print("=" * 92)
    oos_calmars = df[df["period"] == "OOS"].set_index("config")["calmar"]
    full_anns   = df[df["period"] == "Full"].set_index("config")["ann_return_pct"]
    full_mdds   = df[df["period"] == "Full"].set_index("config")["mdd_pct"]
    full_sh     = df[df["period"] == "Full"].set_index("config")["sharpe"]

    target = []
    for cfg, (stop, hurdle, trail) in configs.items():
        cal = oos_calmars.get(cfg, 0)
        ann = full_anns.get(cfg, 0)
        mdd = full_mdds.get(cfg, 0)
        sh  = full_sh.get(cfg, 0)
        if ann > 9.5 and cal >= 0.95:
            target.append((cfg, stop, hurdle, trail, ann, mdd, sh, cal))

    if not target:
        print("  No configs hit target (Ann>9.5%, OOS Cal>=0.95).")
        print("  Best Ann% configs (full period):")
        for _, r in full_df.head(8).iterrows():
            cal = oos_calmars.get(r["config"], float("nan"))
            net = (r['hurdle'] + r['trail']) * 100
            print(f"    {r['config']:<28} Ann={r['ann_return_pct']:.1f}%  "
                  f"OOS_Cal={cal:.3f}  MDD={r['mdd_pct']:.1f}%  worst={net:+.0f}%")
    else:
        target.sort(key=lambda x: x[4], reverse=True)
        print(f"  {'Config':<28} {'stop':>5} {'hurdle':>7} {'trail':>6} {'worst%':>7} "
              f"{'Ann%':>6} {'MDD%':>7} {'Sharpe':>7} {'OOS_Cal':>8}")
        print("  " + "-" * 80)
        for cfg, stop, hurdle, trail, ann, mdd, sh, cal in target:
            net = (hurdle + trail) * 100
            print(f"  {cfg:<28} {stop*100:>5.0f}% {hurdle*100:>6.0f}% "
                  f"{trail*100:>5.0f}%  {net:>+6.0f}%  {ann:>6.1f} {mdd:>7.1f} "
                  f"{sh:>7.3f} {cal:>8.3f}")

    # ── Stretch: Ann% > 10.5% AND OOS Calmar >= 0.85 ─────────────────────
    print("\n" + "=" * 92)
    print("STRETCH: Full Ann% > 10.5% AND OOS Calmar >= 0.85")
    print("=" * 92)
    stretch = []
    for cfg, (stop, hurdle, trail) in configs.items():
        cal = oos_calmars.get(cfg, 0)
        ann = full_anns.get(cfg, 0)
        mdd = full_mdds.get(cfg, 0)
        sh  = full_sh.get(cfg, 0)
        if ann > 10.5 and cal >= 0.85:
            stretch.append((cfg, stop, hurdle, trail, ann, mdd, sh, cal))

    if not stretch:
        print("  No configs hit stretch goal (Ann>10.5%, OOS Cal>=0.85).")
    else:
        stretch.sort(key=lambda x: x[4], reverse=True)
        for cfg, stop, hurdle, trail, ann, mdd, sh, cal in stretch:
            net = (hurdle + trail) * 100
            print(f"  {cfg:<28} stop={stop*100:.0f}% hurdle={hurdle*100:.0f}% "
                  f"trail={trail*100:.0f}%  worst={net:+.0f}%  "
                  f"Ann={ann:.1f}% MDD={mdd:.1f}% Sharpe={sh:.3f} OOS_Cal={cal:.3f}")

    # ── Comparison vs baselines ───────────────────────────────────────────
    print("\n" + "=" * 92)
    print("COMPARISON vs BASELINES")
    print("=" * 92)
    print(f"  {'Config':<28} {'Ann%':>6} {'MDD%':>7} {'Sharpe':>7} {'OOS_Cal':>8} {'note'}")
    print("  " + "-" * 70)
    print(f"  {'Gen15_A (s06_h03_t04)':<28} {'8.6':>6} {'-9.0':>7} {'1.177':>7} {'1.252':>8}  ← prev best")
    print(f"  {'Gen12_B (s08_h03_t06)':<28} {'8.5':>6} {'-10.9':>7} {'1.037':>7} {'1.004':>8}  ← original")
    for _, r in full_df.head(5).iterrows():
        cal = oos_calmars.get(r["config"], float("nan"))
        print(f"  {r['config']:<28} {r['ann_return_pct']:>6.1f} {r['mdd_pct']:>7.1f} "
              f"{r['sharpe']:>7.3f} {cal:>8.3f}")

    print(f"\nTotal runs: {total}")


if __name__ == "__main__":
    main()
