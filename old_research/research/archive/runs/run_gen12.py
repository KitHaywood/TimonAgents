"""
run_gen12.py — Generation 12: Old Pacman (EWLSR) as Secondary Signal Filter
=============================================================================
Hypothesis:
    The current composite signal is 70% momentum + 20% SG_pacman + 10% mario.
    Momentum selects the universe; SG d1/d2 act as tiebreakers.

    Old Pacman (EWLSR: exponentially-weighted LSR slope on normalised prices)
    is a genuinely different estimator from SG d1:
      - SG d1 at 252d: polynomial fit to full year, all bars equal weight → slow
      - EWLSR at 10-21d: linear fit with exponential decay → fast, recent-dominant

    Hypothesis: EWLSR adds orthogonal information as a SECONDARY filter within
    the momentum-selected pool. Within that pool, all stocks already have positive
    12-month momentum. EWLSR's job is to distinguish which of those have the most
    coherent *recent* trend — still accelerating vs coasting on old momentum.

    This is NOT a standalone entry signal (tested, failed). It is a minor
    component (10-20% weight) that re-ranks within the momentum-selected pool.

Sweep design (fair and honest):
    - Baseline AP_E: composite(0.7/0.2/0.1) + AdaptivePositionRM(stop=-8%,h=+3%,trail=-6%)
    - All EWLSR configs tested as composite_ewlsr mode with ewlsr_weight=0.1 or 0.2
    - Two blend strategies:
        A) Replace SG_pacman with EWLSR: mom=0.7, sg_pac=0.1, mario=0.1, ewlsr=0.1
        B) Add EWLSR alongside: mom=0.6, sg_pac=0.2, mario=0.1, ewlsr=0.1
        C) Heavier EWLSR: mom=0.6, sg_pac=0.1, mario=0.1, ewlsr=0.2
    - EWLSR configs: window in [10, 15, 21], lambda in [0.1, 0.2, 0.3], vol_weighted [F, T]
    - Full period + IS/OOS split at 25bps
    - Accept only if OOS Calmar > AP_E baseline (0.968)

Parameter count:
    New free parameters: ewlsr_window (1), ewlsr_lambda (1)
    ewlsr_weight displaces existing weights (sum-to-1 constraint) → net 0 additional
    Total new free params: 2 (from ~6 to ~8 — still within defensible range)
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from allocator import build_allocator
from engine import BacktestEngine, PriceStore
from rm_policy import AdaptivePositionRM, CompositeRM, D2ReversalRM, RegimeFilterRM
from signals import SignalEngine, load_price_data, precompute_indicators
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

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


def _make_ap_e_rm() -> CompositeRM:
    """AP_E production RM: AdaptivePositionRM + D2Rev + Regime (shared regime_source)."""
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.08, hwm_hurdle=0.03, trail_stop=-0.06,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, sig_cfg, comm_bps, start, end):
    rm = _make_ap_e_rm()
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(
            indicator_data=indicator_data,
            mode=sig_cfg["mode"],
            momentum_lookback=252,
            momentum_skip=21,
            momentum_weight=sig_cfg["momentum_weight"],
            pacman_weight=sig_cfg["pacman_weight"],
            mario_weight=sig_cfg["mario_weight"],
            ewlsr_weight=sig_cfg.get("ewlsr_weight", 0.0),
            ewlsr_col=sig_cfg.get("ewlsr_col", "ewlsr_w15_l02"),
        ),
        rm_policy=rm,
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


def build_configs() -> dict[str, dict]:
    """
    Build all sweep configurations.

    Baseline: composite mode (no EWLSR) — AP_E signal config.
    Blend A: replace SG_pacman partially with EWLSR (mom=0.7, sg=0.1, mar=0.1, ewl=0.1)
    Blend B: add EWLSR alongside (mom=0.6, sg=0.2, mar=0.1, ewl=0.1)
    Blend C: heavier EWLSR (mom=0.6, sg=0.1, mar=0.1, ewl=0.2)

    EWLSR column naming: ewlsr_w{window}_l{int(lambda*10):02d}[_vol]
    """
    configs: dict[str, dict] = {}

    configs["Baseline_APE"] = {
        "mode": "composite",
        "momentum_weight": 0.7,
        "pacman_weight": 0.2,
        "mario_weight": 0.1,
        "label": "Baseline AP_E signal (no EWLSR)",
    }

    ewlsr_params = [
        (10, 0.1, False), (10, 0.2, False), (10, 0.3, False),
        (15, 0.1, False), (15, 0.2, False), (15, 0.3, False),
        (21, 0.1, False), (21, 0.2, False), (21, 0.3, False),
        (15, 0.1, True),  (15, 0.2, True),
        (21, 0.1, True),  (21, 0.2, True),
    ]

    for (w, lam, vol) in ewlsr_params:
        col = f"ewlsr_w{w}_l{int(lam * 10):02d}"
        if vol:
            col += "_vol"
        vol_tag = "v" if vol else ""
        tag = f"w{w}_l{int(lam*10):02d}{vol_tag}"

        # Blend A: mom=0.7, sg_pac=0.1, mario=0.1, ewlsr=0.1
        configs[f"A_{tag}"] = {
            "mode": "composite_ewlsr",
            "momentum_weight": 0.7,
            "pacman_weight": 0.1,
            "mario_weight": 0.1,
            "ewlsr_weight": 0.1,
            "ewlsr_col": col,
            "label": f"BlendA mom=0.7 sg=0.1 mar=0.1 ewl=0.1 [{col}]",
        }

        # Blend B: mom=0.6, sg_pac=0.2, mario=0.1, ewlsr=0.1
        configs[f"B_{tag}"] = {
            "mode": "composite_ewlsr",
            "momentum_weight": 0.6,
            "pacman_weight": 0.2,
            "mario_weight": 0.1,
            "ewlsr_weight": 0.1,
            "ewlsr_col": col,
            "label": f"BlendB mom=0.6 sg=0.2 mar=0.1 ewl=0.1 [{col}]",
        }

        # Blend C: mom=0.6, sg_pac=0.1, mario=0.1, ewlsr=0.2
        configs[f"C_{tag}"] = {
            "mode": "composite_ewlsr",
            "momentum_weight": 0.6,
            "pacman_weight": 0.1,
            "mario_weight": 0.1,
            "ewlsr_weight": 0.2,
            "ewlsr_col": col,
            "label": f"BlendC mom=0.6 sg=0.1 mar=0.1 ewl=0.2 [{col}]",
        }

    return configs


def main():
    print("=" * 72)
    print("TimonSignalLab — Gen 12: Old Pacman (EWLSR) as Secondary Signal Filter")
    print("=" * 72)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print("Precomputing indicators (includes EWLSR configs — takes ~60s)...")
    indicator_data = precompute_indicators(price_data, verbose=True)
    price_store = PriceStore(price_data)
    print()

    configs = build_configs()
    total = len(configs) * len(PERIODS)
    i = 0
    results = []

    print(f"Running {len(configs)} signal configs × {len(PERIODS)} periods = {total} runs")
    print("=" * 72)

    for cfg_name, sig_cfg in configs.items():
        for period_name, start, end in PERIODS:
            i += 1
            t0 = time.time()
            try:
                eng = make_engine(price_store, indicator_data, universe, sig_cfg, 25, start, end)
                res = eng.run(start, end, indicator_data)
                m = res["metrics"]
                daily = res["daily"]
                avg_pos = pd.to_numeric(daily["n_positions"]).mean()
                elapsed = time.time() - t0
                if period_name == "Full":
                    print(
                        f"[{i:3d}/{total}] {cfg_name:<22} {period_name:<5} "
                        f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                        f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                        f"WR={m.get('win_rate_pct', 0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)"
                    )
                else:
                    print(
                        f"[{i:3d}/{total}] {cfg_name:<22} {period_name:<5} "
                        f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                        f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)"
                    )
                m["config"] = cfg_name
                m["label"] = sig_cfg["label"]
                m["period"] = period_name
                m["commission_bps"] = 25
                m["avg_positions"] = round(avg_pos, 1)
                m["ewlsr_col"] = sig_cfg.get("ewlsr_col", "none")
                m["blend"] = cfg_name.split("_")[0] if "_" in cfg_name else "Baseline"
                results.append(m)
            except Exception as e:
                print(f"[{i:3d}/{total}] {cfg_name:<22} {period_name:<5} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)

    # ── Full period summary — top 20 by OOS Calmar ────────────────────────
    print()
    print("=" * 80)
    print("FULL PERIOD — TOP 20 BY CALMAR (25bps, 2006-2024)")
    print("=" * 80)
    full_df = df[df["period"] == "Full"].sort_values("calmar", ascending=False).head(20)
    print(f"{'Config':<24} {'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} "
          f"{'WinRate':>8} {'Trades':>7}")
    print("-" * 72)
    for _, r in full_df.iterrows():
        print(
            f"{r['config']:<24} {r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
            f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
            f"{r.get('win_rate_pct', 0):>8.1f} {r['n_trades']:>7.0f}"
        )

    # ── OOS summary — top 20 by OOS Calmar ───────────────────────────────
    print()
    print("=" * 80)
    print("OOS PERIOD — TOP 20 BY OOS CALMAR (25bps, 2016-2024)")
    print("=" * 80)
    oos_df = df[df["period"] == "OOS"].sort_values("calmar", ascending=False).head(20)
    print(f"{'Config':<24} {'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 65)
    for _, r in oos_df.iterrows():
        print(
            f"{r['config']:<24} {r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
            f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} {r['n_trades']:>7.0f}"
        )

    # ── Baseline comparison ───────────────────────────────────────────────
    print()
    print("=" * 80)
    print("BASELINE COMPARISON (AP_E signal, all periods)")
    print("=" * 80)
    base_df = df[df["config"] == "Baseline_APE"].sort_values("period")
    for _, r in base_df.iterrows():
        print(
            f"  {r['period']:<6} Sh={r['sharpe']:.3f} Ann={r['ann_return_pct']:.1f}% "
            f"MDD={r['mdd_pct']:.1f}% Cal={r['calmar']:.3f}"
        )

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen12_ewlsr_pacman_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")
    print(f"Total configs run: {len(configs)} × {len(PERIODS)} = {total}")


if __name__ == "__main__":
    main()
