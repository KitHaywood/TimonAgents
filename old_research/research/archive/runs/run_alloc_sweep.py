"""
run_alloc_sweep.py — Allocator Fine-Tune: target_vol sweep
===========================================================
Tests target_vol ∈ {0.3%, 0.5%, 0.7%} for both Gen19 and Gen20.

Current: target_vol=0.5%/day for both.

Hypothesis:
  - Lower target_vol (0.3%) → smaller positions → lower MDD, lower Ann%
  - Higher target_vol (0.7%) → larger positions → higher Ann%, higher MDD

Acceptance: Ann% improvement >= 0.5pp vs baseline without MDD exceeding -15%.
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

TARGET_VOLS = [0.003, 0.005, 0.007]   # 0.3%, 0.5%, 0.7%

# Gen19: 252d gate, s04_h05_t03
# Gen20: blend gate=0.60, s04_h02_t03
CONFIGS = [
    ("gen19", "gate_252d",  0.50, 0.60, -0.04, 0.05, -0.03),
    ("gen20", "full_blend", 0.60, 0.40, -0.04, 0.02, -0.03),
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


def make_engine(price_store, indicator_data, universe,
                blend_mode, gate_thr, rank_w, stop, hurdle, trail, target_vol):
    alloc = {"type": "vol_parity", "max_positions": 20,
             "target_vol_pct": target_vol, "normalise": True}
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
        allocator=build_allocator(alloc),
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


def main():
    total = len(CONFIGS) * len(TARGET_VOLS) * len(PERIODS)
    print("=" * 80)
    print("TimonSignalLab — Allocator Fine-Tune: target_vol sweep")
    print(f"target_vol: {[f'{v*100:.1f}%' for v in TARGET_VOLS]}")
    print(f"Configs: Gen19 (252d gate, s04_h05_t03) + Gen20 (blend, s04_h02_t03)")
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
    ind_time = time.time() - t0
    print(f"Precompute done: {ind_time:.1f}s")

    price_store = PriceStore(price_data)
    run_idx = 0
    results = []

    for cfg_name, blend_mode, gate_thr, rank_w, stop, hurdle, trail in CONFIGS:
        for tv in TARGET_VOLS:
            label = f"{cfg_name}_tv{int(tv*1000):03d}"
            for period_name, start, end in PERIODS:
                run_idx += 1
                t0 = time.time()
                try:
                    eng = make_engine(price_store, indicator_data, universe,
                                      blend_mode, gate_thr, rank_w, stop, hurdle, trail, tv)
                    res = eng.run(start, end, indicator_data)
                    m = res["metrics"]
                    elapsed = time.time() - t0

                    base = " ★" if tv == 0.005 else "  "
                    if period_name == "Full":
                        print(f"[{run_idx:2d}/{total}] {label}{base} {period_name:<5} "
                              f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                              f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                              f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                    else:
                        print(f"[{run_idx:2d}/{total}] {label}{base} {period_name:<5} "
                              f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                              f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                    m["config"] = cfg_name
                    m["label"] = label
                    m["period"] = period_name
                    m["target_vol"] = tv
                    results.append(m)
                except Exception as e:
                    print(f"[{run_idx:2d}/{total}] {label} {period_name} ERROR: {e}")
                    import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"alloc_sweep_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos_df  = df[df["period"] == "OOS"].set_index("label")
    full_df = df[df["period"] == "Full"].set_index("label")

    print("\n" + "=" * 90)
    print("ALLOCATOR SWEEP RESULTS")
    print("=" * 90)
    print(f"{'Label':<22} {'tv%':>5}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'Sh(OOS)':>7} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}")
    print("-" * 90)

    for cfg_name, *_ in CONFIGS:
        for tv in TARGET_VOLS:
            label = f"{cfg_name}_tv{int(tv*1000):03d}"
            if label not in full_df.index or label not in oos_df.index:
                continue
            fr = full_df.loc[label]
            or_ = oos_df.loc[label]
            base = " ★" if tv == 0.005 else "  "
            print(f"{label:<22}{base} {tv*100:>4.1f}%  "
                  f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
                  f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
                  f"{or_['sharpe']:>7.3f} {or_['ann_return_pct']:>10.1f} "
                  f"{or_['calmar']:>9.3f}")
        print()

    print("\n" + "=" * 70)
    print("TARGET_VOL IMPACT vs BASELINE (tv=0.5%)")
    print("=" * 70)
    for cfg_name, *_ in CONFIGS:
        base_lbl = f"{cfg_name}_tv005"
        print(f"\n  {cfg_name.upper()}:")
        if base_lbl not in full_df.index:
            continue
        base_ann = full_df.loc[base_lbl, "ann_return_pct"]
        base_mdd = full_df.loc[base_lbl, "mdd_pct"]
        base_cal = oos_df.loc[base_lbl, "calmar"]
        for tv in TARGET_VOLS:
            label = f"{cfg_name}_tv{int(tv*1000):03d}"
            if label not in full_df.index:
                continue
            ann = full_df.loc[label, "ann_return_pct"]
            mdd = full_df.loc[label, "mdd_pct"]
            cal = oos_df.loc[label, "calmar"]
            marker = " ← baseline" if tv == 0.005 else ""
            print(f"    tv={tv*100:.1f}%: Full Ann={ann:.1f}% ({ann-base_ann:+.1f}pp)  "
                  f"MDD={mdd:.1f}% ({mdd-base_mdd:+.1f}pp)  "
                  f"OOS Cal={cal:.3f} ({cal-base_cal:+.3f}){marker}")

    print("\n" + "=" * 70)
    print("ACCEPTANCE: Ann% improvement >= 0.5pp AND MDD >= -15%")
    print("=" * 70)
    for cfg_name, *_ in CONFIGS:
        base_lbl = f"{cfg_name}_tv005"
        if base_lbl not in full_df.index:
            continue
        base_ann = full_df.loc[base_lbl, "ann_return_pct"]
        for tv in TARGET_VOLS:
            if tv == 0.005:
                continue
            label = f"{cfg_name}_tv{int(tv*1000):03d}"
            if label not in full_df.index:
                continue
            ann = full_df.loc[label, "ann_return_pct"]
            mdd = full_df.loc[label, "mdd_pct"]
            ann_ok = (ann - base_ann) >= 0.5
            mdd_ok = mdd >= -15.0
            overall = ann_ok and mdd_ok
            print(f"  {label}: {'PASS' if overall else 'FAIL'}")
            print(f"    {'✓' if ann_ok else '✗'} Ann% improvement >= 0.5pp  ({ann-base_ann:+.1f}pp)")
            print(f"    {'✓' if mdd_ok else '✗'} Full MDD% >= -15%          ({mdd:.1f}%)")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
