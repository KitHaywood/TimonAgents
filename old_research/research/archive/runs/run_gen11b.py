"""
run_gen11b.py — Generation 11b: AdaptivePositionRM Tight-Stop Sweep
=====================================================================
Finding from Gen 11a:
    AP configs with stop=-15% had WORSE MDD than Baseline_X (trail=-6%).
    Root cause: stop=-15% is wider than trail=-6%, so the stop never fires
    before the trail would — it only catches gap events that jump past -6%
    from HWM in a single day, which are rare. The stop was redundant.

Hypothesis:
    For flat stop and trail to be genuinely complementary, the stop must be
    TIGHTER than the trail in absolute terms. This way:
      - Trail fires on normal reversals from HWM (position worked, then reversed)
      - Stop fires on gap events / positions that never develop (entry-to-now loss)
    With stop=-8% and trail=-6%, the stop fires at -8% from entry while the
    trail fires at -6% from HWM. These are different scenarios:
      - Position goes +10% then drops -6% from HWM → trail fires at +4% net
      - Position gaps down -8% from entry → stop fires at -8% net (no HWM)

Configs:
    Baseline_X:  trail=-6% only (Gen 10 winner, Calmar 0.727)
    AP_E:        stop=-8%,  hurdle=+3%, trail=-6%   (stop < trail, tight)
    AP_F:        stop=-10%, hurdle=+3%, trail=-6%   (stop < trail, moderate)
    AP_G:        stop=-8%,  hurdle=+2%, trail=-6%   (lower hurdle)
    AP_H:        stop=-8%,  hurdle=+3%, trail=-8%   (wider trail, stop still tighter)
    AP_I:        stop=-10%, hurdle=+3%, trail=-8%   (both moderate)
    AP_J:        stop=-8%,  hurdle=+5%, trail=-6%   (higher hurdle = more upside room before trail)
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import (
    AdaptivePositionRM,
    CompositeRM,
    D2ReversalRM,
    RegimeFilterRM,
    build_rm_policy,
)
from signals import SignalEngine, load_price_data, precompute_indicators
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

SIG = {
    "mode": "composite",
    "momentum_lookback": 252,
    "momentum_skip": 21,
    "momentum_weight": 0.7,
    "pacman_weight": 0.2,
    "mario_weight": 0.1,
}

ALLOC = {
    "type": "vol_parity",
    "max_positions": 20,
    "target_vol_pct": 0.005,
    "normalise": True,
}

PERIODS = [
    ("Full", "2006-01-01", "2024-12-31"),
    ("IS",   "2006-01-01", "2015-12-31"),
    ("OOS",  "2016-01-01", "2024-12-31"),
]


def _make_regime() -> RegimeFilterRM:
    return RegimeFilterRM(
        spy_ma_window=200,
        vol_threshold=0.30,
        dd_exit_threshold=-0.25,
        force_exit=False,
        size_mult_degraded=0.5,
        size_mult_bad=0.0,
    )


def _make_d2() -> D2ReversalRM:
    return D2ReversalRM(er_threshold=0.4, min_hold_days=3)


def build_baseline_rm(trail_pct: float) -> CompositeRM:
    return CompositeRM([
        build_rm_policy({"type": "flat", "trail_stop": -trail_pct, "min_hold_days": 5}),
        _make_d2(),
        _make_regime(),
    ])


def build_adaptive_rm(
    stop_loss: float,
    hwm_hurdle: float,
    trail_stop: float,
) -> CompositeRM:
    regime = _make_regime()
    adaptive = AdaptivePositionRM(
        stop_loss=stop_loss,
        hwm_hurdle=hwm_hurdle,
        trail_stop=trail_stop,
        min_hold_days=3,
        regime_source=regime,
        regime_tighten_degraded=0.15,
        regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, _make_d2(), regime])


CONFIGS = {
    "Baseline_X": (build_baseline_rm(0.06), "Trail(-6%) only [Gen10 X]"),
    "AP_E":       (build_adaptive_rm(-0.08, 0.03, -0.06), "Stop(-8%)+Hurdle(+3%)+Trail(-6%)"),
    "AP_F":       (build_adaptive_rm(-0.10, 0.03, -0.06), "Stop(-10%)+Hurdle(+3%)+Trail(-6%)"),
    "AP_G":       (build_adaptive_rm(-0.08, 0.02, -0.06), "Stop(-8%)+Hurdle(+2%)+Trail(-6%)"),
    "AP_H":       (build_adaptive_rm(-0.08, 0.03, -0.08), "Stop(-8%)+Hurdle(+3%)+Trail(-8%)"),
    "AP_I":       (build_adaptive_rm(-0.10, 0.03, -0.08), "Stop(-10%)+Hurdle(+3%)+Trail(-8%)"),
    "AP_J":       (build_adaptive_rm(-0.08, 0.05, -0.06), "Stop(-8%)+Hurdle(+5%)+Trail(-6%)"),
}


def make_engine(price_store, indicator_data, universe, rm_policy, comm_bps, start, end):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(
            indicator_data=indicator_data,
            mode=SIG["mode"],
            momentum_lookback=SIG["momentum_lookback"],
            momentum_skip=SIG["momentum_skip"],
            momentum_weight=SIG["momentum_weight"],
            pacman_weight=SIG["pacman_weight"],
            mario_weight=SIG["mario_weight"],
        ),
        rm_policy=rm_policy,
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


def main():
    print("=" * 72)
    print("TimonSignalLab — Gen 11b: AdaptivePositionRM Tight-Stop Sweep")
    print("=" * 72)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print("Precomputing indicators...")
    indicator_data = precompute_indicators(price_data, verbose=False)
    price_store = PriceStore(price_data)
    print()

    results = []
    total = len(CONFIGS) * len(PERIODS)
    i = 0

    for cfg_name, (rm_policy, rm_label) in CONFIGS.items():
        for period_name, start, end in PERIODS:
            i += 1
            print(f"[{i:2d}/{total}] [{cfg_name}] {period_name}  |  {rm_label}")
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, rm_policy, 25, start, end)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                daily = res["daily"]
                avg_pos = pd.to_numeric(daily["n_positions"]).mean()
                print(
                    f"       Sharpe={m['sharpe']:.3f}  Ann={m['ann_return_pct']:.1f}%  "
                    f"MDD={m['mdd_pct']:.1f}%  Calmar={m['calmar']:.3f}  "
                    f"WinRate={m.get('win_rate_pct', 0):.1f}%  "
                    f"Trades={m['n_trades']}  Hold={m['avg_hold_days']:.0f}d  ({time.time()-t0:.1f}s)"
                )
                m["label"] = f"[{cfg_name}] {period_name}"
                m["config"] = cfg_name
                m["rm_label"] = rm_label
                m["commission_bps"] = 25
                m["period"] = period_name
                m["avg_positions"] = round(avg_pos, 1)
                results.append(m)
            except Exception as e:
                print(f"       ERROR: {e}")
                import traceback; traceback.print_exc()
        print()

    df = pd.DataFrame(results)

    print()
    print("=" * 80)
    print("FULL PERIOD SUMMARY (25bps, 2006-2024) — sorted by Calmar")
    print("=" * 80)
    full_df = df[df["period"] == "Full"].sort_values("calmar", ascending=False)
    print(f"{'Config':<12} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'WinRate':>8} {'Trades':>7} {'Hold':>6}")
    print("-" * 72)
    for _, r in full_df.iterrows():
        print(
            f"{r['config']:<12} {r['sharpe']:>7.3f} {r['ann_return_pct']:>7.1f} "
            f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
            f"{r.get('win_rate_pct', 0):>8.1f} {r['n_trades']:>7.0f} "
            f"{r['avg_hold_days']:>5.0f}d"
        )

    print()
    print("=" * 80)
    print("IS / OOS SPLIT (25bps)")
    print("=" * 80)
    split_df = df[df["period"] != "Full"].sort_values(["config", "period"])
    print(f"{'Config':<12} {'Period':<6} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 62)
    for _, r in split_df.iterrows():
        print(
            f"{r['config']:<12} {r['period']:<6} "
            f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>7.1f} "
            f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
            f"{r['n_trades']:>7.0f}"
        )

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen11b_tight_stop_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")


if __name__ == "__main__":
    main()
