"""
research.components.universes — Universe variant definitions for research.

Provides factory functions that build Universe instances with different
defensive ETF sets. The baseline uses the production DEFENSIVE_TICKERS.
Variants swap, add, or remove defensives for sensitivity analysis.

Each variant function returns a Universe instance ready for use in
sweeps and the sensitivity framework.
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from universe import Universe, DEFENSIVE_TICKERS


# ── Production baseline ───────────────────────────────────────────────

def baseline_universe() -> Universe:
    """Current production universe (Gen32 champion)."""
    return Universe()


# ── Variant: add VXX, drop IAU (correlated with GLD) ─────────────────

DEFENSIVES_V1 = {
    "TLT":  "2002-07-22",
    "IEF":  "2002-07-22",
    "SHY":  "2002-07-22",
    "GLD":  "2004-11-18",
    # IAU removed — 95%+ correlated with GLD, redundant
    "SCHP": "2010-08-05",
    "VNQ":  "2004-09-23",
    "SH":   "2006-06-19",     # inverse S&P 500 (already in baseline)
    "VXX":  "2009-01-30",     # volatility ETF — regime-conditional hedge
    "SPY":  "1993-01-22",
    "QQQ":  "1999-03-10",
}


def universe_v1_vxx() -> Universe:
    """
    Variant V1: add VXX, drop IAU.

    Rationale: IAU and GLD are 95%+ correlated — keeping both wastes a
    defensive slot. VXX provides volatility exposure that behaves very
    differently from the rest of the defensive set (spikes during crashes,
    bleeds during calm). Net: same number of defensives, more diverse.
    """
    return Universe(defensives_override=DEFENSIVES_V1)


# ── Variant: add VXX, drop both IAU and SHY ──────────────────────────

DEFENSIVES_V2 = {
    "TLT":  "2002-07-22",
    "IEF":  "2002-07-22",
    # SHY removed — highly correlated with IEF, minimal diversification
    "GLD":  "2004-11-18",
    # IAU removed — redundant with GLD
    "SCHP": "2010-08-05",
    "VNQ":  "2004-09-23",
    "SH":   "2006-06-19",
    "VXX":  "2009-01-30",
    "SPY":  "1993-01-22",
    "QQQ":  "1999-03-10",
}


def universe_v2_lean() -> Universe:
    """
    Variant V2: add VXX, drop both IAU and SHY.

    Leaner defensive set — 8 defensives vs 10 baseline. Tests whether
    fewer but more diverse defensives improve signal quality by reducing
    noise from correlated safe-haven positions.
    """
    return Universe(defensives_override=DEFENSIVES_V2)


# ── Registry for easy iteration ───────────────────────────────────────

UNIVERSE_VARIANTS = {
    "baseline": baseline_universe,
    "v1_vxx": universe_v1_vxx,
    "v2_lean": universe_v2_lean,
}
