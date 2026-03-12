"""
Multi-Scale Pacman Indicator Ensemble
======================================
Computes the Pacman indicator (weighted slope z-score) at multiple inner-window
scales and blends them into a single composite indicator per symbol per date.

Pacman is a two-stage indicator:
  Stage 1 (inner window): scaled linear-regression slope of log prices
  Stage 2 (outer window): exponentially-weighted z-score of slopes

The inner window controls *what timescale of trend* is measured.  A short inner
(30 days) catches fast moves; a long inner (100 days) sees structural trends.
Blending across inner windows reduces estimator variance and eliminates
dependence on a single hard-coded window width — the same principle that
improved Mario d2 by +17% Sharpe (§14 of the strategy explainer).

Blending modes (mirror multiscale_d2.py for consistency):
  - "zscore_avg"   (A) Z-score each scale's indicator over an expanding window,
                       then simple-average.  Parameter-free.
  - "inv_var"      (B) Inverse-variance weighted average of z-scored indicators.
                       Noisier (shorter) scales get less weight automatically.
  - "rank_avg"     (D) Cross-sectional rank-average: rank symbols by indicator
                       at each scale independently, then average ranks.
                       Lower mean-rank = stronger long signal.
  - "single"           Legacy single-scale (no blending).  Equivalent to current
                       production behaviour with inner=50, outer=150.

Usage:
    from multiscale_pacman import MultiScalePacman, DEFAULT_INNER_SCALES

    msp = MultiScalePacman(blend_mode="zscore_avg")
    blended = msp.compute(data)  # dict[sym -> pd.Series]
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# Default inner-window scale grid
# ---------------------------------------------------------------------------
# Each entry is an inner_window size (daily bars).
# The baseline (50) is the current production value (400 hourly ÷ 8).
# Scales span ~0.6x–2.0x the baseline, symmetric on a log scale.
DEFAULT_INNER_SCALES: list[int] = [
    30,     # ~0.60x  – fast / responsive
    40,     # ~0.80x  – slightly faster than baseline
    50,     # 1.00x   – baseline (current production)
    70,     # ~1.40x  – medium-slow
    100,    # ~2.00x  – slow / structural
]

# Default outer window (shared across all inner scales).
DEFAULT_OUTER_WINDOW: int = 150


# ---------------------------------------------------------------------------
# Core Pacman computation (vectorised, matches combined_analysis.py)
# ---------------------------------------------------------------------------

def compute_scaled_slope(prices: np.ndarray, use_log: bool = True) -> float:
    """Compute scaled slope of prices (Pacman core calculation)."""
    if len(prices) < 2:
        return 0.0

    y = np.asarray(prices, dtype=float)

    if use_log:
        y = np.log(np.maximum(y, 1e-10))

    lo, hi = y.min(), y.max()
    if hi == lo:
        return 0.0

    # Scale to [-1, 1]
    y_scaled = 2.0 * (y - lo) / (hi - lo) - 1.0
    n = len(y_scaled)

    # Linear regression
    x = np.arange(n)
    sum_x = (n - 1) * n / 2
    sum_xx = (n - 1) * n * (2 * n - 1) / 6
    sum_y = y_scaled.sum()
    sum_xy = (y_scaled * x).sum()

    denom = n * sum_xx - sum_x * sum_x
    if denom == 0:
        return 0.0

    return (n * sum_xy - sum_x * sum_y) / denom


def compute_pacman_indicator_at_scale(
    prices: pd.Series,
    inner_window: int,
    outer_window: int,
    use_log: bool = True,
) -> pd.Series:
    """Compute Pacman indicator for one inner-window scale.

    Identical algorithm to combined_analysis.compute_pacman_indicator().
    """
    n = len(prices)
    indicators = pd.Series(index=prices.index, dtype=float)
    indicators[:] = np.nan

    total_window = inner_window + outer_window - 1
    if n < total_window:
        return indicators

    # Stage 1: compute slopes
    slopes = []
    for i in range(inner_window - 1, n):
        window_prices = prices.iloc[i - inner_window + 1:i + 1].values
        slope = compute_scaled_slope(window_prices, use_log=use_log)
        slopes.append(slope)

    slopes = np.array(slopes)

    # Stage 2: exponentially-weighted z-score over outer window
    weights = np.exp(np.linspace(0.5, 1.0, outer_window))
    weight_sum = weights.sum()

    for i in range(outer_window - 1, len(slopes)):
        slope_window = slopes[i - outer_window + 1:i + 1]
        wm = np.dot(weights, slope_window) / weight_sum
        ws = np.dot(weights, (slope_window - wm) ** 2) / weight_sum

        if ws == 0:
            ind = 0.0
        else:
            ind = wm / math.sqrt(ws)

        # Map back to original index
        orig_idx = i + inner_window - 1
        if orig_idx < n:
            indicators.iloc[orig_idx] = ind

    return indicators


# ---------------------------------------------------------------------------
# Blending helpers (same structure as multiscale_d2.py)
# ---------------------------------------------------------------------------

def _zscore_expanding(s: pd.Series, min_periods: int = 50) -> pd.Series:
    """Expanding-window z-score (parameter-free once min_periods is set)."""
    mu = s.expanding(min_periods=min_periods).mean()
    sigma = s.expanding(min_periods=min_periods).std()
    return (s - mu) / sigma.replace(0, np.nan)


def blend_zscore_avg(
    indicator_matrix: pd.DataFrame,
    min_periods: int = 50,
) -> pd.Series:
    """(A) Simple average of expanding-window z-scored indicators across scales."""
    zscored = indicator_matrix.apply(lambda col: _zscore_expanding(col, min_periods))
    return zscored.mean(axis=1)


def blend_inv_var(
    indicator_matrix: pd.DataFrame,
    min_periods: int = 50,
    var_lookback: int = 252,
) -> pd.Series:
    """(B) Inverse-variance weighted average of z-scored indicators across scales."""
    zscored = indicator_matrix.apply(lambda col: _zscore_expanding(col, min_periods))
    rolling_var = zscored.rolling(var_lookback, min_periods=min_periods).var()
    inv_var = 1.0 / rolling_var.replace(0, np.nan)
    weights = inv_var.div(inv_var.sum(axis=1), axis=0)
    return (zscored * weights).sum(axis=1)


def blend_rank_avg(
    ind_per_sym: dict[str, pd.DataFrame],
) -> dict[str, pd.Series]:
    """(D) Cross-sectional rank-average across scales.

    For each scale independently, rank all symbols by indicator value
    (highest = rank 1 = strongest long signal), then average each symbol's
    normalised rank across all scales.

    Parameters
    ----------
    ind_per_sym : dict[str, pd.DataFrame]
        Mapping symbol -> DataFrame with columns = scale labels and
        index = dates.

    Returns
    -------
    dict[str, pd.Series]
        Mapping symbol -> mean-rank series (float, lower = stronger).
    """
    if not ind_per_sym:
        return {}

    all_dates = sorted(
        set().union(*(df.index for df in ind_per_sym.values()))
    )
    symbols = sorted(ind_per_sym.keys())
    scale_cols = list(next(iter(ind_per_sym.values())).columns)

    mean_ranks: dict[str, list[float]] = {s: [] for s in symbols}

    for dt in all_dates:
        per_scale_ranks: dict[str, list[float]] = {s: [] for s in symbols}

        for sc in scale_cols:
            vals = []
            for sym in symbols:
                if dt in ind_per_sym[sym].index:
                    v = ind_per_sym[sym].loc[dt, sc]
                    if not np.isnan(v):
                        vals.append((sym, v))

            if len(vals) < 2:
                continue

            # Rank: highest indicator gets rank 1 (strongest long)
            vals.sort(key=lambda x: x[1], reverse=True)
            for rank_pos, (sym, _) in enumerate(vals, start=1):
                per_scale_ranks[sym].append(rank_pos / len(vals))

        for sym in symbols:
            ranks = per_scale_ranks[sym]
            if ranks:
                mean_ranks[sym].append(np.mean(ranks))
            else:
                mean_ranks[sym].append(np.nan)

    result = {}
    for sym in symbols:
        result[sym] = pd.Series(mean_ranks[sym], index=all_dates, dtype=float)

    return result


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

@dataclass
class MultiScalePacman:
    """Compute and blend multi-scale Pacman indicators for a universe of symbols.

    Parameters
    ----------
    inner_scales : list[int]
        Inner-window sizes to compute.  Default: DEFAULT_INNER_SCALES.
    outer_window : int
        Outer-window size (shared across all inner scales).
    use_log : bool
        Whether to use log prices in slope computation.
    blend_mode : str
        One of "zscore_avg", "inv_var", "rank_avg", "single".
    """

    inner_scales: list[int] = field(default_factory=lambda: list(DEFAULT_INNER_SCALES))
    outer_window: int = DEFAULT_OUTER_WINDOW
    use_log: bool = True
    blend_mode: str = "zscore_avg"

    # Populated by compute()
    _ind_per_sym: dict[str, pd.DataFrame] = field(default_factory=dict, init=False, repr=False)
    _blended: dict[str, pd.Series] = field(default_factory=dict, init=False, repr=False)

    def compute(
        self,
        data: dict[str, pd.DataFrame],
    ) -> dict[str, pd.Series]:
        """Compute blended Pacman indicator for every symbol.

        Parameters
        ----------
        data : dict[str, pd.DataFrame]
            Symbol -> OHLCV DataFrame (must have 'close' column).

        Returns
        -------
        dict[str, pd.Series]
            Symbol -> blended indicator series.
            For "rank_avg" mode the values are mean normalised ranks
            (lower = stronger long signal).
            For other modes the values are blended indicators
            (higher = stronger long signal).
        """
        if self.blend_mode == "single":
            # Legacy: use baseline inner scale only (middle of grid)
            baseline_inner = self.inner_scales[len(self.inner_scales) // 2]
            result = {}
            for sym, df in data.items():
                result[sym] = compute_pacman_indicator_at_scale(
                    df['close'], baseline_inner, self.outer_window, self.use_log,
                )
            self._blended = result
            return result

        # Step 1: compute indicator at every inner scale for every symbol
        scale_labels = [f"pac_inner_{iw}" for iw in self.inner_scales]
        self._ind_per_sym = {}

        for sym, df in data.items():
            close = df['close']
            cols = {}
            for iw, label in zip(self.inner_scales, scale_labels):
                cols[label] = compute_pacman_indicator_at_scale(
                    close, iw, self.outer_window, self.use_log,
                )
            self._ind_per_sym[sym] = pd.DataFrame(cols, index=close.index)

        # Step 2: blend
        if self.blend_mode == "rank_avg":
            self._blended = blend_rank_avg(self._ind_per_sym)
        elif self.blend_mode == "zscore_avg":
            self._blended = {
                sym: blend_zscore_avg(df) for sym, df in self._ind_per_sym.items()
            }
        elif self.blend_mode == "inv_var":
            self._blended = {
                sym: blend_inv_var(df) for sym, df in self._ind_per_sym.items()
            }
        else:
            raise ValueError(
                f"Unknown blend_mode={self.blend_mode!r}; "
                f"expected one of: rank_avg, zscore_avg, inv_var, single"
            )

        return self._blended

    @property
    def scale_labels(self) -> list[str]:
        return [f"pac_inner_{iw}" for iw in self.inner_scales]

    def diagnostics(self, sym: str) -> pd.DataFrame | None:
        """Return per-scale indicator DataFrame for a symbol (for debugging/plotting)."""
        return self._ind_per_sym.get(sym)
