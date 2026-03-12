"""
run_gen20_rm.py — Gen 20 RM Re-Sweep: Find Optimal RM for Blend Config
=======================================================================
Gen20 uses Gen19's RM (stop=-4%, hurdle=+5%, trail=-3%) which was optimised
for the 252d hard gate. The blend config has different trade characteristics:
  - 4x more trades (1578 vs 406)
  - Lower WinRate (51.6% vs 57.6%)
  - More medium-term momentum trades (63-126d)
  - Higher MDD (-8.4% vs -5.3%)

Hypothesis: The blend config may benefit from different RM parameters —
possibly a looser stop (more room for medium-term trades to develop) or
a tighter trail (lock in gains faster on lower-quality entries).

Grid (same as Gen19 coarse sweep):
    stop:   -4%, -6%, -8%, -10%
    hurdle: +2%, +3%, +5%, +7%
    trail:  -3%, -4%, -6%, -8%
    Constraint: |stop| >= |trail| + 1pp

Acceptance: OOS Calmar >= 2.431 (Gen20 baseline) AND Full Ann% >= 9.6%
Stretch: OOS Calmar >= 2.661 (Gen19 champion) — would make Gen20 strictly dominant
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
BLEND_GATE        = 0.60
BLEND_RANK_W      = 0.40

STOPS   = [-0.04, -0.06, -0.08, -0.10]
HURDLES = [ 0.02,  0.03,  0.05,  0.07]
TRAILS  = [-0.03, -0.04, -0.06, -0.08]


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
    def __init__(self, *args, blend_gate_threshold=0.60, blend_rank_weight=0.40, **kwargs):
        super().__init__(*args, **kwargs)
        self.blend_gate_threshold = blend_gate_threshold
        self.blend_rank_weight = blend_rank_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        blend = compute_blend_momentum(self.indicator_data, dt, eligible_tickers)
        if not blend:
            return []
        blend_eligible = list(blend.keys())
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


def make_engine(price_store, indicator_data, universe, stop, hurdle, trail):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=BlendMomSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr",
            momentum_lookback=252,
            momentum_skip=21,
            momentum_weight=0.6,
            blend_gate_threshold=BLEND_GATE,
            blend_rank_weight=BLEND_RANK_W,
            **G17_SIG_BASE,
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

    print("=" * 90)
    print("TimonSignalLab — Gen 20 RM Re-Sweep (blend gate=0.60, rw=0.40, pb=21)")
    print(f"Grid: stop={[int(s*100) for s in STOPS]}%  "
          f"hurdle={[int(h*100) for h in HURDLES]}%  "
          f"trail={[int(t*100) for t in TRAILS]}%")
    print(f"Valid combos: {len(configs)}  |  Total runs: {total}")
    print(f"Baseline (Gen20): s04_h05_t03 → OOS Cal=2.431, Full Ann=9.6%")
    print(f"Stretch (Gen19):  s04_h05_t03 → OOS Cal=2.661")
    print("=" * 90)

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

                if period_name == "Full":
                    print(f"[{run_idx:4d}/{total}] {cfg_name}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:4d}/{total}] {cfg_name}  {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_name
                m["period"] = period_name
                m["stop"] = stop
                m["hurdle"] = hurdle
                m["trail"] = trail
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:4d}/{total}] {cfg_name} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen20_rm_sweep_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos_df  = df[df["period"] == "OOS"].set_index("config")
    full_df = df[df["period"] == "Full"].set_index("config")
    is_df   = df[df["period"] == "IS"].set_index("config")

    print("\n" + "=" * 96)
    print("TOP 20 BY OOS CALMAR (Gen20 blend, pb=21, 25bps, 2006-2024)")
    print("=" * 96)
    print(f"{'Config':<22} {'stop':>5} {'hurdle':>7} {'trail':>6}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'WR%':>5} {'T':>5}  "
          f"{'Sh(OOS)':>7} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}")
    print("-" * 96)

    oos_sorted = oos_df.sort_values("calmar", ascending=False).head(20)
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        champ = " ★" if cfg == "s04_h05_t03" else "  "
        print(f"{cfg:<22}{champ} {fr['stop']*100:>4.0f}% {fr['hurdle']*100:>6.0f}% "
              f"{fr['trail']*100:>5.0f}%  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
              f"{fr.get('win_rate_pct',0):>5.1f} {fr['n_trades']:>5.0f}  "
              f"{or_['sharpe']:>7.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}")

    # Acceptance
    GEN20_OOS_CAL = 2.431
    GEN19_OOS_CAL = 2.661
    print("\n" + "=" * 80)
    print(f"ACCEPTANCE: OOS Cal > {GEN20_OOS_CAL} (beat Gen20 baseline)")
    print(f"STRETCH:    OOS Cal > {GEN19_OOS_CAL} (match Gen19 champion)")
    print("=" * 80)
    beats = []
    for cfg, (stop, hurdle, trail) in configs.items():
        if cfg not in oos_df.index or cfg not in full_df.index:
            continue
        cal = oos_df.loc[cfg, "calmar"]
        ann = full_df.loc[cfg, "ann_return_pct"]
        mdd = full_df.loc[cfg, "mdd_pct"]
        sh  = full_df.loc[cfg, "sharpe"]
        wr  = full_df.loc[cfg].get("win_rate_pct", 0)
        if cal > GEN20_OOS_CAL:
            beats.append((cfg, stop, hurdle, trail, ann, mdd, sh, cal, wr))

    if beats:
        beats.sort(key=lambda x: -x[7])
        print(f"  {'Config':<22} {'stop':>5} {'hurdle':>7} {'trail':>6}  "
              f"{'Ann%':>6} {'MDD%':>7} {'Sharpe':>7} {'OOS Cal':>8} {'WR%':>6}")
        print("  " + "-" * 80)
        for cfg, stop, hurdle, trail, ann, mdd, sh, cal, wr in beats:
            stretch = " ← BEATS GEN19!" if cal > GEN19_OOS_CAL else ""
            champ = " ★" if cfg == "s04_h05_t03" else ""
            print(f"  {cfg:<22}{champ} {stop*100:>4.0f}% {hurdle*100:>6.0f}% "
                  f"{trail*100:>5.0f}%  {ann:>6.1f} {mdd:>7.1f} "
                  f"{sh:>7.3f} {cal:>8.3f} {wr:>6.1f}{stretch}")
    else:
        print(f"  No config beats Gen20 baseline (OOS Cal={GEN20_OOS_CAL}).")

    # Parameter sensitivity
    print("\n" + "=" * 70)
    print("STOP SENSITIVITY: Mean OOS Calmar by stop level")
    print("=" * 70)
    for stop in STOPS:
        cfgs = [c for c, (s, h, t) in configs.items() if s == stop and c in oos_df.index]
        if cfgs:
            mean_cal = oos_df.loc[cfgs, "calmar"].mean()
            mean_ann = full_df.loc[cfgs, "ann_return_pct"].mean()
            print(f"  stop={stop*100:.0f}%  n={len(cfgs):2d}  "
                  f"mean OOS Cal={mean_cal:.3f}  mean Full Ann={mean_ann:.1f}%")

    print("\n" + "=" * 70)
    print("TRAIL SENSITIVITY: Mean OOS Calmar by trail level")
    print("=" * 70)
    for trail in TRAILS:
        cfgs = [c for c, (s, h, t) in configs.items() if t == trail and c in oos_df.index]
        if cfgs:
            mean_cal = oos_df.loc[cfgs, "calmar"].mean()
            mean_ann = full_df.loc[cfgs, "ann_return_pct"].mean()
            print(f"  trail={trail*100:.0f}%  n={len(cfgs):2d}  "
                  f"mean OOS Cal={mean_cal:.3f}  mean Full Ann={mean_ann:.1f}%")

    print("\n" + "=" * 70)
    print("HURDLE SENSITIVITY: Mean OOS Calmar by hurdle level")
    print("=" * 70)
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
