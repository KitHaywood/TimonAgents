"""
Alpha Signal Library — Post-Fairness-Fix
==========================================
New indicators with documented empirical support on daily bars.
All signals are computed from data observable at yesterday's close
(i.e., they are safe to use with the prev_dt signal lookup in combined_analysis.py).

Signals implemented:
  1. IntermediateMomentum  — 12-1 month cross-sectional return rank (Jegadeesh-Titman 1993)
  2. FiftyTwoWeekHigh      — proximity to 52-week high (George & Hwang 2004)
  3. TrendFilter           — price vs N-day moving average gate (entry filter only)
  4. SlowMACDAccel         — MACD d2 at longer scales (30-250 day) to reduce churn
  5. MeanReversionOscillator — RSI-based mean reversion for short signals

All cross-sectional signals return a pd.Series indexed by symbol with the
blended rank/score for each date, precomputed over the full history.
"""

from __future__ import annotations

import math
from typing import Optional

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# 1. Intermediate Momentum (12-1 month return, cross-sectional)
# ---------------------------------------------------------------------------

def compute_momentum_12_1(
    close: pd.Series,
    lookback_days: int = 252,   # ~12 months
    skip_days: int = 21,        # ~1 month skip (avoid short-term reversal)
) -> pd.Series:
    """
    Compute intermediate momentum: return from (t - lookback) to (t - skip).
    This is the Jegadeesh-Titman factor — the most robust equity momentum signal.

    Returns a pd.Series of the same index as close, with NaN for the warmup period.
    Higher value = stronger momentum = stronger long candidate.
    """
    if len(close) < lookback_days + 1:
        return pd.Series(np.nan, index=close.index)

    # Return from lookback_days ago to skip_days ago
    past_price = close.shift(lookback_days)
    skip_price = close.shift(skip_days)

    momentum = (skip_price - past_price) / past_price.replace(0, np.nan)
    return momentum


# ---------------------------------------------------------------------------
# 2. 52-Week High Proximity (George & Hwang 2004)
# ---------------------------------------------------------------------------

