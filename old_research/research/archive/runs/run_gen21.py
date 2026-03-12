"""
run_gen21.py — Gen 21: Rebalance Frequency Sweep (Weekly / Bi-Weekly)
=====================================================================
Motivation: Gen19 avg exposure ~15%, Gen20 ~40%. When RM stops out positions
mid-month, cash sits idle until next monthly rebalance. Weekly rebalance
refills those slots within 5 trading days, directly increasing avg exposure
and Ann%.

Sweep:
  - Gen19 config (252d gate, s04_h05_t03) at monthly / weekly
  - Gen20 config (blend gate=0.60, s04_h02_t03) at monthly / weekly

Base: Both champion configs with pb=21, 25bps commission.
Acceptance: Ann% improvement with OOS Cal >= 2.0 and MDD <= -15%.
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

MOM_THRESHOLD = 0.50

MOM_TIMESCALES = [
    (252, 21),
    (126, 21),
    (63,  5),
    (21,  2),
]
MOM_BLEND_WEIGHTS = [0.4, 0.3, 0.2, 0.1]


# ── Signal engines ──────────────────────────────────────────────────────────

class MomFilterSignalEngine(SignalEngine):
    """Gen19-style: composite_ewlsr + hard 252d momentum gate."""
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


def compute_blend_momentum(indicator_data, dt, eligible_tickers):
    """Blended cross-sectional momentum rank across 4 timescales."""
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
    """Gen20-style: full_blend gate + blend ranking."""
    def __init__(self, *args, blend_gate_threshold=0.60, blend_rank_weight=0.40, **kwargs):
        super().__init__(*args, **kwargs)
        self.blend_gate_threshold = blend_gate_threshold
        self.blend_rank_weight = blend_rank_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        blend = compute_blend_momentum(self.indicator_data, dt, eligible_tickers)
        if not blend:
            return []
        gated = [t for t in blend if blend[t] >= self.blend_gate_threshold]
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


# ── RM builders ──────────────────────────────────────────────────────────────

def _make_rm_gen19():
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.04, hwm_hurdle=0.05, trail_stop=-0.03,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def _make_rm_gen20():
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.04, hwm_hurdle=0.02, trail_stop=-0.03,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


# ── Engine builder ────────────────────────────────────────────────────────────

def make_engine(price_store, indicator_data, universe, signal_type, rebalance_freq):
    if signal_type == "gen19":
        sig_eng = MomFilterSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr",
            momentum_lookback=252, momentum_skip=21, momentum_weight=0.6,
            min_mom_threshold=MOM_THRESHOLD,
            **G17_SIG_BASE,
        )
        rm = _make_rm_gen19()
    else:  # gen20
        sig_eng = BlendMomSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr",
            momentum_lookback=252, momentum_skip=21, momentum_weight=0.6,
            blend_gate_threshold=0.60, blend_rank_weight=0.40,
            **G17_SIG_BASE,
        )
        rm = _make_rm_gen20()

    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=rm,
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=rebalance_freq,
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


# ── Sweep configs ─────────────────────────────────────────────────────────────

SWEEP_CONFIGS = [
    # (label, signal_type, rebalance_freq)
    ("gen19_monthly",  "gen19", "monthly"),
    ("gen19_weekly",   "gen19", "weekly"),
    ("gen20_monthly",  "gen20", "monthly"),
    ("gen20_weekly",   "gen20", "weekly"),
]


def main():
    total = len(SWEEP_CONFIGS) * len(PERIODS)
    print("=" * 90)
    print("TimonSignalLab — Gen 21: Rebalance Frequency Sweep")
    print(f"Configs: {len(SWEEP_CONFIGS)}  |  Total runs: {total}")
    print(f"Hypothesis: Weekly rebalance increases avg exposure → higher Ann%")
    print(f"Acceptance: Ann% improvement with OOS Cal >= 2.0 and MDD <= -15%")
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

    for cfg_label, signal_type, rebal_freq in SWEEP_CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  signal_type, rebal_freq)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                # Compute avg exposure from daily records
                daily_df = res["daily"]
                avg_exp = (daily_df["gross_exposure"] / daily_df["nav"]).mean() * 100
                avg_npos = daily_df["n_positions"].mean()

                if period_name == "Full":
                    print(f"[{run_idx:2d}/{total}] {cfg_label:<20} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"AvgExp={avg_exp:.1f}% AvgN={avg_npos:.1f} ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:2d}/{total}] {cfg_label:<20} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"AvgExp={avg_exp:.1f}% ({elapsed:.0f}s)")

                m["config"] = cfg_label
                m["period"] = period_name
                m["signal_type"] = signal_type
                m["rebalance_freq"] = rebal_freq
                m["avg_exposure_pct"] = round(avg_exp, 2)
                m["avg_n_positions"] = round(avg_npos, 2)
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:2d}/{total}] {cfg_label} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen21_rebalance_freq_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    # ── Summary table ─────────────────────────────────────────────────────
    oos_df  = df[df["period"] == "OOS"].set_index("config")
    full_df = df[df["period"] == "Full"].set_index("config")

    print("\n" + "=" * 120)
    print("REBALANCE FREQUENCY SWEEP — RESULTS (sorted by OOS Ann%)")
    print("=" * 120)
    print(f"{'Config':<22} {'Rebal':<8} "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7} "
          f"{'WR%':>5} {'T':>5} {'AvgExp%':>8} {'AvgN':>5}  "
          f"{'Sh(OOS)':>7} {'Ann%(OOS)':>10} {'Cal(OOS)':>9} {'AvgExp%(OOS)':>13}")
    print("-" * 120)

    oos_sorted = oos_df.sort_values("ann_return_pct", ascending=False)
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        print(f"{cfg:<22} {fr.get('rebalance_freq',''):<8} "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f} "
              f"{fr.get('win_rate_pct',0):>5.1f} {fr['n_trades']:>5.0f} "
              f"{fr.get('avg_exposure_pct',0):>8.1f} {fr.get('avg_n_positions',0):>5.1f}  "
              f"{or_['sharpe']:>7.3f} {or_['ann_return_pct']:>10.1f} "
              f"{or_['calmar']:>9.3f} {or_.get('avg_exposure_pct',0):>13.1f}")

    # ── Monthly vs Weekly Delta ───────────────────────────────────────────
    print("\n" + "=" * 80)
    print("MONTHLY → WEEKLY DELTA (Full Period)")
    print("=" * 80)
    for sig in ["gen19", "gen20"]:
        m_key = f"{sig}_monthly"
        w_key = f"{sig}_weekly"
        if m_key in full_df.index and w_key in full_df.index:
            fm = full_df.loc[m_key]
            fw = full_df.loc[w_key]
            om = oos_df.loc[m_key] if m_key in oos_df.index else None
            ow = oos_df.loc[w_key] if w_key in oos_df.index else None
            print(f"\n  {sig.upper()}:")
            print(f"    Full Ann%:    {fm['ann_return_pct']:.1f}% → {fw['ann_return_pct']:.1f}%  "
                  f"(Δ{fw['ann_return_pct']-fm['ann_return_pct']:+.1f}pp)")
            print(f"    Full MDD%:    {fm['mdd_pct']:.1f}% → {fw['mdd_pct']:.1f}%  "
                  f"(Δ{fw['mdd_pct']-fm['mdd_pct']:+.1f}pp)")
            print(f"    Full Cal:     {fm['calmar']:.3f} → {fw['calmar']:.3f}")
            print(f"    Trades:       {fm['n_trades']:.0f} → {fw['n_trades']:.0f}")
            print(f"    Avg Exposure:  {fm.get('avg_exposure_pct',0):.1f}% → {fw.get('avg_exposure_pct',0):.1f}%")
            print(f"    Avg N Pos:    {fm.get('avg_n_positions',0):.1f} → {fw.get('avg_n_positions',0):.1f}")
            if om is not None and ow is not None:
                print(f"    OOS Ann%:     {om['ann_return_pct']:.1f}% → {ow['ann_return_pct']:.1f}%  "
                      f"(Δ{ow['ann_return_pct']-om['ann_return_pct']:+.1f}pp)")
                print(f"    OOS Cal:      {om['calmar']:.3f} → {ow['calmar']:.3f}")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
