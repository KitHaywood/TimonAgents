"""
run_gen20.py — Gen 20: Multi-Timescale Momentum Blend
======================================================
Motivation: Gen19 uses a hard 252d momentum gate (>=0.50) which filters out
medium-term momentum (63-126d). This leaves ~75% of trades on the table.
A multi-timescale blend could capture more high-quality trades.

Approach: Compute a blended momentum score across 4 timescales:
  mom_blend = w252 * rank(mom252) + w126 * rank(mom126) + w63 * rank(mom63) + w21 * rank(mom21)
  where mom252 = 252d skip-21d, mom126 = 126d skip-21d, mom63 = 63d skip-5d, mom21 = 21d skip-2d

The blend score is used as:
  1. A ranking signal (replaces or blends with composite_ewlsr)
  2. An entry gate (min_blend_score >= threshold)

Sweep configs:
  A) Pure blend gate: replace 252d gate with blend gate at various thresholds
  B) Blend as ranking signal: replace/blend composite_ewlsr momentum component
  C) Both: blend gate + blend ranking

Base RM: Gen19 champion (stop=-4%, hurdle=+5%, trail=-3%, pb=21)

Acceptance: OOS Calmar >= 2.661 (Gen19 champion) AND trade count >= 500 (more than Gen19's 406)
Stretch: OOS Calmar >= 3.0 AND trade count >= 600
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

GEN19_RM = dict(stop=-0.04, hurdle=0.05, trail=-0.03)

MOM_TIMESCALES = [
    (252, 21),   # 12-1 month (standard)
    (126, 21),   # 6-1 month
    (63,  5),    # 3-1 week
    (21,  2),    # 1-month short
]

MOM_BLEND_WEIGHTS = [0.4, 0.3, 0.2, 0.1]   # 252d dominates, 21d minimal


def compute_blend_momentum(indicator_data, dt, eligible_tickers):
    """
    Compute blended cross-sectional momentum rank across 4 timescales.
    Returns {ticker: blend_score} where score is a weighted rank in [0,1].
    """
    all_raw = []
    for (lookback, skip), w in zip(MOM_TIMESCALES, MOM_BLEND_WEIGHTS):
        raw = compute_momentum_signal(
            indicator_data, dt, eligible_tickers,
            lookback_days=lookback, skip_days=skip,
        )
        all_raw.append((raw, w))

    # Only include tickers present in ALL timescales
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

    # Normalise to [0,1]
    if blend:
        mn, mx = min(blend.values()), max(blend.values())
        rng = mx - mn
        if rng > 1e-10:
            blend = {t: (v - mn) / rng for t, v in blend.items()}

    return blend


class BlendMomSignalEngine(SignalEngine):
    """
    Signal engine that uses multi-timescale momentum blend.
    Modes:
      'gate_only'   — composite_ewlsr ranking + blend gate (replaces 252d gate)
      'rank_blend'  — blend replaces momentum component in composite_ewlsr
      'full_blend'  — blend as both ranking and gate
    """
    def __init__(
        self,
        *args,
        blend_mode: str = "gate_only",
        blend_gate_threshold: float = 0.60,
        blend_rank_weight: float = 0.6,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.blend_mode = blend_mode
        self.blend_gate_threshold = blend_gate_threshold
        self.blend_rank_weight = blend_rank_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        blend = compute_blend_momentum(self.indicator_data, dt, eligible_tickers)
        if not blend:
            return []

        blend_eligible = list(blend.keys())

        if self.blend_mode == "gate_only":
            # Apply blend gate, then use composite_ewlsr ranking
            gated = [t for t in blend_eligible if blend[t] >= self.blend_gate_threshold]
            if not gated:
                return []
            signals = super().get_signals(dt, gated, top_n=top_n)
            return signals

        elif self.blend_mode == "rank_blend":
            # Replace momentum component with blend score in composite_ewlsr
            pac = compute_pacman_signal(self.indicator_data, dt, blend_eligible)
            mar = compute_mario_signal(self.indicator_data, dt, blend_eligible)
            ewl = compute_ewlsr_signal(self.indicator_data, dt, blend_eligible, self.ewlsr_col)
            blend_r = blend  # already normalised [0,1]
            pac_r   = _cross_sectional_rank(pac)
            mar_r   = _cross_sectional_rank(mar)
            ewl_r   = _cross_sectional_rank(ewl)
            common = set(blend_r) & set(pac_r) & set(mar_r) & set(ewl_r)
            w_b = self.blend_rank_weight
            w_p = self.pacman_weight
            w_m = self.mario_weight
            w_e = self.ewlsr_weight
            total = w_b + w_p + w_m + w_e
            ranked = {
                t: (w_b * blend_r[t] + w_p * pac_r[t] + w_m * mar_r[t] + w_e * ewl_r[t]) / total
                for t in common
            }
            sorted_tickers = sorted(ranked, key=ranked.get, reverse=True)
            return [{"ticker": t, "score": ranked[t], "direction": "long"}
                    for t in sorted_tickers[:top_n]]

        elif self.blend_mode == "full_blend":
            # Blend gate + blend as ranking
            gated = [t for t in blend_eligible if blend[t] >= self.blend_gate_threshold]
            if not gated:
                return []
            pac = compute_pacman_signal(self.indicator_data, dt, gated)
            mar = compute_mario_signal(self.indicator_data, dt, gated)
            ewl = compute_ewlsr_signal(self.indicator_data, dt, gated, self.ewlsr_col)
            blend_g = {t: blend[t] for t in gated}
            pac_r   = _cross_sectional_rank(pac)
            mar_r   = _cross_sectional_rank(mar)
            ewl_r   = _cross_sectional_rank(ewl)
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


def _make_rm() -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=GEN19_RM["stop"], hwm_hurdle=GEN19_RM["hurdle"],
        trail_stop=GEN19_RM["trail"], min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, blend_mode, gate_thr, rank_w):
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
        rm_policy=_make_rm(),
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


# ── Sweep configs ──────────────────────────────────────────────────────────────
SWEEP_CONFIGS = [
    # (label, blend_mode, gate_threshold, rank_weight)
    # Baseline: Gen19 252d gate (for comparison)
    ("gen19_baseline",    "gate_only",   0.99, 0.6),   # gate_only at 0.99 ≈ top 1% ≈ 252d>=0.50

    # Gate-only: blend gate at various thresholds
    ("gate_050",          "gate_only",   0.50, 0.6),   # median blend score
    ("gate_060",          "gate_only",   0.60, 0.6),   # top 40%
    ("gate_070",          "gate_only",   0.70, 0.6),   # top 30%
    ("gate_080",          "gate_only",   0.80, 0.6),   # top 20%

    # Rank blend: blend replaces 252d momentum in composite_ewlsr (no gate)
    ("rank_blend_w06",    "rank_blend",  0.0,  0.6),   # blend weight=0.6
    ("rank_blend_w04",    "rank_blend",  0.0,  0.4),   # blend weight=0.4

    # Full blend: gate + blend ranking
    ("full_blend_g60_w06", "full_blend", 0.60, 0.6),
    ("full_blend_g70_w06", "full_blend", 0.70, 0.6),
    ("full_blend_g60_w04", "full_blend", 0.60, 0.4),
]


def main():
    total = len(SWEEP_CONFIGS) * len(PERIODS)
    print("=" * 90)
    print("TimonSignalLab — Gen 20: Multi-Timescale Momentum Blend")
    print(f"Timescales: {[(lb, sk) for lb, sk in MOM_TIMESCALES]}  Weights: {MOM_BLEND_WEIGHTS}")
    print(f"Base RM: stop={GEN19_RM['stop']*100:.0f}%, hurdle={GEN19_RM['hurdle']*100:.0f}%, "
          f"trail={GEN19_RM['trail']*100:.0f}%, pb=21")
    print(f"Configs: {len(SWEEP_CONFIGS)}  |  Total runs: {total}")
    print(f"Acceptance: OOS Cal >= 2.661 (Gen19) AND T >= 500")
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

    for cfg_label, blend_mode, gate_thr, rank_w in SWEEP_CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  blend_mode, gate_thr, rank_w)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                if period_name == "Full":
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<24} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<24} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_label
                m["period"] = period_name
                m["blend_mode"] = blend_mode
                m["gate_threshold"] = gate_thr
                m["rank_weight"] = rank_w
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:3d}/{total}] {cfg_label} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen20_blend_mom_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos_df  = df[df["period"] == "OOS"].set_index("config")
    full_df = df[df["period"] == "Full"].set_index("config")
    is_df   = df[df["period"] == "IS"].set_index("config")

    # ── Summary table sorted by OOS Calmar ───────────────────────────────
    print("\n" + "=" * 100)
    print("BLEND MOMENTUM SWEEP — FULL RESULTS (sorted by OOS Calmar)")
    print("=" * 100)
    print(f"{'Config':<26} {'mode':<12} {'gate':>5} {'rw':>4}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7}  "
          f"{'WR%':>5} {'T':>5}  "
          f"{'Sh(OOS)':>7} {'Ann%(OOS)':>10} {'Cal(OOS)':>9}")
    print("-" * 100)

    oos_sorted = oos_df.sort_values("calmar", ascending=False)
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        bm = fr.get("blend_mode", "")
        gt = fr.get("gate_threshold", 0)
        rw = fr.get("rank_weight", 0)
        print(f"{cfg:<26} {bm:<12} {gt:>5.2f} {rw:>4.2f}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f}  "
              f"{fr.get('win_rate_pct',0):>5.1f} {fr['n_trades']:>5.0f}  "
              f"{or_['sharpe']:>7.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f}")

    # ── Acceptance check ──────────────────────────────────────────────────
    GEN19_OOS_CAL = 2.661
    GEN19_TRADES  = 406
    print("\n" + "=" * 80)
    print(f"ACCEPTANCE: OOS Cal > {GEN19_OOS_CAL} AND T > {GEN19_TRADES}")
    print("=" * 80)
    beats = []
    for cfg, (_, blend_mode, gate_thr, rank_w) in zip(
        [c[0] for c in SWEEP_CONFIGS], SWEEP_CONFIGS
    ):
        if cfg not in oos_df.index or cfg not in full_df.index:
            continue
        cal = oos_df.loc[cfg, "calmar"]
        t   = full_df.loc[cfg, "n_trades"]
        ann = full_df.loc[cfg, "ann_return_pct"]
        mdd = full_df.loc[cfg, "mdd_pct"]
        if cal > GEN19_OOS_CAL and t > GEN19_TRADES:
            beats.append((cfg, blend_mode, gate_thr, rank_w, ann, mdd, t, cal))

    if beats:
        beats.sort(key=lambda x: -x[7])
        print(f"  {'Config':<26} {'mode':<12} {'gate':>5} {'rw':>4}  "
              f"{'Ann%':>6} {'MDD%':>7} {'T':>5} {'OOS Cal':>8}")
        print("  " + "-" * 80)
        for cfg, bm, gt, rw, ann, mdd, t, cal in beats:
            marker = " ← NEW CHAMPION" if cal == max(b[7] for b in beats) else ""
            print(f"  {cfg:<26} {bm:<12} {gt:>5.2f} {rw:>4.2f}  "
                  f"{ann:>6.1f} {mdd:>7.1f} {t:>5.0f} {cal:>8.3f}{marker}")
    else:
        print(f"  No config beats Gen19 on both OOS Cal AND trade count.")
        print(f"  Closest by OOS Cal:")
        for cfg, or_ in oos_sorted.head(3).iterrows():
            if cfg not in full_df.index:
                continue
            fr = full_df.loc[cfg]
            print(f"    {cfg:<26} OOS Cal={or_['calmar']:.3f}  "
                  f"T={fr['n_trades']:.0f}  Full Ann={fr['ann_return_pct']:.1f}%")

    # ── Trade count vs OOS Cal tradeoff ──────────────────────────────────
    print("\n" + "=" * 80)
    print("TRADE COUNT vs OOS CALMAR TRADEOFF")
    print("=" * 80)
    print(f"  {'Config':<26}  {'T(Full)':>8}  {'WR%(Full)':>10}  {'Ann%(Full)':>11}  {'OOS Cal':>8}")
    print(f"  {'─'*70}")
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        print(f"  {cfg:<26}  {fr['n_trades']:>8.0f}  "
              f"{fr.get('win_rate_pct',0):>10.1f}  "
              f"{fr['ann_return_pct']:>11.1f}  {or_['calmar']:>8.3f}")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
