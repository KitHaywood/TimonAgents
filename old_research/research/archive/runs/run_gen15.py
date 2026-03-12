"""
run_gen15.py — Gen 15: Hurdle / Trail / Stop Sweep
====================================================
Hypothesis:
    AP_E uses stop=-8%, hurdle=+3%, trail=-6%. These were chosen conservatively
    to minimise MDD. Loosening the trail (let winners run longer) and/or raising
    the hurdle (delay trail arming) may increase Ann return at the cost of MDD.
    Tightening the flat stop may reduce MDD without hurting return much.

    The three parameters interact:
      - stop:   hard floor from entry (fires in sharp drops before HWM is reached)
      - hurdle: HWM must reach +hurdle before trail arms (prevents early noise exits)
      - trail:  exit if price falls |trail| from HWM (once armed)
      - Constraint: |stop| > |trail| (stop is the backstop, trail is the primary exit)

Sweep grid:
    stop:   -6%, -8%, -10%, -12%
    hurdle: +2%, +3%, +5%, +7%
    trail:  -4%, -6%, -8%, -10%
    Valid combos only: |stop| >= |trail| + 1pp (stop must be looser than trail)

    ~40-50 valid combos × 3 periods = ~120-150 runs

Signal + Allocator fixed: Gen12_B (composite_ewlsr, VolParity n=20)
Acceptance: OOS Calmar >= 1.004 (Gen12_B) AND Ann% (full) > 8.5%
Stretch:    Ann% (full) > 10% with OOS Calmar >= 0.95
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

# Sweep grid
STOPS   = [-0.06, -0.08, -0.10, -0.12]
HURDLES = [ 0.02,  0.03,  0.05,  0.07]
TRAILS  = [-0.04, -0.06, -0.08, -0.10]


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
    Constraint: |stop| >= |trail| + 0.01  (stop must be at least 1pp looser than trail)
    """
    configs = {}
    for stop in STOPS:
        for hurdle in HURDLES:
            for trail in TRAILS:
                if abs(stop) < abs(trail) + 0.01:
                    continue  # stop must be looser than trail
                tag = f"s{int(abs(stop)*100):02d}_h{int(hurdle*100):02d}_t{int(abs(trail)*100):02d}"
                configs[tag] = (stop, hurdle, trail)
    return configs


