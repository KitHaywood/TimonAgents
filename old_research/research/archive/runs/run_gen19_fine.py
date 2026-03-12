"""
run_gen19_fine.py — Gen 19 Fine Sweep: Narrow RM Grid Around Champion
======================================================================
Gen19 champion: stop=-4%, hurdle=+5%, trail=-3% (OOS Cal=2.661, WF Median=3.206)

This sweep narrows the grid to find if there's a better RM configuration
in the vicinity of the champion.

Grid:
    stop:   -3%, -4%, -5%
    hurdle: +3%, +5%, +7%
    trail:  -2%, -3%, -4%
    Constraint: |stop| >= |trail| + 1pp

Valid combos: 3*3*3 = 27, minus constraint violations
Acceptance: OOS Calmar >= 2.661 (Gen19 champion)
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

MOM_THRESHOLD = 0.50

STOPS   = [-0.03, -0.04, -0.05]
HURDLES = [ 0.03,  0.05,  0.07]
TRAILS  = [-0.02, -0.03, -0.04]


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


def make_engine(price_store, indicator_data, universe, stop, hurdle, trail):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=MomFilterSignalEngine(
            indicator_data=indicator_data,
            min_mom_threshold=MOM_THRESHOLD,
            **G17_SIG,
        ),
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
        penalty_box_days=21,
    )


def build_configs() -> dict:
    configs = {}
    for stop in STOPS:
        for hurdle in HURDLES:
            for trail in TRAILS:
                if abs(stop) < abs(trail) + 0.01:
                    continue
                tag = f"s{int(abs(stop)*100):02d}_h{int(hurdle*100):02d}_t{int(abs(trail)*100):02d}"
                configs[tag] = (stop, hurdle, trail)
    return configs


def main():
    configs = build_configs()
    total = len(configs) * len(PERIODS)

    print("=" * 80)
    print("TimonSignalLab — Gen 19 Fine Sweep: Narrow RM Grid (mom050, pb=21)")
    print(f"Grid: stop={[int(s*100) for s in STOPS]}%  "
          f"hurdle={[int(h*100) for h in HURDLES]}%  "
          f"trail={[int(t*100) for t in TRAILS]}%")
    print(f"Valid combos: {len(configs)}  |  Total runs: {total}")
    print(f"Champion: s04_h05_t03 → OOS Cal=2.661  |  Acceptance: OOS Cal >= 2.661")
    print("=" * 80)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print(f"Loaded {len(price_data)} tickers")

    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=False)
    ind_time = time.time() - t0
    print(f"Precompute done: {ind_time:.1f}s")

    price_store = PriceStore(price_data)
    run_idx = 0
    results = []

    for cfg_name, (stop, hurdle, trail) in configs.items():
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, stop, hurdle, trail)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                champ = " ★" if cfg_name == "s04_h05_t03" else ""
                if period_name == "Full":
                    print(f"[{run_idx:3d}/{total}] {cfg_name}{champ:<3} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:3d}/{total}] {cfg_name}{champ:<3} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_name
                m["period"] = period_name
                m["stop"] = stop
                m["hurdle"] = hurdle
                m["trail"] = trail
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:3d}/{total}] {cfg_name} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen19_fine_sweep_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos_df  = df[df["period"] == "OOS"].set_index("config")
    full_df = df[df["period"] == "Full"].set_index("config")
    is_df   = df[df["period"] == "IS"].set_index("config")

    print("\n" + "=" * 92)
    print("FULL RESULTS — SORTED BY OOS CALMAR (mom050, pb=21, 25bps, 2006-2024)")
    print("=" * 92)
    print(f"{'Config':<16} {'stop':>5} {'hurdle':>7} {'trail':>6}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'WR%':>5} {'T':>5}  "
          f"{'Sh(OOS)':>8} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}")
    print("-" * 92)

    oos_sorted = oos_df.sort_values("calmar", ascending=False)
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        champ = " ★" if cfg == "s04_h05_t03" else "  "
        print(f"{cfg:<16}{champ} {fr['stop']*100:>5.0f}% {fr['hurdle']*100:>6.0f}% "
              f"{fr['trail']*100:>5.0f}%  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
              f"{fr.get('win_rate_pct',0):>5.1f} {fr['n_trades']:>5.0f}  "
              f"{or_['sharpe']:>8.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}")

    # Acceptance
    GEN19_OOS_CAL = 2.661
    print("\n" + "=" * 80)
    print(f"ACCEPTANCE: OOS Calmar > {GEN19_OOS_CAL} (beat Gen19 champion)")
    print("=" * 80)
    beats = []
    for cfg, (stop, hurdle, trail) in configs.items():
        if cfg not in oos_df.index or cfg not in full_df.index:
            continue
        cal = oos_df.loc[cfg, "calmar"]
        if cal > GEN19_OOS_CAL:
            beats.append((cfg, stop, hurdle, trail,
                          full_df.loc[cfg, "ann_return_pct"],
                          full_df.loc[cfg, "mdd_pct"],
                          full_df.loc[cfg, "sharpe"], cal))

    if beats:
        beats.sort(key=lambda x: -x[7])
        print(f"  {'Config':<16} {'stop':>5} {'hurdle':>7} {'trail':>6}  "
              f"{'Ann%':>6} {'MDD%':>7} {'Sharpe':>7} {'OOS Cal':>8}")
        print("  " + "-" * 65)
        for cfg, stop, hurdle, trail, ann, mdd, sh, cal in beats:
            marker = " ← NEW CHAMPION" if cal == max(b[7] for b in beats) else ""
            print(f"  {cfg:<16} {stop*100:>5.0f}% {hurdle*100:>6.0f}% "
                  f"{trail*100:>5.0f}%  {ann:>6.1f} {mdd:>7.1f} "
                  f"{sh:>7.3f} {cal:>8.3f}{marker}")
    else:
        print(f"  No config beats Gen19 champion (OOS Cal={GEN19_OOS_CAL}).")
        top3 = oos_sorted.head(3)
        print(f"  Closest challengers:")
        for cfg, or_ in top3.iterrows():
            if cfg not in full_df.index:
                continue
            fr = full_df.loc[cfg]
            champ = " ★" if cfg == "s04_h05_t03" else ""
            print(f"    {cfg:<16}{champ}  OOS Cal={or_['calmar']:.3f}  "
                  f"Full Ann={fr['ann_return_pct']:.1f}%  MDD={fr['mdd_pct']:.1f}%")

    # Parameter sensitivity
    print("\n" + "=" * 60)
    print("STOP SENSITIVITY: Mean OOS Calmar by stop level")
    print("=" * 60)
    for stop in STOPS:
        cfgs = [c for c, (s, h, t) in configs.items() if s == stop and c in oos_df.index]
        if cfgs:
            mean_cal = oos_df.loc[cfgs, "calmar"].mean()
            mean_ann = full_df.loc[cfgs, "ann_return_pct"].mean()
            print(f"  stop={stop*100:.0f}%  n={len(cfgs):2d}  "
                  f"mean OOS Cal={mean_cal:.3f}  mean Full Ann={mean_ann:.1f}%")

    print("\n" + "=" * 60)
    print("TRAIL SENSITIVITY: Mean OOS Calmar by trail level")
    print("=" * 60)
    for trail in TRAILS:
        cfgs = [c for c, (s, h, t) in configs.items() if t == trail and c in oos_df.index]
        if cfgs:
            mean_cal = oos_df.loc[cfgs, "calmar"].mean()
            mean_ann = full_df.loc[cfgs, "ann_return_pct"].mean()
            print(f"  trail={trail*100:.0f}%  n={len(cfgs):2d}  "
                  f"mean OOS Cal={mean_cal:.3f}  mean Full Ann={mean_ann:.1f}%")

    print("\n" + "=" * 60)
    print("HURDLE SENSITIVITY: Mean OOS Calmar by hurdle level")
    print("=" * 60)
    for hurdle in HURDLES:
        cfgs = [c for c, (s, h, t) in configs.items() if h == hurdle and c in oos_df.index]
        if cfgs:
            mean_cal = oos_df.loc[cfgs, "calmar"].mean()
            mean_ann = full_df.loc[cfgs, "ann_return_pct"].mean()
            print(f"  hurdle={hurdle*100:.0f}%  n={len(cfgs):2d}  "
                  f"mean OOS Cal={mean_cal:.3f}  mean Full Ann={mean_ann:.1f}%")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
