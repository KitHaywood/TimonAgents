"""
run_gen26.py — Gen 26: Downside Parity + Gen25×Gen23 Stack
===========================================================
Two independent experiments:

A) Downside Parity allocator:
   Replace VolParity(vol_20d) with DownsideParity(downside_vol_20d).
eekly) and Gen20w (blend weekly).
   Hypothesis: momentum stocks have asymmetric vol (more upside) — DP
   should give them MORE weight, improving Ann% without proportional MDD.

B) Gen25×Gen23 stack (52-week high proximity on Gen23):
   Gen25 showed h52w=0.10 adds ~1pp Ann% to Gen20.
   Now test on Gen23 champion: mom>=0.45 gate + h52w=0.10 blend + weekly.

Acceptance: OOS Cal >= 3.403 (Gen23 baseline) or Ann% improvement > 1pp
            with Cal >= 3.0.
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

ALLOC_VP = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}
ALLOC_DP = {"type": "downside_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}

PERIODS = [
    ("Full", "2006-01-01", "2024-12-31"),
    ("IS",   "2006-01-01", "2015-12-31"),
    ("OOS",  "2016-01-01", "2024-12-31"),
]

G17_BASE = dict(pacman_weight=0.2, mario_weight=0.1,
                ewlsr_weight=0.1, ewlsr_col="ewlsr_w10_l01")

MOM_TS = [(252, 21), (126, 21), (63, 5), (21, 2)]
MOM_W  = [0.4, 0.3, 0.2, 0.1]


# ── Signal engines ────────────────────────────────────────────────────────

class MomFilterSignalEngine(SignalEngine):
    def __init__(self, *args, min_mom_threshold=0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold

    def get_signals(self, dt, eligible_tickers, top_n=20):
        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))
        if self.min_mom_threshold <= 0.0:
            return signals[:top_n]
        raw_mom = compute_momentum_signal(
            self.indicator_data, dt, eligible_tickers,
            lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
        )
        filtered = [s for s in signals if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]
        return filtered[:top_n]


def compute_high52w_signal(indicator_data, dt, eligible_tickers, lookback=252):
    result = {}
    for ticker in eligible_tickers:
        df = indicator_data.get(ticker)
        if df is None:
            continue
        idx = df.index[df["date"] <= dt]
        if len(idx) < lookback + 1:
            continue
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


class MomH52wSignalEngine(SignalEngine):
    """Gen23 + 52-week high proximity blend (h52w_weight stolen from momentum)."""
    def __init__(self, *args, min_mom_threshold=0.0, high52w_weight=0.10, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold
        self.high52w_weight = high52w_weight

    def get_signals(self, dt, eligible_tickers, top_n=20):
        if self.min_mom_threshold > 0:
            raw_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
            )
            eligible_tickers = [t for t in eligible_tickers
                                if raw_mom.get(t, -999) >= self.min_mom_threshold]
        if not eligible_tickers:
            return []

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
        signals = []
        for t in sorted_tickers[:top_n]:
            df = self.indicator_data.get(t)
            indicators = self._get_latest_indicators(df, dt)
            conviction = self._compute_conviction(indicators, ranked[t])
            signals.append({"ticker": t, "score": ranked[t], "direction": "long",
                            "conviction": conviction, "indicators": indicators})
        return signals


def _blend_mom(indicator_data, dt, eligible):
    all_raw = [(compute_momentum_signal(indicator_data, dt, eligible,
                                        lookback_days=lb, skip_days=sk), w)
               for (lb, sk), w in zip(MOM_TS, MOM_W)]
    common = set(all_raw[0][0].keys())
    for raw, _ in all_raw[1:]:
        common &= set(raw.keys())
    if not common:
        return {}
    ec = [t for t in eligible if t in common]
    blend = {}
    for raw, w in all_raw:
        ranked = _cross_sectional_rank({t: raw[t] for t in ec})
        for t, r in ranked.items():
            blend[t] = blend.get(t, 0.0) + w * r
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
        blend = _blend_mom(self.indicator_data, dt, eligible_tickers)
        if not blend:
            return []
        gated = [t for t in blend if blend[t] >= self.blend_gate_threshold]
        if not gated:
            return []
        pac = compute_pacman_signal(self.indicator_data, dt, gated)
        mar = compute_mario_signal(self.indicator_data, dt, gated)
        ewl = compute_ewlsr_signal(self.indicator_data, dt, gated, self.ewlsr_col)
        bg = {t: blend[t] for t in gated}
        pr = _cross_sectional_rank(pac)
        mr = _cross_sectional_rank(mar)
        er = _cross_sectional_rank(ewl)
        common = set(bg) & set(pr) & set(mr) & set(er)
        wb = self.blend_rank_weight
        wp, wm, we = self.pacman_weight, self.mario_weight, self.ewlsr_weight
        tot = wb + wp + wm + we
        ranked = {t: (wb*bg[t] + wp*pr[t] + wm*mr[t] + we*er[t]) / tot for t in common}
        st = sorted(ranked, key=ranked.get, reverse=True)
        signals = []
        for t in st[:top_n]:
            df = self.indicator_data.get(t)
            indicators = self._get_latest_indicators(df, dt)
            conviction = self._compute_conviction(indicators, ranked[t])
            signals.append({"ticker": t, "score": ranked[t], "direction": "long",
                            "conviction": conviction, "indicators": indicators})
        return signals


# ── RM ────────────────────────────────────────────────────────────────────

def _make_rm(stop, hurdle, trail):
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


# ── Config definitions ────────────────────────────────────────────────────

CONFIGS = [
    # Experiment A: Downside Parity
    ("gen23_volparity",  "mom_gate", 0.45, None, ALLOC_VP, "weekly", -0.04, 0.05, -0.03),
    ("gen23_dsparity",   "mom_gate", 0.45, None, ALLOC_DP, "weekly", -0.04, 0.05, -0.03),
    ("gen20w_volparity", "blend",    None, None, ALLOC_VP, "weekly", -0.04, 0.02, -0.03),
    ("gen20w_dsparity",  "blend",    None, None, ALLOC_DP, "weekly", -0.04, 0.02, -0.03),
    # Experiment B: Gen25×Gen23 stack (h52w=0.10 on Gen23 champion)
    ("gen23_h52w010",    "mom_h52w", 0.45, 0.10, ALLOC_VP, "weekly", -0.04, 0.05, -0.03),
    # Experiment A+B combined: DP + h52w on Gen23
    ("gen23_dp_h52w",    "mom_h52w", 0.45, 0.10, ALLOC_DP, "weekly", -0.04, 0.05, -0.03),
]


def make_engine(price_store, indicator_data, universe, sig_type, mom_thr, h52w, alloc_cfg,
                rebal, stop, hurdle, trail):
    if sig_type == "mom_gate":
        sig_eng = MomFilterSignalEngine(
            indicator_data=indicator_data, min_mom_threshold=mom_thr,
            mode="composite_ewlsr", momentum_lookback=252, momentum_skip=21,
            momentum_weight=0.6, **G17_BASE,
        )
    elif sig_type == "blend":
        sig_eng = BlendMomSignalEngine(
            indicator_data=indicator_data,
            mode="composite_ewlsr", momentum_lookback=252, momentum_skip=21,
            momentum_weight=0.6, blend_gate_threshold=0.60, blend_rank_weight=0.40,
            **G17_BASE,
        )
    elif sig_type == "mom_h52w":
        sig_eng = MomH52wSignalEngine(
            indicator_data=indicator_data, min_mom_threshold=mom_thr,
            high52w_weight=h52w,
            mode="composite_ewlsr", momentum_lookback=252, momentum_skip=21,
            momentum_weight=0.6, **G17_BASE,
        )
    else:
        raise ValueError(f"Unknown signal type: {sig_type}")

    return BacktestEngine(
        price_store=price_store,
        signal_engine=sig_eng,
        rm_policy=_make_rm(stop, hurdle, trail),
        allocator=build_allocator(alloc_cfg),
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


def main():
    total = len(CONFIGS) * len(PERIODS)
    print("=" * 90)
    print("TimonSignalLab — Gen 26: Downside Parity + Gen25×Gen23 Stack")
    print(f"Configs: {len(CONFIGS)}  |  Total runs: {total}")
    print("=" * 90)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print(f"Loaded {len(price_data)} tickers")

    print("Precomputing indicators...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=False)
    print(f"Precompute done: {time.time()-t0:.1f}s")

    price_store = PriceStore(price_data)
    run_idx = 0
    results = []

    for cfg_label, sig_type, mom_thr, h52w, alloc_cfg, rebal, stop, hurdle, trail in CONFIGS:
        for period_name, start, end in PERIODS:
            run_idx += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe,
                                  sig_type, mom_thr, h52w, alloc_cfg,
                                  rebal, stop, hurdle, trail)
                result = eng.run(start, end, indicator_data)
                m = result["metrics"]
                elapsed = time.time() - t0
                row = {
                    "config": cfg_label, "period": period_name,
                    "sharpe": m["sharpe"], "ann_return_pct": m["ann_return_pct"],
                    "mdd_pct": m["mdd_pct"], "calmar": m["calmar"],
                    "win_rate_pct": m["win_rate_pct"], "n_trades": m["n_trades"],
                    "avg_exposure_pct": m["avg_exposure_pct"],
                }
                results.append(row)
                print(f"[{run_idx:3d}/{total}] {cfg_label:24s} {period_name:5s}  "
                      f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                      f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                      f"WR={m['win_rate_pct']:.1f}% T={m['n_trades']} "
                      f"AvgExp={m['avg_exposure_pct']:.0f}% ({elapsed:.0f}s)")
            except Exception as e:
                print(f"[{run_idx:3d}/{total}] {cfg_label:24s} {period_name:5s}  ERROR: {e}")

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS_DIR / f"gen26_dp_h52w_{ts}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved: {csv_path}")

    # Print summary
    print("\n" + "=" * 90)
    print("SUMMARY — Gen 26 Results (sorted by OOS Calmar)")
    print("=" * 90)
    oos = df[df["period"] == "OOS"].sort_values("calmar", ascending=False)
    for _, row in oos.iterrows():
        print(f"  {row['config']:24s}  Ann={row['ann_return_pct']:.1f}%  "
              f"Cal={row['calmar']:.3f}  Sh={row['sharpe']:.3f}")

    # Downside Parity comparison
    print("\n" + "=" * 90)
    print("DOWNSIDE PARITY vs VOL PARITY (OOS)")
    print("=" * 90)
    for base in ["gen23", "gen20w"]:
        vp = oos[oos["config"] == f"{base}_volparity"]
        dp = oos[oos["config"] == f"{base}_dsparity"]
        if len(vp) > 0 and len(dp) > 0:
            vp_r, dp_r = vp.iloc[0], dp.iloc[0]
            print(f"\n  {base.upper()}:")
            print(f"    VolParity:     Ann={vp_r['ann_return_pct']:.1f}%  Cal={vp_r['calmar']:.3f}")
            print(f"    DownsideParity: Ann={dp_r['ann_return_pct']:.1f}%  Cal={dp_r['calmar']:.3f}")
            print(f"    Delta:         Ann={dp_r['ann_return_pct']-vp_r['ann_return_pct']:+.1f}pp  "
                  f"Cal={dp_r['calmar']-vp_r['calmar']:+.3f}")


if __name__ == "__main__":
    main()
