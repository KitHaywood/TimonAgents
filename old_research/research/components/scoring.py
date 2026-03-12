"""
research.components.scoring — Shared scoring and target definitions.

Defines configurable scoring targets and gap-score functions used by
all sweep scripts and the harness summary tables.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import pandas as pd


@dataclass
class SweepTargets:
    """
    Multi-objective targets for sweep scoring.

    Each target is a (metric_col, threshold, weight, direction) tuple.
    direction='min' means the metric must be >= threshold (e.g. MDD).
    direction='max' means the metric must be >= threshold (e.g. Ann%).
    """
    ann_pct: float = 22.0
    ann_weight: float = 3.0

    mdd_pct: float = -12.0       # MDD must be >= this (less negative)
    mdd_weight: float = 2.0

    avg_pos_good: float = 12.0
    pos_weight: float = 1.5

    avg_hold: float = 15.0
    hold_weight: float = 1.0

    avg_exp: float = 70.0
    exp_weight: float = 0.5

    def score_row(self, r: dict | pd.Series) -> float:
        """
        Multi-objective gap score (lower = better).

        Returns 0.0 if all targets are met.
        """
        gap = 0.0
        gap += max(self.ann_pct - r.get("ann_pct", 0), 0) * self.ann_weight
        gap += max(self.mdd_pct - r.get("mdd_pct", -100), 0) * self.mdd_weight
        gap += max(self.avg_pos_good - r.get("avg_pos_good", 0), 0) * self.pos_weight
        gap += max(self.avg_hold - r.get("avg_hold", 0), 0) * self.hold_weight
        gap += max(self.avg_exp - r.get("avg_exp", 0), 0) * self.exp_weight
        return gap

    def meets_all(self, r: dict | pd.Series) -> bool:
        """True if all targets are met."""
        return (
            r.get("ann_pct", 0) >= self.ann_pct
            and r.get("mdd_pct", -100) >= self.mdd_pct
            and r.get("avg_pos_good", 0) >= self.avg_pos_good
            and r.get("avg_hold", 0) >= self.avg_hold
            and r.get("avg_exp", 0) >= self.avg_exp
        )

    def meets_primary(self, r: dict | pd.Series) -> bool:
        """True if primary targets (Ann% + MDD) are met."""
        return (
            r.get("ann_pct", 0) >= self.ann_pct
            and r.get("mdd_pct", -100) >= self.mdd_pct
        )

    def target_summary(self) -> str:
        """Human-readable target string for headers."""
        return (
            f"{self.ann_pct:.0f}%+ Ann | "
            f"≥{self.mdd_pct:.0f}% MDD | "
            f"≥{self.avg_pos_good:.0f} pos (good) | "
            f"≥{self.avg_hold:.0f}d hold | "
            f"≥{self.avg_exp:.0f}% exposure"
        )


# Default targets (Gen32+ standard)
DEFAULT_TARGETS = SweepTargets()
