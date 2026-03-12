"""
run_gen25.py — Gen 25: 52-Week High Proximity Signal
======================================================
Motivation: George & Hwang (2004) showed that stocks near their 52-week high
have stronger continuation than pure momentum — a well-documented anomaly
orthogonal to price momentum.

Signal: rank(close_T-1 / max(high_252d)) blended into composite_ewlsr
as a 5-15% weight component, replacing part of the momentum weight.

Sweep:
  - high52w_weight ∈ {0.05, 0.10, 0.15, 0.20}
  - Combined with Gen19 (252d gate) and Gen20 (blend gate) configs
  - Monthly + weekly rebalance
  - Gen19 RM (s04_h05_t03) and Gen20 RM (s04_h02_t03)
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import numpy as np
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

MOM_THRESHOLD = 0.50
MOM_TIMESCALES = [(252, 21), (126, 21), (63, 5), (21, 2)]
MOM_BLEND_WEIGHTS = [0.4, 0.3, 0.2, 0.1]


# ── 52-week high proximity signal ────────────────────────────────────────

def compute_high52w_signal(indicator_data, dt, eligible_tickers, lookback=252):
    """
    Compute 52-week high proximity: close_T-1 / rolling_max(high, 252d).
    Returns {ticker: proximity} where 1.0 = at 52-week high.
    """
    result = {}
    for ticker in eligible_tickers:
        df = indicator_data.get(ticker)
        if df is None:
            continue
        idx = df.index[df["date"] <= dt]
        if len(idx) < lookback + 1:
            continue
        # Use T-1 (no look-ahead)
        row_idx = idx[-1]
        start_idx = max(0, row_idx - lookback + 1)
        highs = df.loc[start_idx:row_idx, "high"].values
        close = df.loc[row_idx, "close"]
        if np.isnan(close) or len(highs) == 0:
            continue
        max_high = np.nanmax(highs)
        if max_high <= 0:
            continue
        result[ticker] = close / max_high
    return result


# ── Signal engines ────────────────────────────────────────────────────────

class High52wSignalEngine(SignalEngine):
    """
    Gen19-style + 52-week high proximity blend.
    Replaces part of momentum weight with high52w_weight.
    """
    def __init__(self, *args, min_mom_threshold=0.0, high52w_weight=0.10, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold
        self.high52w_weight = high52w_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        # Apply momentum gate first
        if self.min_mom_threshold > 0:
            raw_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
            )
            eligible_tickers = [t for t in eligible_tickers
                                if raw_mom.get(t, -999) >= self.min_mom_threshold]

        if not eligible_tickers:
            return []

        # Compute all signal components
        mom = compute_momentum_signal(
            self.indicator_data, dt, eligible_tickers,
            lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
        )
        pac = compute_pacman_signal(self.indicator_data, dt, eligible_tickers)
        mar = compute_mario_signal(self.indicator_data, dt, eligible_tickers)
        ewl = compute_ewlsr_signal(self.indicator_data, dt, eligible_tickers, self.ewlsr_col)
        h52 = compute_high52w_signal(self.indicator_data, dt, eligible_tickers)

        mom_r = _cross_sectional_rank(mom)
        pac_r = _cross_sectional_rank(pac)
        mar_r = _cross_sectional_rank(mar)
        ewl_r = _cross_sectional_rank(ewl)
        h52_r = _cross_sectional_rank(h52)

        common = set(mom_r) & set(pac_r) & set(mar_r) & set(ewl_r) & set(h52_r)
        if not common:
            return []

        # Adjusted weights: reduce momentum by high52w_weight, add high52w
        w_m = max(self.momentum_weight - self.high52w_weight, 0.1)
        w_h = self.high52w_weight
        w_p = self.pacman_weight
        w_a = self.mario_weight
        w_e = self.ewlsr_weight
        total = w_m + w_h + w_p + w_a + w_e

        ranked = {
            t: (w_m * mom_r[t] + w_h * h52_r[t] + w_p * pac_r[t] +
                w_a * mar_r[t] + w_e * ewl_r[t]) / total
            for t in common
        }
        sorted_tickers = sorted(ranked, key=ranked.get, reverse=True)
        return [{"ticker": t, "score": ranked[t], "direction": "long"}
                for t in sorted_tickers[:top_n]]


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


class High52wBlendSignalEngine(SignalEngine):
    """
    Gen20-style (blend gate) + 52-week high proximity.
    """
    def __init__(self, *args, blend_gate_threshold=0.60, blend_rank_weight=0.40,
                 high52w_weight=0.10, **kwargs):
        super().__init__(*args, **kwargs)
        self.blend_gate_threshold = blend_gate_threshold
        self.blend_rank_weight = blend_rank_weight
        self.high52w_weight = high52w_weight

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
        h52 = compute_high52w_signal(self.indicator_data, dt, gated)

        blend_g = {t: blend[t] for t in gated}
        pac_r = _cross_sectional_rank(pac)
        mar_r = _cross_sectional_rank(mar)
        ewl_r = _cross_sectional_rank(ewl)
        h52_r = _cross_sectional_rank(h52)

        common = set(blend_g) & set(pac_r) & set(mar_r) & set(ewl_r) & set(h52_r)
        if not common:
            return []

        # Adjusted weights: reduce blend by high52w_weight, add high52w
        w_b = max(self.blend_rank_weight - self.high52w_weight, 0.1)
        w_h = self.high52w_weight
        w_p, w_m, w_e = self.pacman_weight, self.mario_weight, self.ewlsr_weight
        total = w_b + w_h + w_p + w_m + w_e

        ranked = {
            t: (w_b * blend_g[t] + w_h * h52_r[t] + w_p * pac_r[t] +
                w_m * mar_r[t] + w_e * ewl_r[t]) / total
            for t in common
        }
        sorted_tickers = sorted(ranked, key=ranked.get, reverse=True)
        return [{"ticker": t, "score": ranked[t], "direction": "long"}
                for t in sorted_tickers[:top_n]]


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


ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}


def make_engine(price_store, indicator_data, universe, signal_type, h52w, rebal, hurdle):
    if signal_type == "gen19":
        sig_eng = High52wSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr",
            momentum_lookback=252, momentum_skip=21, momentum_weight=0.6,
            min_mom_threshold=MOM_THRESHOLD,
            high52w_weight=h52w,
            **G17_SIG_BASE,
        )
    else:
        sig_eng = High52wBlendSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr",
            momentum_lookback=252, momentum_skip=21, momentum_weight=0.6,
            blend_gate_threshold=0.60, blend_rank_weight=0.40,
            high52w_weight=h52w,
            **G17_SIG_BASE,
        )

    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=_make_rm(hurdle),
        allocator=build_allocator(ALLOC),
        universe=universe,
        initial_nav=1_000_000,
        commission_bps=25,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq=rebal,
        fill_at_close=True,
        verbose=False,
        penalty_box_days=21,
    )


# ── Sweep ─────────────────────────────────────────────────────────────────

H52W_WEIGHTS = [0.00, 0.05, 0.10, 0.15, 0.20]

SWEEP_CONFIGS = []
for sig, hurdle in [("gen19", 0.05), ("gen20", 0.02)]:
    for h52w in H52W_WEIGHTS:
        for rebal in ["monthly", "weekly"]:
            label = f"{sig}_h52w{int(h52w*100):02d}_{rebal[:1]}"
            SWEEP_CONFIGS.append((label, sig, h52w, rebal, hurdle))


def main():
    total = len(SWEEP_CONFIGS) * len(PERIODS)
    print("=" * 90)
    print("TimonSignalLab — Gen 25: 52-Week High Proximity Signal")
    print(f"high52w_weights: {H52W_WEIGHTS}")
    print(f"Signal types: gen19 (252d gate) + gen20 (blend gate)")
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

    for cfg_label, sig_type, h52w, rebal, hurdle in SWEEP_CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  sig_type, h52w, rebal, hurdle)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                elapsed = time.time() - t0

                daily_df = res["daily"]
                avg_exp = (daily_df["gross_exposure"] / daily_df["nav"]).mean() * 100

                if period_name == "Full":
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<24} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} "
                          f"AvgExp={avg_exp:.0f}% ({elapsed:.0f}s)")
                else:
                    print(f"[{run_idx:3d}/{total}] {cfg_label:<24} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"Cal={m['calmar']:.3f} ({elapsed:.0f}s)")

                m["config"] = cfg_label
                m["period"] = period_name
                m["signal_type"] = sig_type
                m["high52w_weight"] = h52w
                m["rebalance_freq"] = rebal
                m["hurdle"] = hurdle
                m["avg_exposure_pct"] = round(avg_exp, 2)
                results.append(m)
            except Exception as e:
                print(f"[{run_idx:3d}/{total}] {cfg_label} {period_name} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen25_high52w_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    oos_df  = df[df["period"] == "OOS"].set_index("config")
    full_df = df[df["period"] == "Full"].set_index("config")

    print("\n" + "=" * 130)
    print("52-WEEK HIGH SIGNAL — RESULTS (sorted by OOS Ann%)")
    print("=" * 130)
    print(f"{'Config':<26} {'Sig':>5} {'H52w':>5} {'R':>2}  "
          f"{'Sh(F)':>6} {'Ann%(F)':>8} {'MDD%(F)':>8} {'Cal(F)':>7} "
          f"{'WR%':>5} {'T':>5} {'Exp%':>5}  "
          f"{'Sh(O)':>6} {'Ann%(O)':>8} {'Cal(O)':>7}")
    print("-" * 130)

    oos_sorted = oos_df.sort_values("ann_return_pct", ascending=False)
    for cfg, or_ in oos_sorted.iterrows():
        if cfg not in full_df.index:
            continue
        fr = full_df.loc[cfg]
        print(f"{cfg:<26} {fr.get('signal_type',''):>5} {fr.get('high52w_weight',0):>5.2f} "
              f"{fr.get('rebalance_freq','')[:1]:>2}  "
              f"{fr['sharpe']:>6.3f} {fr['ann_return_pct']:>8.1f} "
              f"{fr['mdd_pct']:>8.1f} {fr['calmar']:>7.3f} "
              f"{fr.get('win_rate_pct',0):>5.1f} {fr['n_trades']:>5.0f} "
              f"{fr.get('avg_exposure_pct',0):>5.0f}  "
              f"{or_['sharpe']:>6.3f} {or_['ann_return_pct']:>8.1f} "
              f"{or_['calmar']:>7.3f}")

    # ── H52w sensitivity (Gen19 weekly) ───────────────────────────────────
    print("\n" + "=" * 80)
    print("52-WEEK HIGH SENSITIVITY (Gen19, weekly)")
    print("=" * 80)
    for h52w in H52W_WEIGHTS:
        key = f"gen19_h52w{int(h52w*100):02d}_w"
        if key in oos_df.index and key in full_df.index:
            fr = full_df.loc[key]
            or_ = oos_df.loc[key]
            print(f"  h52w={h52w:.2f}  WR={fr.get('win_rate_pct',0):.1f}%  T={fr['n_trades']:.0f}  "
                  f"Full Ann={fr['ann_return_pct']:.1f}%  MDD={fr['mdd_pct']:.1f}%  "
                  f"OOS Ann={or_['ann_return_pct']:.1f}%  OOS Cal={or_['calmar']:.3f}")

    # ── H52w sensitivity (Gen20 weekly) ───────────────────────────────────
    print("\n" + "=" * 80)
    print("52-WEEK HIGH SENSITIVITY (Gen20, weekly)")
    print("=" * 80)
    for h52w in H52W_WEIGHTS:
        key = f"gen20_h52w{int(h52w*100):02d}_w"
        if key in oos_df.index and key in full_df.index:
            fr = full_df.loc[key]
            or_ = oos_df.loc[key]
            print(f"  h52w={h52w:.2f}  WR={fr.get('win_rate_pct',0):.1f}%  T={fr['n_trades']:.0f}  "
                  f"Full Ann={fr['ann_return_pct']:.1f}%  MDD={fr['mdd_pct']:.1f}%  "
                  f"OOS Ann={or_['ann_return_pct']:.1f}%  OOS Cal={or_['calmar']:.3f}")

    print(f"\nTotal runs: {run_idx}  |  Indicator precompute: {ind_time:.1f}s")


if __name__ == "__main__":
    main()