def compute_52w_high_ratio(
    close: pd.Series,
    window: int = 252,
) -> pd.Series:
    """
    Ratio of current price to 52-week rolling maximum.
    ratio = close / rolling_max(252)

    Values near 1.0 = near 52w high = bullish (anchoring underreaction).
    Cross-sectionally rank: higher ratio = stronger long candidate.
    """
    rolling_max = close.rolling(window=window, min_periods=window // 2).max()
    ratio = close / rolling_max.replace(0, np.nan)
    return ratio


# ---------------------------------------------------------------------------
# 3. Trend Filter (price vs moving average)
# ---------------------------------------------------------------------------

def compute_trend_filter(
    close: pd.Series,
    ma_window: int = 50,
) -> pd.Series:
    """
    Boolean trend filter: 1.0 if close > MA(ma_window), else 0.0.
    Used as a gate — only enter long positions when this is 1.0.
    """
    ma = close.rolling(window=ma_window, min_periods=ma_window // 2).mean()
    return (close > ma).astype(float)


# ---------------------------------------------------------------------------
# 4. Slow MACD Acceleration (longer scales to reduce churn)
# ---------------------------------------------------------------------------

SLOW_SCALES: list[tuple[int, int, int]] = [
    (20, 35, 12),    # ~1.35x baseline
    (30, 52, 18),    # ~2.0x baseline
    (40, 70, 24),    # ~2.7x baseline
    (60, 100, 30),   # ~4.0x baseline
    (80, 130, 40),   # ~5.3x baseline
]


def compute_slow_d2(
    close: pd.Series,
    fast: int,
    slow: int,
    signal: int,
) -> pd.Series:
    """Compute MACD histogram (d2 proxy) at a single slow scale."""
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    d1 = ema_fast - ema_slow
    signal_line = d1.ewm(span=signal, adjust=False).mean()
    d2 = d1 - signal_line  # MACD histogram
    return d2


def compute_slow_d2_zscore_avg(close: pd.Series) -> pd.Series:
    """
    Compute d2 blended across SLOW_SCALES using z-score average.
    Designed to produce signals with ~30-60 day holding periods.
    """
    zscores = []
    for fast, slow, signal in SLOW_SCALES:
        d2 = compute_slow_d2(close, fast, slow, signal)
        # Expanding z-score (parameter-free)
        mu = d2.expanding(min_periods=slow * 2).mean()
        sigma = d2.expanding(min_periods=slow * 2).std()
        z = (d2 - mu) / sigma.replace(0, np.nan)
        zscores.append(z)

    blended = pd.concat(zscores, axis=1).mean(axis=1)
    return blended


# ---------------------------------------------------------------------------
# 5. Mean Reversion Oscillator (RSI-based, for short signals)
# ---------------------------------------------------------------------------

def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Standard RSI."""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def compute_rsi_signal(
    close: pd.Series,
    period: int = 14,
    oversold: float = 35.0,
    overbought: float = 65.0,
) -> pd.Series:
    """
    RSI-based mean reversion signal.
    Returns: +1 (oversold = long candidate), -1 (overbought = short candidate), 0 (neutral).
    """
    rsi = compute_rsi(close, period)
    signal = pd.Series(0.0, index=close.index)
    signal[rsi < oversold] = 1.0
    signal[rsi > overbought] = -1.0
    return signal


# ---------------------------------------------------------------------------
# 6. Mario v2 — Trend Persistence Score
#    Theory: a stock whose price is trending up on ALL timescales simultaneously
#    is more likely to continue than one trending on only some. Measure the
#    *fraction of EMA pairs where fast > slow* across a grid of scales.
#    This is a cross-sectional signal: rank by persistence score.
#    Academic basis: Moskowitz, Ooi & Pedersen (2012) "Time Series Momentum"
#    — trend persistence across lookbacks predicts continuation.
# ---------------------------------------------------------------------------

MARIO_V2_SCALES: list[tuple[int, int]] = [
    (5, 20),
    (10, 40),
    (20, 80),
    (40, 150),
    (60, 200),
]


def compute_trend_persistence(
    close: pd.Series,
    scales: list[tuple[int, int]] = MARIO_V2_SCALES,
) -> pd.Series:
    """
    Trend persistence score: fraction of (fast_ema > slow_ema) pairs that agree.
    Score = 0.0 (all bearish) to 1.0 (all bullish).
    Higher = stronger uptrend across all timescales.
    """
    signals = []
    for fast, slow in scales:
        ema_fast = close.ewm(span=fast, adjust=False).mean()
        ema_slow = close.ewm(span=slow, adjust=False).mean()
        signals.append((ema_fast > ema_slow).astype(float))

    if not signals:
        return pd.Series(np.nan, index=close.index)

    return pd.concat(signals, axis=1).mean(axis=1)


# ---------------------------------------------------------------------------
# 7. Mario v3 — Volume-Confirmed Acceleration
#    Theory: MACD acceleration (d2) is more reliable when accompanied by
#    above-average volume. Weight d2 by relative volume (vol / rolling_avg_vol).
#    Academic basis: Blume, Easley & O'Hara (1994) — volume confirms price signals.
# ---------------------------------------------------------------------------

def compute_volume_confirmed_d2(
    close: pd.Series,
    volume: pd.Series,
    fast: int = 15,
    slow: int = 26,
    signal: int = 9,
    vol_window: int = 20,
) -> pd.Series:
    """
    MACD d2 weighted by relative volume (vol / rolling_mean_vol).
    Positive = accelerating trend with volume confirmation.
    """
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    d1 = ema_fast - ema_slow
    signal_line = d1.ewm(span=signal, adjust=False).mean()
    d2 = d1 - signal_line

    avg_vol = volume.rolling(vol_window, min_periods=vol_window // 2).mean()
    rel_vol = volume / avg_vol.replace(0, np.nan)
    rel_vol = rel_vol.clip(upper=3.0)  # cap at 3x to avoid outlier domination

    return d2 * rel_vol


def compute_volume_confirmed_d2_zscore(
    close: pd.Series,
    volume: pd.Series,
    scales: list[tuple[int, int, int]] | None = None,
    vol_window: int = 20,
) -> pd.Series:
    """
    Multi-scale volume-confirmed d2, z-scored and averaged.
    """
    if scales is None:
        scales = [(10, 18, 6), (15, 26, 9), (20, 35, 12), (30, 52, 18)]

    zscores = []
    for fast, slow, sig in scales:
        raw = compute_volume_confirmed_d2(close, volume, fast, slow, sig, vol_window)
        mu = raw.expanding(min_periods=slow * 2).mean()
        sigma = raw.expanding(min_periods=slow * 2).std()
        z = (raw - mu) / sigma.replace(0, np.nan)
        zscores.append(z)

    return pd.concat(zscores, axis=1).mean(axis=1)


# ---------------------------------------------------------------------------
# 8. Pacman v2 — Cross-Sectional Slope Rank
#    Theory: instead of z-scoring slope against its own history (time-series),
#    rank each stock's current slope cross-sectionally against peers.
#    "Which stock has the strongest trend RIGHT NOW relative to peers?"
#    This is a genuine cross-sectional signal. Computed per-symbol as raw slope;
#    the ranking happens in the backtest engine (same as momentum).
#    Academic basis: Fama & French (1996) — cross-sectional return predictability.
# ---------------------------------------------------------------------------

def compute_raw_slope(
    close: pd.Series,
    window: int = 50,
    use_log: bool = True,
) -> pd.Series:
    """
    Rolling linear-regression slope of log prices over `window` days.
    Returns the raw slope (not z-scored) for cross-sectional ranking.
    Higher = stronger uptrend.
    """
    if use_log:
        prices = np.log(close.clip(lower=1e-10))
    else:
        prices = close.copy()

    x = np.arange(window, dtype=float)
    x -= x.mean()
    x_ss = (x ** 2).sum()

    def _slope(arr):
        if np.any(np.isnan(arr)):
            return np.nan
        y = arr - arr.mean()
        return float((x * y).sum() / x_ss)

    return prices.rolling(window, min_periods=window).apply(_slope, raw=True)


def compute_multiscale_raw_slope(
    close: pd.Series,
    windows: list[int] | None = None,
) -> pd.Series:
    """
    Average of normalised raw slopes across multiple windows.
    Each slope is normalised by its own rolling std to make scales comparable.
    """
    if windows is None:
        windows = [20, 40, 60, 100]

    normed = []
    for w in windows:
        s = compute_raw_slope(close, w)
        rolling_std = s.rolling(252, min_periods=60).std()
        normed.append(s / rolling_std.replace(0, np.nan))

    return pd.concat(normed, axis=1).mean(axis=1)


# ---------------------------------------------------------------------------
# 9. Pacman v3 — Slope Acceleration (second derivative of trend)
#    Theory: the *change* in slope (slope of slope) identifies stocks where
#    the trend is *strengthening*. A stock moving from slope=0.1 to slope=0.3
#    is accelerating — more predictive than a stock at constant slope=0.5.
#    Academic basis: Daniel & Moskowitz (2016) — momentum crashes occur when
#    trend acceleration reverses; catching the acceleration is the key.
# ---------------------------------------------------------------------------

def compute_slope_acceleration(
    close: pd.Series,
    slope_window: int = 40,
    accel_window: int = 20,
    use_log: bool = True,
) -> pd.Series:
    """
    Acceleration of the rolling slope: slope(slope_window) differenced over accel_window.
    Positive = trend is strengthening (accelerating upward).
    """
    slope = compute_raw_slope(close, slope_window, use_log)
    accel = slope.diff(accel_window)
    return accel


def compute_multiscale_slope_acceleration(
    close: pd.Series,
    configs: list[tuple[int, int]] | None = None,
) -> pd.Series:
    """
    Multi-scale slope acceleration, z-scored and averaged.
    configs: list of (slope_window, accel_window) pairs.
    """
    if configs is None:
        configs = [(20, 10), (40, 20), (60, 30), (100, 40)]

    zscores = []
    for sw, aw in configs:
        accel = compute_slope_acceleration(close, sw, aw)
        mu = accel.expanding(min_periods=sw + aw).mean()
        sigma = accel.expanding(min_periods=sw + aw).std()
        z = (accel - mu) / sigma.replace(0, np.nan)
        zscores.append(z)

    return pd.concat(zscores, axis=1).mean(axis=1)


# ---------------------------------------------------------------------------
# 10. Residual Momentum (Idiosyncratic Momentum)
#     Theory: strip out market beta from returns before computing momentum.
#     Stock return minus (beta × market return) = idiosyncratic return.
#     Blitz, Huij & Martens (2011): residual momentum has higher Sharpe than
#     raw momentum, lower crash risk, and is more persistent.
#     We use SPY as the market proxy and rolling 252d beta.
# ---------------------------------------------------------------------------

def compute_residual_momentum(
    close: pd.Series,
    market_close: pd.Series,
    lookback_days: int = 189,
    skip_days: int = 21,
    beta_window: int = 252,
) -> pd.Series:
    """
    Residual momentum: stock return minus beta-adjusted market return.
    residual_ret(t) = ret_stock(t-lookback:t-skip) - beta * ret_market(t-lookback:t-skip)

    beta is estimated from rolling daily returns over beta_window days.
    Higher residual = stronger idiosyncratic momentum = stronger long candidate.
    """
    stock_ret = close.pct_change()
    mkt_ret = market_close.pct_change()

    # Rolling beta: cov(stock, market) / var(market)
    rolling_cov = stock_ret.rolling(beta_window, min_periods=beta_window // 2).cov(mkt_ret)
    rolling_var = mkt_ret.rolling(beta_window, min_periods=beta_window // 2).var()
    beta = rolling_cov / rolling_var.replace(0, np.nan)
    beta = beta.clip(-3.0, 3.0)  # cap extreme betas

    # Raw returns over lookback window (skip most recent month)
    past_price = close.shift(lookback_days)
    skip_price = close.shift(skip_days)
    raw_ret = (skip_price - past_price) / past_price.replace(0, np.nan)

    past_mkt = market_close.shift(lookback_days)
    skip_mkt = market_close.shift(skip_days)
    mkt_period_ret = (skip_mkt - past_mkt) / past_mkt.replace(0, np.nan)

    # Residual = stock return - beta * market return
    residual = raw_ret - beta.shift(skip_days) * mkt_period_ret
    return residual


# ---------------------------------------------------------------------------
# 11. Composite: Momentum + 52-Week High
#     Theory: combine 12-1 month momentum rank with 52w high proximity rank.
#     Both signals predict returns independently; their combination is additive.
#     George & Hwang (2004) show 52w high has incremental power over momentum.
#     Simple equal-weight average of normalised ranks.
# ---------------------------------------------------------------------------

def compute_momentum_52w_composite(
    close: pd.Series,
    lookback_days: int = 189,
    skip_days: int = 21,
    w52_window: int = 252,
) -> pd.Series:
    """
    Equal-weight composite of momentum and 52-week high proximity.
    Both components are normalised by their own rolling std before averaging
    so neither dominates due to scale differences.
    Higher = stronger long candidate.
    """
    mom = compute_momentum_12_1(close, lookback_days, skip_days)
    w52 = compute_52w_high_ratio(close, w52_window)

    # Normalise each by rolling std (expanding window)
    mom_std = mom.expanding(min_periods=lookback_days).std()
    w52_std = w52.expanding(min_periods=w52_window // 2).std()

    mom_norm = mom / mom_std.replace(0, np.nan)
    w52_norm = w52 / w52_std.replace(0, np.nan)

    return (mom_norm + w52_norm) / 2.0


# ---------------------------------------------------------------------------
# Cross-Sectional Blender
# ---------------------------------------------------------------------------

class CrossSectionalSignalEngine:
    """
    Precomputes multiple alpha signals for all symbols and provides
    cross-sectional ranking for use in the backtest loop.

    All signals are computed from close prices only (no look-ahead).
    The backtest loop must use prev_dt for signal lookup.
    """

    def __init__(
        self,
        data: dict[str, pd.DataFrame],
        use_momentum: bool = True,
        use_52w_high: bool = True,
        use_slow_d2: bool = True,
        use_trend_filter: bool = True,
        use_rsi_short: bool = False,
        momentum_lookback: int = 252,
        momentum_skip: int = 21,
        trend_ma_window: int = 50,
        rsi_period: int = 14,
        rsi_oversold: float = 35.0,
        rsi_overbought: float = 65.0,
    ):
        self.data = data
        self.use_momentum = use_momentum
        self.use_52w_high = use_52w_high
        self.use_slow_d2 = use_slow_d2
        self.use_trend_filter = use_trend_filter
        self.use_rsi_short = use_rsi_short
        self.momentum_lookback = momentum_lookback
        self.momentum_skip = momentum_skip
        self.trend_ma_window = trend_ma_window
        self.rsi_period = rsi_period
        self.rsi_oversold = rsi_oversold
        self.rsi_overbought = rsi_overbought

        # Precomputed per-symbol series
        self.momentum: dict[str, pd.Series] = {}
        self.high52w: dict[str, pd.Series] = {}
        self.slow_d2: dict[str, pd.Series] = {}
        self.trend_filter: dict[str, pd.Series] = {}
        self.rsi_sig: dict[str, pd.Series] = {}

        self._precompute()

    def _precompute(self):
        for sym, df in self.data.items():
            close = df['close']
            if self.use_momentum:
                self.momentum[sym] = compute_momentum_12_1(
                    close, self.momentum_lookback, self.momentum_skip
                )
            if self.use_52w_high:
                self.high52w[sym] = compute_52w_high_ratio(close)
            if self.use_slow_d2:
                self.slow_d2[sym] = compute_slow_d2_zscore_avg(close)
            if self.use_trend_filter:
                self.trend_filter[sym] = compute_trend_filter(close, self.trend_ma_window)
            if self.use_rsi_short:
                self.rsi_sig[sym] = compute_rsi_signal(
                    close, self.rsi_period, self.rsi_oversold, self.rsi_overbought
                )

    def get_signals(
        self,
        dt,
        available: list[str],
        top_quantile: float = 0.33,
        stability_days: int = 3,
        rank_history: Optional[dict] = None,
        allow_short: bool = False,
    ) -> tuple[set[str], set[str], dict[str, float]]:
        """
        Compute cross-sectional long/short signals for the given date.

        Returns:
            longs: set of symbols to go long
            shorts: set of symbols to go short (if allow_short)
            scores: dict of symbol -> composite score
        """
        if rank_history is None:
            rank_history = {}

        # Collect per-symbol composite scores
        scores: dict[str, float] = {}
        trend_ok: dict[str, bool] = {}

        for sym in available:
            components = []

            # Momentum component
            if self.use_momentum and sym in self.momentum:
                s = self.momentum[sym]
                if dt in s.index:
                    v = s.loc[dt]
                    if not np.isnan(v):
                        components.append(('momentum', v))

            # 52w high component
            if self.use_52w_high and sym in self.high52w:
                s = self.high52w[sym]
                if dt in s.index:
                    v = s.loc[dt]
                    if not np.isnan(v):
                        components.append(('52w', v))

            # Slow d2 component
            if self.use_slow_d2 and sym in self.slow_d2:
                s = self.slow_d2[sym]
                if dt in s.index:
                    v = s.loc[dt]
                    if not np.isnan(v):
                        components.append(('slow_d2', v))

            # Trend filter gate
            if self.use_trend_filter and sym in self.trend_filter:
                s = self.trend_filter[sym]
                if dt in s.index:
                    trend_ok[sym] = bool(s.loc[dt] > 0.5)
                else:
                    trend_ok[sym] = True  # no data = don't filter
            else:
                trend_ok[sym] = True

            if not components:
                continue

            # Cross-sectionally rank each component separately, then average
            # (we'll do the ranking after collecting all symbols)
            scores[sym] = components  # store raw for now

        if len(scores) < 3:
            return set(), set(), {}

        # Now do cross-sectional ranking per component type
        component_types = set()
        for sym, comps in scores.items():
            for ctype, _ in comps:
                component_types.add(ctype)

        # For each component type, rank symbols (higher raw value = higher rank = better long)
        n = len(scores)
        ranked_scores: dict[str, float] = {sym: 0.0 for sym in scores}
        n_components_used: dict[str, int] = {sym: 0 for sym in scores}

        for ctype in component_types:
            # Collect values for this component
            vals = []
            for sym, comps in scores.items():
                for ct, v in comps:
                    if ct == ctype:
                        vals.append((sym, v))
                        break

            if len(vals) < 2:
                continue

            # Rank: highest value gets rank n (best), lowest gets rank 1
            vals.sort(key=lambda x: x[1])
            for rank_pos, (sym, _) in enumerate(vals):
                normalized_rank = (rank_pos + 1) / len(vals)  # 0..1, higher = better long
                ranked_scores[sym] += normalized_rank
                n_components_used[sym] += 1

        # Average across components
        composite: dict[str, float] = {}
        for sym in scores:
            if n_components_used[sym] > 0:
                composite[sym] = ranked_scores[sym] / n_components_used[sym]

        if not composite:
            return set(), set(), composite

        # Apply stability filter
        top_cutoff = max(1, int(len(composite) * top_quantile))
        bottom_cutoff = max(1, int(len(composite) * top_quantile))

        sorted_syms = sorted(composite.keys(), key=lambda s: composite[s], reverse=True)

        # Update rank history for stability
        for sym in composite:
            if sym not in rank_history:
                rank_history[sym] = {'top_count': 0, 'bot_count': 0}

        top_set = set(sorted_syms[:top_cutoff])
        bot_set = set(sorted_syms[-bottom_cutoff:]) if allow_short else set()

        for sym in composite:
            if sym in top_set:
                rank_history[sym]['top_count'] = rank_history[sym].get('top_count', 0) + 1
                rank_history[sym]['bot_count'] = 0
            elif sym in bot_set:
                rank_history[sym]['bot_count'] = rank_history[sym].get('bot_count', 0) + 1
                rank_history[sym]['top_count'] = 0
            else:
                rank_history[sym]['top_count'] = 0
                rank_history[sym]['bot_count'] = 0

        # Apply stability filter and trend gate
        longs = set()
        shorts = set()

        for sym in top_set:
            if rank_history[sym].get('top_count', 0) >= stability_days:
                if trend_ok.get(sym, True):  # only enter if trend filter passes
                    longs.add(sym)

        if allow_short:
            for sym in bot_set:
                if rank_history[sym].get('bot_count', 0) >= stability_days:
                    shorts.add(sym)

        return longs, shorts, composite