def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)

    print("=" * 76)
    print("TimonSignalLab — Gen 15: Hurdle / Trail / Stop Sweep")
    print(f"Grid: stop={[int(s*100) for s in STOPS]}%  "
          f"hurdle={[int(h*100) for h in HURDLES]}%  "
          f"trail={[int(t*100) for t in TRAILS]}%")
    print(f"Valid combos: {len(configs)}  |  Total runs: {total}")
    print(f"Baseline (Gen12_B): stop=-8%, hurdle=+3%, trail=-6%  →  Ann=8.5%, OOS Cal=1.004")
    print("=" * 76)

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
    out_path = RESULTS_DIR / f"gen15_rm_sweep_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # ── Full period: top 20 by Ann return ────────────────────────────────
    print("\n" + "=" * 88)
    print("FULL PERIOD — TOP 20 BY ANN RETURN (25bps, 2006-2024)")
    print("=" * 88)
    full_df = df[df["period"] == "Full"].sort_values("ann_return_pct", ascending=False).head(20)
    print(f"{'Config':<26} {'stop':>5} {'hurdle':>7} {'trail':>6} "
          f"{'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'WR%':>6} {'Trades':>7}")
    print("-" * 88)
    for _, r in full_df.iterrows():
        print(f"{r['config']:<26} {r['stop']*100:>5.0f}% {r['hurdle']*100:>6.0f}% "
              f"{r['trail']*100:>5.0f}%  "
              f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
              f"{r.get('win_rate_pct',0):>6.1f} {r['n_trades']:>7.0f}")

    # ── OOS: top 20 by Calmar ─────────────────────────────────────────────
    print("\n" + "=" * 88)
    print("OOS PERIOD — TOP 20 BY OOS CALMAR (25bps, 2016-2024)")
    print("=" * 88)
    oos_df = df[df["period"] == "OOS"].sort_values("calmar", ascending=False).head(20)
    print(f"{'Config':<26} {'stop':>5} {'hurdle':>7} {'trail':>6} "
          f"{'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 84)
    for _, r in oos_df.iterrows():
        print(f"{r['config']:<26} {r['stop']*100:>5.0f}% {r['hurdle']*100:>6.0f}% "
              f"{r['trail']*100:>5.0f}%  "
              f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} {r['n_trades']:>7.0f}")

    # ── Pareto front: OOS Calmar >= baseline AND Ann% > baseline ─────────
    print("\n" + "=" * 88)
    print("PARETO: OOS Calmar >= 1.004 AND Full Ann% >= 8.5% (both better than Gen12_B)")
    print("=" * 88)
    oos_calmars = df[df["period"] == "OOS"].set_index("config")["calmar"]
    full_anns   = df[df["period"] == "Full"].set_index("config")["ann_return_pct"]
    full_mdds   = df[df["period"] == "Full"].set_index("config")["mdd_pct"]
    full_sh     = df[df["period"] == "Full"].set_index("config")["sharpe"]

    pareto = []
    for cfg, (stop, hurdle, trail) in configs.items():
        cal = oos_calmars.get(cfg, 0)
        ann = full_anns.get(cfg, 0)
        mdd = full_mdds.get(cfg, 0)
        sh  = full_sh.get(cfg, 0)
        if cal >= 1.004 and ann >= 8.5:
            pareto.append((cfg, stop, hurdle, trail, ann, mdd, sh, cal))

    if not pareto:
        print("  No configs beat Gen12_B on both metrics simultaneously.")
        print("  Best OOS Calmar configs:")
        for _, r in oos_df.head(5).iterrows():
            ann = full_anns.get(r["config"], float("nan"))
            print(f"    {r['config']:<26} OOS_Cal={r['calmar']:.3f}  Full_Ann={ann:.1f}%  MDD={r['mdd_pct']:.1f}%")
        print("\n  Best Ann% configs:")
        for _, r in full_df.head(5).iterrows():
            cal = oos_calmars.get(r["config"], float("nan"))
            print(f"    {r['config']:<26} Full_Ann={r['ann_return_pct']:.1f}%  OOS_Cal={cal:.3f}  MDD={r['mdd_pct']:.1f}%")
    else:
        pareto.sort(key=lambda x: x[4], reverse=True)  # sort by Ann%
        print(f"  {'Config':<26} {'stop':>5} {'hurdle':>7} {'trail':>6} "
              f"{'Ann%':>6} {'MDD%':>7} {'Sharpe':>7} {'OOS_Cal':>8}")
        print("  " + "-" * 76)
        for cfg, stop, hurdle, trail, ann, mdd, sh, cal in pareto:
            print(f"  {cfg:<26} {stop*100:>5.0f}% {hurdle*100:>6.0f}% "
                  f"{trail*100:>5.0f}%  {ann:>6.1f} {mdd:>7.1f} {sh:>7.3f} {cal:>8.3f}")

    # ── Stretch goal: Ann% > 10% with OOS Calmar >= 0.95 ─────────────────
    print("\n" + "=" * 88)
    print("STRETCH: Full Ann% > 10% AND OOS Calmar >= 0.95")
    print("=" * 88)
    stretch = []
    for cfg, (stop, hurdle, trail) in configs.items():
        cal = oos_calmars.get(cfg, 0)
        ann = full_anns.get(cfg, 0)
        mdd = full_mdds.get(cfg, 0)
        sh  = full_sh.get(cfg, 0)
        if ann > 10.0 and cal >= 0.95:
            stretch.append((cfg, stop, hurdle, trail, ann, mdd, sh, cal))

    if not stretch:
        print("  No configs hit stretch goal (Ann>10%, OOS Cal>=0.95).")
    else:
        stretch.sort(key=lambda x: x[4], reverse=True)
        for cfg, stop, hurdle, trail, ann, mdd, sh, cal in stretch:
            print(f"  {cfg:<26} stop={stop*100:.0f}% hurdle={hurdle*100:.0f}% "
                  f"trail={trail*100:.0f}%  Ann={ann:.1f}% MDD={mdd:.1f}% "
                  f"Sharpe={sh:.3f} OOS_Cal={cal:.3f}")

    print(f"\nTotal runs: {total}")


if __name__ == "__main__":
    main()
