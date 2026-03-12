"""
run_gen24.py — Gen 24: Hybrid Gen19/Gen20 Signal (Core + Fill)
===============================================================
Motivation: Gen19 has excellent alpha per dollar deployed (WR=57.6%) but low
exposure (~15%). Gen20 has lower WR (56.4%) but higher exposure (~40%).

Hybrid approach: Use Gen19's 252d hard gate for TOP positions (high quality),
then fill remaining slots with Gen20's blend-gated positions (positive
expectancy filler). This captures Gen19's selectivity while addressing the
exposure gap.

Implementation:
  1. Run Gen19 signal (composite_ewlsr + 252d gate >= threshold)
  2. Run Gen20 blend signal (blend gate >= threshold)
  3. Priority: Gen19 signals first, then fill remaining top_n slots from Gen20
  4. Duplicates removed (Gen19 takes precedence)

Sweep:
  - Gen19 gate: 0.50 (standard)
  - Gen20 fill gate: {0.40, 0.50, 0.60}
  - max_positions: {20, 25, 30}
  - Rebalance: monthly + weekly
  - RM: Gen19 (s04_h05_t03) and Gen20 (s04_h02_t03)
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

MOM_TIMESCALES = [(252, 21), (126, 21), (63, 5), (21, 2)]
MOM_BLEND_WEIGHTS = [0.4, 0.3, 0.2, 0.1]


def compute_blend_momentum(indicator_data, dt, eligible_tickers):
    all_raw = []
    for (lookback, skip), w in zip(MOM_TIMESCALES, MOM_BLEND_WEIGHTS):
        raw = compute_momentum_signal(indicator_data, dt, eligible_tickers,
                                      lookback_days=lookback, skip_days=skip)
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


class HybridSignalEngine(SignalEngine):
    """
    Core + Fill hybrid signal engine.
    Core: composite_ewlsr + 252d hard gate (Gen19 quality)
    Fill: blend-gated composite (Gen20 breadth)
    """
    def __init__(self, *args, core_mom_threshold=0.50, fill_blend_gate=0.50,
                 fill_rank_weight=0.40, **kwargs):
        super().__init__(*args, **kwargs)
        self.core_mom_threshold = core_mom_threshold
        self.fill_blend_gate = fill_blend_gate
        self.fill_rank_weight = fill_rank_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        # Phase 1: Core signals (Gen19-style 252d gate)
        all_signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))
        raw_mom = compute_momentum_signal(
            self.indicator_data, dt, eligible_tickers,
            lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
        )
        core = [s for s in all_signals
                if raw_mom.get(s["ticker"], -999) >= self.core_mom_threshold]

        # Phase 2: Fill signals (Gen20-style blend gate)
        core_tickers = {s["ticker"] for s in core}
        remaining_n = max(0, top_n - len(core))

        fill = []
        if remaining_n > 0:
            blend = compute_blend_momentum(self.indicator_data, dt, eligible_tickers)
            if blend:
                gated = [t for t in blend
                         if blend[t] >= self.fill_blend_gate and t not in core_tickers]
                if gated:
                    pac = compute_pacman_signal(self.indicator_data, dt, gated)
                    mar = compute_mario_signal(self.indicator_data, dt, gated)
                    ewl = compute_ewlsr_signal(self.indicator_data, dt, gated, self.ewlsr_col)
                    blend_g = {t: blend[t] for t in gated}
                    pac_r = _cross_sectional_rank(pac)
                    mar_r = _cross_sectional_rank(mar)
                    ewl_r = _cross_sectional_rank(ewl)
                    common = set(blend_g) & set(pac_r) & set(mar_r) & set(ewl_r)
                    w_b = self.fill_rank_weight
                    w_p, w_m, w_e = self.pacman_weight, self.mario_weight, self.ewlsr_weight
                    total_w = w_b + w_p + w_m + w_e
                    ranked = {
                        t: (w_b * blend_g[t] + w_p * pac_r[t] + w_m * mar_r[t] + w_e * ewl_r[t]) / total_w
                        for t in common
                    }
                    sorted_fill = sorted(ranked, key=ranked.get, reverse=True)
                    fill = [{"ticker": t, "score": ranked[t] * 0.9, "direction": "long"}
                            for t in sorted_fill[:remaining_n]]

        # Combine: core first, then fill
        combined = core[:top_n] + fill
        return combined[:top_n]


# ── RM ────────────────────────────────────────────────────────────────────

def _make_rm(hurdle):
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.04, hwm_hurdle=hurdle, trail_stop=-0.03,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, fill_gate, max_pos, rebal, hurdle):
    alloc = {"type": "vol_parity", "max_positions": max_pos, "target_vol_pct": 0.005,
             "normalise": True}
    return BacktestEngine(
        price_store=price_store,
        signal_engine=HybridSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr",
            momentum_lookback=252, momentum_skip=21, momentum_weight=0.6,
            core_mom_threshold=0.50,
            fill_blend_gate=fill_gate,
            fill_rank_weight=0.40,
            **G17_SIG_BASE,
        ),
        rm_policy=_make_rm(hurdle),
        allocator=build_allocator(alloc),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=max_pos,
        rebalance_freq=rebal,
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


# ── Sweep ─────────────────────────────────────────────────────────────────

FILL_GATES = [0.40, 0.50, 0.60]
MAX_POSITIONS = [20, 25, 30]
HURDLES = [0.05, 0.02]   # Gen19 hurdle + Gen20 hurdle

SWEEP_CONFIGS = []
for fg in FILL_GATES:
    for mp in MAX_POSITIONS:
        for rebal in ["monthly", "weekly"]:
            for hurdle in HURDLES:
                h_tag = f"h{int(hurdle*100):02d}"
                label = f"hyb_fg{int(fg*100)}_n{mp}_{h_tag}_{rebal[:1]}"
                SWEEP_CONFIGS.append((label, fg, mp, rebal, hurdle))


def main():
    total = len(SWEEP_CONFIGS) * len(PERIODS)
    print("=" * 90)
    print("TimonSignalLab — Gen 24: Hybrid Gen19/Gen20 Signal (Core + Fill)")
    print(f"Core: 252d gate >= 0.50  |  Fill gates: {FILL_GATES}")
    print(f"max_positions: {MAX_POSITIONS}  |  hurdles: {HURDLES}")
    print(f"Configs: {len(SWEEP_CONFIGS)}  |  Total runs: {total}")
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

    for cfg_label, fg, mp, rebal, hurdle in SWEEP_CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  fg, mp, rebal, hurdle)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                daily_df = res["daily"]
                avg_exp = (daily_df["gross_exposure"] / daily_df["nav"]).mean() * 100
                avg_npos = daily_df["n_positions"].mean()

                if period_name == "Full":
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<28} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"AvgExp={avg_exp:.0f}% N={avg_npos:.1f} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<28} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_label
                m["period"] = period_name
                m["fill_gate"] = fg
                m["max_positions"] = mp
                m["rebalance_freq"] = rebal
                m["hurdle"] = hurdle
                m["avg_exposure_pct"] = round(avg_exp, 2)
                m["avg_n_positions"] = round(avg_npos, 2)
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:3d}/{total}] {cfg_label} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen24_hybrid_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos_df  = df[df["period"] == "OOS"].set_index("config")
    full_df = df[df["period"] == "Full"].set_index("config")

    print("\n" + "=" * 140)
    print("HYBRID SIGNAL — TOP 20 BY OOS ANN% (sorted)")
    print("=" * 140)
    print(f"{'Config':<30} {'FG':>4} {'N':>3} {'H':>4} {'R':>2}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7} "
          f"{'WR%':>5} {'T':>5} {'Exp%':>5} {'NPos':>5}  "
          f"{'Sh(O)':>6} {'Ann%(O)':>8} {'Cal(O)':>7}")
    print("-" * 140)

    oos_sorted = oos_df.sort_values("ann_return_pct", ascending=False).head(20)
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        print(f"{cfg:<30} {fr.get('fill_gate',0):>4.2f} {fr.get('max_positions',0):>3.0f} "
              f"{fr.get('hurdle',0):>4.2f} {fr.get('rebalance_freq','')[:1]:>2}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f} "
              f"{fr.get('win_rate_pct',0):>5.1f} {fr['n_trades']:>5.0f} "
              f"{fr.get('avg_exposure_pct',0):>5.0f} {fr.get('avg_n_positions',0):>5.1f}  "
              f"{or_['sharpe']:>6.3f} {or_['ann_return_pct']:>8.1f} "
              f"{or_['calmar']:>7.3f}")

    # ── Top 10 by OOS Calmar ─────────────────────────────────────────────
    print("\n" + "=" * 100)
    print("HYBRID SIGNAL — TOP 10 BY OOS CALMAR")
    print("=" * 100)
    oos_cal_sorted = oos_df.sort_values("calmar", ascending=False).head(10)
    for cfg, or_ in oos_cal_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        print(f"  {cfg:<30} OOS Cal={or_['calmar']:.3f}  OOS Ann={or_['ann_return_pct']:.1f}%  "
              f"Full Ann={fr['ann_return_pct']:.1f}%  MDD={fr['mdd_pct']:.1f}%  "
              f"T={fr['n_trades']:.0f}  Exp={fr.get('avg_exposure_pct',0):.0f}%")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
