"""
Multi-Scale MACD Ensemble for Mario XSec
==========================================
Computes d2 (acceleration) at multiple EMA scales and blends them into a
single composite indicator per symbol per date.

Blending modes:
  - "rank_avg"     (D) Cross-sectional rank-average: rank symbols by d2 at each
                       scale independently, then average the ranks. The blended
                       value IS the mean rank (lower = stronger long signal).
  - "zscore_avg"   (A) Z-score each scale's d2 over an expanding window, then
                       simple-average the z-scores. Parameter-free.
  - "inv_var"      (B) Inverse-variance weighted average of z-scored d2 values.
                       Noisier (shorter) scales get less weight automatically.
  - "pca"          (C) First principal component of the multi-scale d2 matrix.
  - "single"           Legacy single-scale (no blending). Equivalent to current
                       production behaviour.

Usage:
    from multiscale_d2 import MultiScaleD2, DEFAULT_SCALES

    msd2 = MultiScaleD2(scales=DEFAULT_SCALES, blend_mode="rank_avg")
    blended = msd2.compute(prices_df)  # pd.Series, same index as prices_df
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# Default EMA scale grid
# ---------------------------------------------------------------------------
# Each scale is (fast, slow, signal) mirroring the MACD triple.
# The baseline (15, 26, 9) is the current production scale.
# Scales are chosen to span roughly 0.6x–2.5x the baseline period,
# giving a multi-timeframe view without introducing new free parameters
# (the grid itself is fixed and symmetric around the baseline).
DEFAULT_SCALES: list[tuple[int, int, int]] = [
    (10, 18, 6),    # ~0.65x  – fast / responsive
    (12, 22, 7),    # ~0.80x  – slightly faster than baseline
    (15, 26, 9),    # 1.00x   – baseline (current production)
    (20, 35, 12),   # ~1.35x  – medium-slow
    (30, 52, 18),   # ~2.00x  – slow / structural
]


def _compute_ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def compute_d2_at_scale(
    close: pd.Series,
    fast: int,
    slow: int,
    signal: int,
) -> pd.Series:
    """Compute d2 (MACD histogram / acceleration) for one EMA scale."""
    ema_fast = _compute_ema(close, fast)
    ema_slow = _compute_ema(close, slow)
    d1 = ema_fast - ema_slow          # velocity (MACD line)
    d2 = d1 - _compute_ema(d1, signal)  # acceleration (signal divergence)
    return d2


# ---------------------------------------------------------------------------
# Blending helpers
# ---------------------------------------------------------------------------

def _zscore_expanding(s: pd.Series, min_periods: int = 50) -> pd.Series:
    """Expanding-window z-score (parameter-free once min_periods is set)."""
    mu = s.expanding(min_periods=min_periods).mean()
    sigma = s.expanding(min_periods=min_periods).std()
    # Avoid division by zero; return NaN where sigma is 0 or too small
    return (s - mu) / sigma.replace(0, np.nan)


def blend_zscore_avg(
    d2_matrix: pd.DataFrame,
    min_periods: int = 50,
) -> pd.Series:
    """(A) Simple average of expanding-window z-scored d2 across scales."""
    zscored = d2_matrix.apply(lambda col: _zscore_expanding(col, min_periods))
    return zscored.mean(axis=1)


def blend_inv_var(
    d2_matrix: pd.DataFrame,
    min_periods: int = 50,
    var_lookback: int = 252,
) -> pd.Series:
    """(B) Inverse-variance weighted average of z-scored d2 across scales."""
    zscored = d2_matrix.apply(lambda col: _zscore_expanding(col, min_periods))
    # Rolling variance of each z-scored column
    rolling_var = zscored.rolling(var_lookback, min_periods=min_periods).var()
    inv_var = 1.0 / rolling_var.replace(0, np.nan)
    weights = inv_var.div(inv_var.sum(axis=1), axis=0)
    return (zscored * weights).sum(axis=1)


def blend_pca(
    d2_matrix: pd.DataFrame,
    min_periods: int = 252,
) -> pd.Series:
    """(C) First principal component of the multi-scale d2 matrix."""
    zscored = d2_matrix.apply(lambda col: _zscore_expanding(col, min_periods=50))
    result = pd.Series(index=d2_matrix.index, dtype=float)
    result[:] = np.nan

    vals = zscored.values
    n = len(vals)
    for i in range(min_periods, n):
        window = vals[:i + 1]
        # Drop rows with any NaN
        mask = ~np.isnan(window).any(axis=1)
        clean = window[mask]
        if len(clean) < min_periods:
            continue
        # Standardise columns
        mu = clean.mean(axis=0)
        std = clean.std(axis=0)
        std[std == 0] = 1.0
        normed = (clean - mu) / std
        # Covariance and first eigenvector
        cov = np.cov(normed, rowvar=False)
        eigvals, eigvecs = np.linalg.eigh(cov)
        pc1 = eigvecs[:, -1]  # largest eigenvalue is last for eigh
        # Project current row
        current = (vals[i] - mu) / std
        if np.any(np.isnan(current)):
            continue
        result.iloc[i] = float(current @ pc1)

    return result


# ---------------------------------------------------------------------------
# Cross-sectional rank-average (Option D) — the primary target
# ---------------------------------------------------------------------------
# This is different from the per-symbol blending above. Option D operates
# across symbols: for each scale, rank all symbols by d2, then average each
# symbol's rank across scales. The output is a dict[sym -> pd.Series] of
# mean-rank series, which plugs directly into compute_mario_signals().
#
# Lower mean-rank = stronger long signal (rank 1 = highest d2).

def blend_rank_avg(
    d2_per_sym: dict[str, pd.DataFrame],
) -> dict[str, pd.Series]:
    """(D) Cross-sectional rank-average across scales.

    Parameters
    ----------
    d2_per_sym : dict[str, pd.DataFrame]
        Mapping symbol -> DataFrame with columns = scale labels and
        index = dates. Each cell is the raw d2 value for that symbol
        at that scale on that date.

    Returns
    -------
    dict[str, pd.Series]
        Mapping symbol -> mean-rank series (float, lower = stronger).
        The rank is computed cross-sectionally per date per scale,
        then averaged across scales for each symbol.
    """
    if not d2_per_sym:
        return {}

    # Collect all dates across all symbols
    all_dates = sorted(
        set().union(*(df.index for df in d2_per_sym.values()))
    )
    symbols = sorted(d2_per_sym.keys())
    scale_cols = list(next(iter(d2_per_sym.values())).columns)
    n_scales = len(scale_cols)

    # Pre-allocate: symbol -> list of mean-rank values aligned to all_dates
    mean_ranks: dict[str, list[float]] = {s: [] for s in symbols}

    for dt in all_dates:
        # For each scale, collect (symbol, d2_value) pairs that are valid
        per_scale_ranks: dict[str, list[float]] = {s: [] for s in symbols}

        for sc_idx, sc in enumerate(scale_cols):
            vals = []
            for sym in symbols:
                if dt in d2_per_sym[sym].index:
                    v = d2_per_sym[sym].loc[dt, sc]
                    if not np.isnan(v):
                        vals.append((sym, v))

            if len(vals) < 2:
                continue

            # Rank: highest d2 gets rank 1 (best long candidate)
            vals.sort(key=lambda x: x[1], reverse=True)
            for rank_pos, (sym, _) in enumerate(vals, start=1):
                # Normalise rank to [0, 1] so different universe sizes are comparable
                per_scale_ranks[sym].append(rank_pos / len(vals))

        # Average ranks across scales for each symbol
        for sym in symbols:
            ranks = per_scale_ranks[sym]
            if ranks:
                mean_ranks[sym].append(np.mean(ranks))
            else:
                mean_ranks[sym].append(np.nan)

    # Convert to Series
    result = {}
    for sym in symbols:
        result[sym] = pd.Series(mean_ranks[sym], index=all_dates, dtype=float)

    return result


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

@dataclass
class MultiScaleD2:
    """Compute and blend multi-scale MACD d2 for a universe of symbols.

    Parameters
    ----------
    scales : list of (fast, slow, signal) tuples
        EMA period triples. Default: DEFAULT_SCALES.
    blend_mode : str
        One of "rank_avg", "zscore_avg", "inv_var", "pca", "single".
    """

    scales: list[tuple[int, int, int]] = field(default_factory=lambda: list(DEFAULT_SCALES))
    blend_mode: str = "rank_avg"

    # Populated by compute()
    _d2_per_sym: dict[str, pd.DataFrame] = field(default_factory=dict, init=False, repr=False)
    _blended: dict[str, pd.Series] = field(default_factory=dict, init=False, repr=False)

    def compute(
        self,
        data: dict[str, pd.DataFrame],
    ) -> dict[str, pd.Series]:
        """Compute blended d2 for every symbol.

        Parameters
        ----------
        data : dict[str, pd.DataFrame]
            Symbol -> OHLCV DataFrame (must have 'close' column).

        Returns
        -------
        dict[str, pd.Series]
            Symbol -> blended d2 series.
            For "rank_avg" mode the values are mean normalised ranks (lower = stronger).
            For other modes the values are blended d2 (higher = stronger long signal).
        """
        if self.blend_mode == "single":
            # Legacy: use baseline scale only (index 2 in DEFAULT_SCALES = (15,26,9))
            baseline = self.scales[len(self.scales) // 2]
            result = {}
            for sym, df in data.items():
                result[sym] = compute_d2_at_scale(df['close'], *baseline)
            self._blended = result
            return result

        # Step 1: compute d2 at every scale for every symbol
        scale_labels = [f"d2_{f}_{s}_{g}" for f, s, g in self.scales]
        self._d2_per_sym = {}

        for sym, df in data.items():
            close = df['close']
            cols = {}
            for (fast, slow, sig), label in zip(self.scales, scale_labels):
                cols[label] = compute_d2_at_scale(close, fast, slow, sig)
            self._d2_per_sym[sym] = pd.DataFrame(cols, index=close.index)

        # Step 2: blend
        if self.blend_mode == "rank_avg":
            self._blended = blend_rank_avg(self._d2_per_sym)
        elif self.blend_mode == "zscore_avg":
            self._blended = {
                sym: blend_zscore_avg(df) for sym, df in self._d2_per_sym.items()
            }
        elif self.blend_mode == "inv_var":
            self._blended = {
                sym: blend_inv_var(df) for sym, df in self._d2_per_sym.items()
            }
        elif self.blend_mode == "pca":
            self._blended = {
                sym: blend_pca(df) for sym, df in self._d2_per_sym.items()
            }
        else:
            raise ValueError(
                f"Unknown blend_mode={self.blend_mode!r}; "
                f"expected one of: rank_avg, zscore_avg, inv_var, pca, single"
            )

        return self._blended

    @property
    def scale_labels(self) -> list[str]:
        return [f"d2_{f}_{s}_{g}" for f, s, g in self.scales]

    def diagnostics(self, sym: str) -> pd.DataFrame | None:
        """Return per-scale d2 DataFrame for a symbol (for debugging/plotting)."""
        return self._d2_per_sym.get(sym)
