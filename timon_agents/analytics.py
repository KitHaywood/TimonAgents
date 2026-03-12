from __future__ import annotations

from typing import Any

import pandas as pd


def compute_metrics_from_daily(daily_df: pd.DataFrame) -> dict[str, float]:
    if daily_df.empty:
        return {"ann_return_pct": 0.0, "mdd_pct": 0.0, "sharpe": 0.0, "calmar": 0.0}

    ordered = daily_df.sort_values("date").copy()
    nav = ordered["nav"].astype(float)
    returns = ordered["daily_return"].astype(float).fillna(0.0)
    n_days = max(len(ordered), 1)
    n_years = max(n_days / 252.0, 1 / 252.0)
    total_return = nav.iloc[-1] / nav.iloc[0] - 1.0
    ann_return = (nav.iloc[-1] / nav.iloc[0]) ** (1.0 / n_years) - 1.0 if nav.iloc[0] > 0 else 0.0
    peak = nav.cummax()
    drawdown = nav / peak - 1.0
    mdd = float(drawdown.min()) * 100.0
    volatility = float(returns.std(ddof=0)) * (252.0 ** 0.5)
    sharpe = 0.0 if volatility == 0 else float(returns.mean()) * 252.0 / volatility
    calmar = 0.0 if mdd == 0 else ann_return * 100.0 / abs(mdd)
    return {
        "ann_return_pct": round(ann_return * 100.0, 4),
        "total_return_pct": round(total_return * 100.0, 4),
        "mdd_pct": round(mdd, 4),
        "sharpe": round(sharpe, 4),
        "calmar": round(calmar, 4),
    }


def split_walk_forward_windows(daily_df: pd.DataFrame, windows: int = 3) -> list[pd.DataFrame]:
    ordered = daily_df.sort_values("date").reset_index(drop=True)
    if ordered.empty:
        return []
    size = max(len(ordered) // windows, 1)
    parts = []
    for idx in range(windows):
        start = idx * size
        end = len(ordered) if idx == windows - 1 else min((idx + 1) * size, len(ordered))
        part = ordered.iloc[start:end].copy()
        if not part.empty:
            parts.append(part)
    return parts


def daily_return_correlation(left: pd.DataFrame, right: pd.DataFrame) -> float:
    left_series = left.set_index("date")["daily_return"].astype(float)
    right_series = right.set_index("date")["daily_return"].astype(float)
    joined = pd.concat([left_series.rename("left"), right_series.rename("right")], axis=1).dropna()
    if len(joined) < 2:
        return 0.0
    corr = joined["left"].corr(joined["right"])
    return 0.0 if pd.isna(corr) else float(corr)
