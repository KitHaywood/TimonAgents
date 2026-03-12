"""
run_gen13b.py — True Pacman MS sweep (Gen 13b): CORRECTED hourly conversion
=============================================================================
Correction: original config uses 24h/day (not 8h/day):
  inner windows: 800-1600h / 24 = 33-67d
  outer window:  500h / 24 ≈ 21d

Tests corrected Pacman MS (inner 33-67d, outer 21d) vs Gen12_B baseline.
Acceptance criterion: OOS Calmar > Gen12_B baseline (~0.999).
If no config beats baseline, Gen12_B (EWLSR w10) remains production champion.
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

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}
PERIODS = [
    ("Full", "2006-01-01", "2024-12-31"),
    ("IS",   "2006-01-01", "2015-12-31"),
    ("OOS",  "2016-01-01", "2024-12-31"),
]


def _make_ap_e_rm():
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
            momentum_weight=sig_cfg.get("momentum_weight", 0.6),
            pacman_weight=sig_cfg.get("pacman_weight", 0.2),
            mario_weight=sig_cfg.get("mario_weight", 0.1),
            ewlsr_weight=sig_cfg.get("ewlsr_weight", 0.0),
            ewlsr_col=sig_cfg.get("ewlsr_col", "ewlsr_w10_l01"),
            pacman_ms_weight=sig_cfg.get("pacman_ms_weight", 0.0),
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


def build_configs():
    c = {}
    # Baselines
    c["Baseline_APE"] = {
        "mode": "composite", "momentum_weight": 0.7, "pacman_weight": 0.2,
        "mario_weight": 0.1, "label": "Gen11 AP_E baseline",
    }
    c["Baseline_G12B"] = {
        "mode": "composite_ewlsr", "momentum_weight": 0.6, "pacman_weight": 0.2,
        "mario_weight": 0.1, "ewlsr_weight": 0.1, "ewlsr_col": "ewlsr_w10_l01",
        "label": "Gen12_B baseline (EWLSR w10 l01)",
    }
    # Corrected Pacman MS: inner 33-67d, outer 21d
    # Blend A: replace SG_pacman with corrected Pacman MS
    for w_pms in [0.1, 0.2, 0.3]:
        w_mom = round(1.0 - w_pms - 0.1, 1)
        c[f"A_pms{int(w_pms*10)}"] = {
            "mode": "composite_pacman_ms", "momentum_weight": w_mom,
            "pacman_ms_weight": w_pms, "mario_weight": 0.1,
            "label": f"A mom={w_mom} pms={w_pms} mar=0.1 [33-67d/21d]",
        }
    # Blend B: four-way with EWLSR
    for w_pms in [0.1, 0.2]:
        w_ewl = 0.1
        w_mom = round(0.8 - w_pms - w_ewl, 1)
        if w_mom < 0.3:
            continue
        c[f"B_pms{int(w_pms*10)}_ewl1"] = {
            "mode": "composite_pacman_ms", "momentum_weight": w_mom,
            "pacman_ms_weight": w_pms, "mario_weight": 0.1,
            "ewlsr_weight": w_ewl, "ewlsr_col": "ewlsr_w10_l01",
            "label": f"B mom={w_mom} pms={w_pms} mar=0.1 ewl=0.1 [33-67d/21d]",
        }
    # Blend C: heavy Pacman MS
    c["C_pms_heavy"] = {
        "mode": "composite_pacman_ms", "momentum_weight": 0.4,
        "pacman_ms_weight": 0.5, "mario_weight": 0.1,
        "label": "C pms=0.5 mom=0.4 mar=0.1 [33-67d/21d]",
    }
    return c


def main():
    print("=" * 72)
    print("TimonSignalLab — Gen 13b: Corrected Pacman MS (33-67d inner, 21d outer)")
    print("Conversion: 24h/day  |  inner 800-1600h=33-67d  |  outer 500h=21d")
    print("=" * 72)

    universe = Universe()
    all_tickers = universe.all_tickers_ever()
    print("Loading price data...")
    price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
    print(f"Loaded {len(price_data)} tickers")
    print("Precomputing indicators (pacman_ms now uses inner=[33,40,50,60,67], outer=21)...")
    t0 = time.time()
    indicator_data = precompute_indicators(price_data, verbose=True)
    print(f"Precompute done: {time.time()-t0:.1f}s")

    sample = next(iter(indicator_data.values()))
    if "pacman_ms" not in sample.columns:
        print("ERROR: pacman_ms column missing — aborting"); return
    n_valid = sample["pacman_ms"].notna().sum()
    first_valid = sample["pacman_ms"].first_valid_index()
    print(f"pacman_ms: {n_valid}/{len(sample)} valid bars, first valid: {first_valid}")

    price_store = PriceStore(price_data)
    configs = build_configs()
    total = len(configs) * len(PERIODS)
    i = 0
    results = []

    print(f"\nRunning {len(configs)} configs x {len(PERIODS)} periods = {total} runs")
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
                    print(f"[{i:3d}/{total}] {cfg_name:<26} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
                          f"WR={m.get('win_rate_pct',0):.1f}% T={m['n_trades']} ({elapsed:.0f}s)")
                else:
                    print(f"[{i:3d}/{total}] {cfg_name:<26} {period_name:<5} "
                          f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
                          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} ({elapsed:.0f}s)")
                m["config"] = cfg_name
                m["label"] = sig_cfg["label"]
                m["period"] = period_name
                m["commission_bps"] = 25
                m["avg_positions"] = round(avg_pos, 1)
                m["pacman_ms_weight"] = sig_cfg.get("pacman_ms_weight", 0.0)
                results.append(m)
            except Exception as e:
                print(f"[{i:3d}/{total}] {cfg_name:<26} {period_name:<5} ERROR: {e}")
                import traceback; traceback.print_exc()

    df = pd.DataFrame(results)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"gen13b_pacman_ms_corrected_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"\nSaved: {out_path.relative_to(HERE)}")

    print("\n" + "=" * 80)
    print("FULL PERIOD — BY CALMAR (25bps, 2006-2024)")
    print("=" * 80)
    full_df = df[df["period"] == "Full"].sort_values("calmar", ascending=False)
    print(f"{'Config':<28} {'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'WR%':>7} {'Trades':>7}")
    print("-" * 72)
    for _, r in full_df.iterrows():
        print(f"{r['config']:<28} {r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} "
              f"{r.get('win_rate_pct',0):>7.1f} {r['n_trades']:>7.0f}")

    print("\n" + "=" * 80)
    print("OOS PERIOD — BY OOS CALMAR (25bps, 2016-2024)")
    print("=" * 80)
    oos_df = df[df["period"] == "OOS"].sort_values("calmar", ascending=False)
    print(f"{'Config':<28} {'Sharpe':>7} {'Ann%':>6} {'MDD%':>7} {'Calmar':>7} {'Trades':>7}")
    print("-" * 68)
    for _, r in oos_df.iterrows():
        print(f"{r['config']:<28} {r['sharpe']:>7.3f} {r['ann_return_pct']:>6.1f} "
              f"{r['mdd_pct']:>7.1f} {r['calmar']:>7.3f} {r['n_trades']:>7.0f}")

    print("\n" + "=" * 80)
    print("VERDICT vs Gen12_B baseline (OOS Calmar ~0.999)")
    print("=" * 80)
    g12b_oos = df[(df["config"] == "Baseline_G12B") & (df["period"] == "OOS")]
    baseline_cal = g12b_oos["calmar"].values[0] if not g12b_oos.empty else 0.999
    winners = oos_df[oos_df["calmar"] > baseline_cal]
    if winners.empty:
        print(f"  NO configs beat Gen12_B OOS Calmar ({baseline_cal:.3f})")
        print("  VERDICT: Gen12_B (EWLSR w10) remains production champion.")
    else:
        print(f"  {len(winners)} config(s) beat Gen12_B OOS Calmar ({baseline_cal:.3f}):")
        for _, r in winners.iterrows():
            print(f"    {r['config']}: OOS Calmar={r['calmar']:.3f} (+{r['calmar']-baseline_cal:.3f})")
        print("  VERDICT: Update production config to best winner.")

    print(f"\nTotal runs: {total}")


if __name__ == "__main__":
    main()
