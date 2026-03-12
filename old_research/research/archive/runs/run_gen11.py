"""
run_gen11.py — Generation 11: AdaptivePositionRM (4-layer Stop/Hurdle/Trail/Regime)
=====================================================================================
Hypothesis:
    The Gen 9/10 production configs use only a trailing stop from HWM (Layer 3).
    Two gaps exist:
      - No flat stop: a position can gap down -20% on day 2 with no protection
        until the trail fires (which requires HWM to be established first).
      - No hurdle: the trail can fire on early noise before the position has
        developed any meaningful gain, causing premature exits.

    AdaptivePositionRM adds all four layers:
      Layer 1 — Flat stop:    exit if pnl < stop_loss from entry (gap/shock protection)
      Layer 2 — HWM hurdle:  trail is DISARMED until HWM reaches +hwm_hurdle above entry
      Layer 3 — Trail:       exit if price falls |trail_stop| from HWM (once armed)
      Layer 4 — Regime:      all thresholds tighten in degraded/bad regime

    The regime_source is a shared RegimeFilterRM instance injected into
    AdaptivePositionRM so it reads live regime state without a separate exit policy.
    RegimeFilterRM still gates new entries (size_mult_bad=0.0); AdaptivePositionRM
    tightens existing position stops in bad regime.

Configs tested:
    Baseline X:  Gen 10 Config X (trail -6%, no stop, no hurdle)
    Baseline Y:  Gen 10 Config Y (trail -8%, no stop, no hurdle)
    AP_A:        stop=-15%, hurdle=+3%, trail=-8%   (conservative, near Config Y)
    AP_B:        stop=-15%, hurdle=+3%, trail=-6%   (tighter trail, near Config X)
    AP_C:        stop=-12%, hurdle=+2%, trail=-8%   (tighter stop, lower hurdle)
    AP_D:        stop=-15%, hurdle=+5%, trail=-8%   (higher hurdle = more upside room)

All configs also include D2ReversalRM and RegimeFilterRM (entry gate only).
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
    """Shared regime filter: gates entries, provides regime state to AdaptivePositionRM."""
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
    """Gen 10 baseline: trail-only FlatRM + D2Rev + Regime (no stop, no hurdle)."""
    return CompositeRM([
        build_rm_policy({"type": "flat", "trail_stop": -trail_pct, "min_hold_days": 5}),
        _make_d2(),
        _make_regime(),
    ])


def build_adaptive_rm(
    stop_loss: float,
    hwm_hurdle: float,
    trail_stop: float,
    regime_tighten_degraded: float = 0.15,
    regime_tighten_bad: float = 0.25,
) -> CompositeRM:
    """
    Four-layer AdaptivePositionRM wired with a shared RegimeFilterRM.

    The same RegimeFilterRM instance is passed as regime_source to
    AdaptivePositionRM so that threshold tightening reads live regime state,
    AND is included in the CompositeRM stack so it gates new entries.
    """
    regime = _make_regime()
    adaptive = AdaptivePositionRM(
        stop_loss=stop_loss,
        hwm_hurdle=hwm_hurdle,
        trail_stop=trail_stop,
        min_hold_days=3,
        regime_source=regime,
        regime_tighten_degraded=regime_tighten_degraded,
        regime_tighten_bad=regime_tighten_bad,
    )
    return CompositeRM([adaptive, _make_d2(), regime])


CONFIGS = {
    "Baseline_X":  (build_baseline_rm(0.06), "Trail(-6%) [Gen10 X]"),
    "Baseline_Y":  (build_baseline_rm(0.08), "Trail(-8%) [Gen10 Y]"),
    "AP_A":        (build_adaptive_rm(-0.15, 0.03, -0.08), "Stop(-15%)+Hurdle(+3%)+Trail(-8%)"),
    "AP_B":        (build_adaptive_rm(-0.15, 0.03, -0.06), "Stop(-15%)+Hurdle(+3%)+Trail(-6%)"),
    "AP_C":        (build_adaptive_rm(-0.12, 0.02, -0.08), "Stop(-12%)+Hurdle(+2%)+Trail(-8%)"),
    "AP_D":        (build_adaptive_rm(-0.15, 0.05, -0.08), "Stop(-15%)+Hurdle(+5%)+Trail(-8%)"),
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
        commission_bps=comm_bps,
        min_hold_days=3,
        top_n_signals=20,
        rebalance_freq="monthly",
        fill_at_close=True,
        verbose=False,
    )


def main():
    print("=" * 72)
    print("TimonSignalLab — Gen 11: AdaptivePositionRM (Stop + Hurdle + Trail + Regime)")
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

    print("=" * 72)
    print("IS/OOS Split + Full Period (25bps)")
    print("=" * 72)

    for cfg_name, (rm_policy, rm_label) in CONFIGS.items():
        for period_name, start, end in PERIODS:
            i += 1
            label = f"[{cfg_name}] {period_name}"
            print(f"[{i:2d}/{total}] {label}  |  {rm_label}")
            t0 = time.time()
            try:
                eng = make_engine(
                    price_store, indicator_data, universe,
                    rm_policy, 25, start, end,
                )
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                daily = res["daily"]
                avg_pos = pd.to_numeric(daily["n_positions"]).mean()
                print(
                    f"       Sharpe={m['sharpe']:.3f}  Ann={m['ann_return_pct']:.1f}%  "
                    f"MDD={m['mdd_pct']:.1f}%  Calmar={m['calmar']:.3f}  "
                    f"WinRate={m.get('win_rate_pct', 0):.1f}%  "
                    f"Trades={m['n_trades']}  Hold={m['avg_hold_days']:.0f}d  "
                    f"AvgPos={avg_pos:.1f}  ({time.time()-t0:.1f}s)"
                )
                m["label"] = label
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
    print("FULL PERIOD SUMMARY (25bps, 2006-2024)")
    print("=" * 80)
    full_df = df[df["period"] == "Full"].sort_values("calmar", ascending=False)
    print(f"{'Config':<14} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} "
          f"{'WinRate':>8} {'Trades':>7} {'Hold':>6} {'AvgPos':>7}")
    print("-" * 80)
    for _, r in full_df.iterrows():
        print(
            f"{r['config']:<14} {r['sharpe']:>7.3f} {r['ann_return_pct']:>7.1f} "
            f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
            f"{r.get('win_rate_pct', 0):>8.1f} {r['n_trades']:>7.0f} "
            f"{r['avg_hold_days']:>5.0f}d {r['avg_positions']:>7.1f}"
        )

    print()
    print("=" * 80)
    print("IS / OOS SPLIT (25bps)")
    print("=" * 80)
    split_df = df[df["period"] != "Full"].sort_values(["config", "period"])
    print(f"{'Config':<14} {'Period':<6} {'Sharpe':>7} {'Ann%':>7} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 65)
    for _, r in split_df.iterrows():
        print(
            f"{r['config']:<14} {r['period']:<6} "
            f"{r['sharpe']:>7.3f} {r['ann_return_pct']:>7.1f} "
            f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
            f"{r['n_trades']:>7.0f}"
        )

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen11_adaptive_rm_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")


if __name__ == "__main__":
    main()
