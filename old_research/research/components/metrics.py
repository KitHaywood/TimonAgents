"""
research.components.metrics — Shared metric extraction for research sweeps.

Functions to compute regime-aware position counts, exposure stats, and
other derived metrics from backtest results.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def classify_regime_days(daily_df: pd.DataFrame, price_store) -> tuple[float, float, float]:
    """
    Compute average position count in good vs all regimes.

    Good regime = SPY above its 200-day MA.

    Returns:
        (avg_pos_good, avg_pos_all, pct_good_days)
    """
    spy_df = price_store._data.get("SPY")
    if spy_df is None:
        avg = float(daily_df["n_positions"].mean()) if "n_positions" in daily_df.columns else 0.0
        return avg, avg, 1.0

    spy_arr = spy_df["close"].reindex(daily_df["date"]).ffill()
    spy_ma200 = spy_arr.rolling(200, min_periods=100).mean()
    good_mask = spy_arr >= spy_ma200

    n_pos = daily_df.set_index("date")["n_positions"]
    avg_good = float(n_pos[good_mask.reindex(n_pos.index, fill_value=False)].mean()) if good_mask.any() else 0.0
    avg_all = float(n_pos.mean())
    pct_good = float(good_mask.sum()) / max(len(good_mask), 1)
    return avg_good, avg_all, pct_good


def exposure_stats(daily_df: pd.DataFrame) -> tuple[float, float, float]:
    """
    Compute exposure statistics from a backtest daily DataFrame.

    Returns:
        (avg_exposure_pct, min_exposure_pct, max_exposure_pct)
    """
    if "gross_exposure" not in daily_df.columns or "nav" not in daily_df.columns:
        return 0.0, 0.0, 0.0
    exp_pct = daily_df["gross_exposure"] / daily_df["nav"] * 100
    return float(exp_pct.mean()), float(exp_pct.min()), float(exp_pct.max())


def extract_result_row(
    cfg_label: str,
    period_name: str,
    result: dict,
    price_store,
    start: str,
    end: str,
    elapsed: float,
) -> dict:
    """
    Extract a standardised metrics row from a BacktestEngine result.

    This is the canonical set of columns for all sweep CSVs.
    """
    m = result["metrics"]
    daily_df = result["daily"]

    avg_pos_good, avg_pos_all, pct_good = classify_regime_days(daily_df, price_store)
    exp_avg, exp_min, exp_max = exposure_stats(daily_df)

    n_years = max((pd.Timestamp(end) - pd.Timestamp(start)).days / 365.25, 0.5)
    trades_per_yr = m["n_trades"] / n_years

    return {
        "config": cfg_label,
        "period": period_name,
        "sharpe": m["sharpe"],
        "ann_pct": m["ann_return_pct"],
        "mdd_pct": m["mdd_pct"],
        "calmar": m["calmar"],
        "wr_pct": m["win_rate_pct"],
        "n_trades": m["n_trades"],
        "avg_exp": exp_avg,
        "exp_min": exp_min,
        "exp_max": exp_max,
        "avg_pos_good": round(avg_pos_good, 1),
        "avg_pos": round(avg_pos_all, 1),
        "avg_hold": m["avg_hold_days"],
        "trades_yr": round(trades_per_yr, 1),
        "elapsed": round(elapsed, 1),
    }
