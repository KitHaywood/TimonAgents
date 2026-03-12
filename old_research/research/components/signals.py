"""
research.components.signals — Shared signal engine classes for research.

Contains signal engine subclasses used across multiple run scripts.
When a new champion is validated, its signal class should be promoted
to the production signals.py module.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Ensure the project root is importable
_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from signals import SignalEngine, compute_momentum_signal


class MomFilterSignalEngine(SignalEngine):
    """
    Momentum-gated composite signal with optional absolute return filter.

    Applies two filters on top of the base SignalEngine:
    1. require_abs_positive: exclude tickers with 252d raw return <= 0
    2. min_mom_threshold: exclude tickers below a momentum floor (using
       the engine's momentum_lookback/skip settings)

    Used by Gen29 through Gen34+ research sweeps.
    """

    def __init__(self, *args, min_mom_threshold=0.0,
                 require_abs_positive=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_mom_threshold = min_mom_threshold
        self.require_abs_positive = require_abs_positive

    def get_signals(self, dt, eligible_tickers, top_n=20):
        if self.require_abs_positive:
            abs_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=252, skip_days=0,
            )
            eligible_tickers = [t for t in eligible_tickers
                                if abs_mom.get(t, -999) > 0.0]

        signals = super().get_signals(dt, eligible_tickers, top_n=len(eligible_tickers))

        if self.min_mom_threshold > 0.0:
            raw_mom = compute_momentum_signal(
                self.indicator_data, dt, eligible_tickers,
                lookback_days=self.momentum_lookback, skip_days=self.momentum_skip,
            )
            signals = [s for s in signals
                       if raw_mom.get(s["ticker"], -999) >= self.min_mom_threshold]

        return signals[:top_n]
