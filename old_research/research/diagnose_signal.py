"""
diagnose_signal.py — Phase C: Signal Quality Diagnostic
=========================================================
Runs the Gen17 champion config and captures per-trade data to understand
the WinRate structure. Answers:

  1. WinRate by ER decile at entry — does high ER predict wins?
  2. WinRate by composite score decile — does top-rank predict wins?
  3. WinRate by conviction level (0/1/2)
  4. WinRate by momentum decile at entry
  5. WinRate by regime at entry (good/degraded/bad)
  6. WinRate by holding period bucket
  7. Exit reason breakdown (flat_stop / trail / signal_exit / regime_exit)
  8. P&L distribution by exit reason
  9. ER distribution: entries vs universe (are we selecting high-ER names?)
 10. Beats-BH diagnostic: what fraction of entries beat buy-and-hold over hold period?

Output: results/signal_diagnostic_<ts>.csv + printed summary tables.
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
from signals import SignalEngine, load_price_data, precompute_indicators
from universe import Universe

HERE = Path(__file__).parent
RESULTS_DIR = HERE / "results"
RESULTS_DIR.mkdir(exist_ok=True)

ALLOC = {"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.005, "normalise": True}

G17_SIG = dict(
    mode="composite_ewlsr",
    momentum_lookback=252,
    momentum_skip=21,
    momentum_weight=0.6,
    pacman_weight=0.2,
    mario_weight=0.1,
    ewlsr_weight=0.1,
    ewlsr_col="ewlsr_w10_l01",
)


def _make_rm() -> CompositeRM:
    regime = RegimeFilterRM(
        spy_ma_window=200, vol_threshold=0.30, dd_exit_threshold=-0.25,
        force_exit=False, size_mult_degraded=0.5, size_mult_bad=0.0,
    )
    adaptive = AdaptivePositionRM(
        stop_loss=-0.06, hwm_hurdle=0.02, trail_stop=-0.04,
        min_hold_days=3, regime_source=regime,
        regime_tighten_degraded=0.15, regime_tighten_bad=0.25,
    )
    return CompositeRM([adaptive, D2ReversalRM(er_threshold=0.4, min_hold_days=3), regime])


def make_engine(price_store, indicator_data, universe, start, end):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(indicator_data=indicator_data, **G17_SIG),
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


def enrich_trades(trades_df: pd.DataFrame, indicator_data: dict) -> pd.DataFrame:
    """
    Enrich the engine's trades DataFrame with entry-day indicator snapshot.
    trades_df has columns: ticker, entry_date, exit_date, gross_pnl_pct,
    net_pnl_pct, holding_days, exit_reason, entry_value, etc.
    Returns enriched DataFrame with er_at_entry, mom_252_at_entry, etc.
    """
    er_vals, mom_vals, pacman_vals, mario_vals = [], [], [], []

    for _, row in trades_df.iterrows():
        ticker = row["ticker"]
        entry_dt = pd.Timestamp(row["entry_date"])

        df = indicator_data.get(ticker)
        er = np.nan
        mom_252 = np.nan
        pacman = np.nan
        mario = np.nan

        if df is not None:
            idx = df.index[df["date"] <= entry_dt]
            if len(idx) > 0:
                r = df.loc[idx[-1]]
                er = float(r["er"]) if "er" in df.columns and not pd.isna(r["er"]) else np.nan
                pacman = float(r["pacman_score"]) if "pacman_score" in df.columns and not pd.isna(r["pacman_score"]) else np.nan
                mario = float(r["mario_score"]) if "mario_score" in df.columns and not pd.isna(r["mario_score"]) else np.nan
                # 252d momentum at entry (skip 21d)
                if len(idx) >= 253:
                    p_now = float(df.loc[idx[-22], "close"])
                    p_lb  = float(df.loc[idx[-253], "close"])
                    if p_lb > 0:
                        mom_252 = (p_now - p_lb) / p_lb

        er_vals.append(er)
        mom_vals.append(mom_252)
        pacman_vals.append(pacman)
        mario_vals.append(mario)

    out = trades_df.copy()
    out["er_at_entry"]      = er_vals
    out["mom_252_at_entry"] = mom_vals
    out["pacman_at_entry"]  = pacman_vals
    out["mario_at_entry"]   = mario_vals
    out["pnl_pct"]          = out["net_pnl_pct"]
    out["win"]              = (out["net_pnl"] > 0).astype(int)
    return out


def print_winrate_by(df: pd.DataFrame, col: str, label: str, n_bins: int = 5):
    """Print WinRate and mean P&L by quantile of `col`."""
    valid = df[df[col].notna() & df["win"].notna()].copy()
    if len(valid) < 20:
        print(f"  {label}: insufficient data ({len(valid)} trades)")
        return

    try:
        valid["_bin"] = pd.qcut(valid[col], q=n_bins, labels=False, duplicates="drop")
    except Exception:
        print(f"  {label}: could not bin (too few unique values)")
        return

    print(f"\n  {label} (n={len(valid)} trades, {n_bins} quantile bins):")
    print(f"  {'Bin':>4} {'Range':>18} {'N':>5} {'WR%':>7} {'Mean P&L%':>10} {'Median P&L%':>12}")
    print(f"  {'─'*60}")

    for bin_id in sorted(valid["_bin"].unique()):
        sub = valid[valid["_bin"] == bin_id]
        lo = sub[col].min()
        hi = sub[col].max()
        wr = 100 * sub["win"].mean()
        mean_pnl = 100 * sub["pnl_pct"].mean()
        med_pnl  = 100 * sub["pnl_pct"].median()
        print(f"  {int(bin_id)+1:>4} [{lo:>7.3f}, {hi:>7.3f}]  "
              f"{len(sub):>5} {wr:>7.1f} {mean_pnl:>10.2f} {med_pnl:>12.2f}")


def print_winrate_by_cat(df: pd.DataFrame, col: str, label: str):
    """Print WinRate by categorical column."""
    valid = df[df[col].notna() & df["win"].notna()]
    if len(valid) < 5:
        return
    print(f"\n  {label}:")
    print(f"  {'Value':>20} {'N':>5} {'WR%':>7} {'Mean P&L%':>10} {'Median P&L%':>12}")
    print(f"  {'─'*55}")
    for val, grp in valid.groupby(col):
        wr = 100 * grp["win"].mean()
        mean_pnl = 100 * grp["pnl_pct"].mean()
        med_pnl  = 100 * grp["pnl_pct"].median()
        print(f"  {str(val):>20} {len(grp):>5} {wr:>7.1f} {mean_pnl:>10.2f} {med_pnl:>12.2f}")


def main():
    print("=" * 80)
    print("TimonSignalLab — Phase C: Signal Quality Diagnostic")
    print("Config: Gen17 champion (s06_h02_t04, pb=21, composite_ewlsr)")
    print("=" * 80)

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

    # Run full period to get trade log
    print("\nRunning Gen17 champion (Full 2006-2024)...")
    t0 = time.time()
    eng = make_engine(price_store, indicator_data, universe, "2006-01-01", "2024-12-31")
    res = eng.run("2006-01-01", "2024-12-31", indicator_data)
    run_time = time.time() - t0
    m = res["metrics"]
    trades_raw = res.get("trades", [])

    print(f"Run time: {run_time:.1f}s")
    print(f"Sh={m['sharpe']:.3f} Ann={m['ann_return_pct']:.1f}% "
          f"MDD={m['mdd_pct']:.1f}% Cal={m['calmar']:.3f} "
          f"WR={m['win_rate_pct']:.1f}% T={m['n_trades']}")
    print(f"Raw trade records: {len(trades_raw)}")

    if trades_raw is None or (hasattr(trades_raw, '__len__') and len(trades_raw) == 0):
        print("ERROR: No trade records returned.")
        return

    # trades_raw is a DataFrame from engine._compile_results()
    if not isinstance(trades_raw, pd.DataFrame):
        trades_raw = pd.DataFrame(trades_raw)

    print(f"Trade columns: {list(trades_raw.columns)}")
    print(f"Total trades: {len(trades_raw)}")

    # Enrich trades with entry-day indicators
    print("\nEnriching trades with entry-day indicators...")
    df = enrich_trades(trades_raw, indicator_data)
    print(f"Enriched {len(df)} trades")

    # Save raw trade data
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = RESULTS_DIR / f"signal_diagnostic_{ts}.csv"
    df.to_csv(out_path, index=False)
    print(f"Saved: {out_path.relative_to(HERE)}")

    # ── Summary statistics ────────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("TRADE SUMMARY")
    print("=" * 80)
    valid = df[df["win"].notna()]
    print(f"  Total trades:     {len(df)}")
    print(f"  Valid (has P&L):  {len(valid)}")
    print(f"  Winners:          {valid['win'].sum():.0f} ({100*valid['win'].mean():.1f}%)")
    print(f"  Mean P&L:         {100*valid['pnl_pct'].mean():.2f}%")
    print(f"  Median P&L:       {100*valid['pnl_pct'].median():.2f}%")
    print(f"  Std P&L:          {100*valid['pnl_pct'].std():.2f}%")
    print(f"  Mean hold days:   {valid['holding_days'].mean():.1f}")
    print(f"  Median hold days: {valid['holding_days'].median():.0f}")

    # ── Exit reason breakdown ─────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("EXIT REASON BREAKDOWN")
    print("=" * 80)
    print_winrate_by_cat(df, "exit_reason", "Exit reason")

    # ── Holding period buckets ────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("HOLDING PERIOD ANALYSIS")
    print("=" * 80)
    df["hold_bucket"] = pd.cut(
        df["holding_days"],
        bins=[0, 5, 15, 30, 63, 126, 999],
        labels=["1-5d", "6-15d", "16-30d", "31-63d", "64-126d", "127d+"],
    )
    print_winrate_by_cat(df, "hold_bucket", "Holding period")

    # ── WinRate by ER at entry ────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("ER (EFFICIENCY RATIO) AT ENTRY — KEY DIAGNOSTIC")
    print("=" * 80)
    print_winrate_by(df, "er_at_entry", "ER at entry", n_bins=5)

    # ER threshold simulation: what if we require ER >= threshold?
    print(f"\n  ER threshold simulation (how many trades survive, WinRate impact):")
    print(f"  {'ER >=':>7} {'N kept':>7} {'% kept':>8} {'WR%':>7} {'Mean P&L%':>10}")
    print(f"  {'─'*45}")
    for thr in [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6]:
        sub = valid[valid["er_at_entry"] >= thr] if thr > 0 else valid
        if len(sub) == 0:
            continue
        wr = 100 * sub["win"].mean()
        mean_pnl = 100 * sub["pnl_pct"].mean()
        pct_kept = 100 * len(sub) / len(valid)
        print(f"  {thr:>7.1f} {len(sub):>7} {pct_kept:>8.1f}% {wr:>7.1f} {mean_pnl:>10.2f}")

    # ── WinRate by 252d momentum ──────────────────────────────────────────
    print("\n" + "=" * 80)
    print("252d MOMENTUM AT ENTRY")
    print("=" * 80)
    print_winrate_by(df, "mom_252_at_entry", "252d momentum at entry", n_bins=5)

    # ── WinRate by pacman score ───────────────────────────────────────────
    print("\n" + "=" * 80)
    print("PACMAN SCORE AT ENTRY")
    print("=" * 80)
    print_winrate_by(df, "pacman_at_entry", "Pacman score at entry", n_bins=5)

    # ── IS vs OOS WinRate comparison ──────────────────────────────────────
    print("\n" + "=" * 80)
    print("IS vs OOS WINRATE COMPARISON")
    print("=" * 80)
    df["period"] = df["entry_date"].apply(
        lambda d: "OOS" if d is not None and pd.Timestamp(d) >= pd.Timestamp("2016-01-01") else "IS"
    )
    print_winrate_by_cat(df, "period", "IS vs OOS")

    # ── ER distribution: entries vs full universe ─────────────────────────
    print("\n" + "=" * 80)
    print("ER DISTRIBUTION: ENTRIES vs UNIVERSE AVERAGE")
    print("=" * 80)
    entry_ers = valid["er_at_entry"].dropna()
    print(f"  Entry ER:   mean={entry_ers.mean():.3f}  median={entry_ers.median():.3f}  "
          f"std={entry_ers.std():.3f}  p25={entry_ers.quantile(0.25):.3f}  "
          f"p75={entry_ers.quantile(0.75):.3f}")

    # Universe average ER (sample from last date)
    last_dt = pd.Timestamp("2024-12-31")
    universe_ers = []
    for ticker, df_t in indicator_data.items():
        idx = df_t.index[df_t["date"] <= last_dt]
        if len(idx) > 0 and "er" in df_t.columns:
            v = df_t.loc[idx[-1], "er"]
            if not pd.isna(v):
                universe_ers.append(float(v))
    if universe_ers:
        u_er = np.array(universe_ers)
        print(f"  Universe ER (2024-12-31): mean={u_er.mean():.3f}  "
              f"median={np.median(u_er):.3f}  std={u_er.std():.3f}")

    # ── Key insight summary ───────────────────────────────────────────────
    print("\n" + "=" * 80)
    print("KEY INSIGHTS FOR SIGNAL FILTER DESIGN")
    print("=" * 80)

    # ER threshold that maximises WR without losing too many trades
    best_wr = 0.0
    best_thr = 0.0
    for thr in np.arange(0.0, 0.7, 0.05):
        sub = valid[valid["er_at_entry"] >= thr]
        if len(sub) < 50:
            break
        wr = sub["win"].mean()
        if wr > best_wr:
            best_wr = wr
            best_thr = thr

    n_at_best = len(valid[valid["er_at_entry"] >= best_thr])
    print(f"  Best ER threshold (max WR with n>=50): ER>={best_thr:.2f} "
          f"→ WR={100*best_wr:.1f}% ({n_at_best} trades, "
          f"{100*n_at_best/len(valid):.0f}% of total)")

    # Pacman filter
    pac_p75 = valid["pacman_at_entry"].quantile(0.75)
    sub_pac = valid[valid["pacman_at_entry"] >= pac_p75]
    if len(sub_pac) >= 20:
        wr = 100 * sub_pac["win"].mean()
        pnl = 100 * sub_pac["pnl_pct"].mean()
        print(f"  Top 25% by pacman (>={pac_p75:.3f}): WR={wr:.1f}%, "
              f"mean P&L={pnl:.2f}%, n={len(sub_pac)} ({100*len(sub_pac)/len(valid):.0f}% of total)")

    # Mom filter
    mom_p75 = valid["mom_252_at_entry"].quantile(0.75)
    sub_mom = valid[valid["mom_252_at_entry"] >= mom_p75]
    if len(sub_mom) >= 20:
        wr = 100 * sub_mom["win"].mean()
        pnl = 100 * sub_mom["pnl_pct"].mean()
        print(f"  Top 25% by 252d mom (>={mom_p75:.2f}): WR={wr:.1f}%, "
              f"mean P&L={pnl:.2f}%, n={len(sub_mom)} ({100*len(sub_mom)/len(valid):.0f}% of total)")

    print(f"\nDiagnostic complete. Trade data saved to: {out_path.name}")


if __name__ == "__main__":
    main()
