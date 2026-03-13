from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass(slots=True)
class CandidateRecord:
    candidate_id: str
    baseline_id: str
    manifest_path: str
    created_at: str
    status: str = "candidate"
    patch: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EvaluationRecord:
    evaluation_id: str
    candidate_id: str
    baseline_id: str
    kind: str
    metrics: dict[str, Any]
    artifact_path: str
    created_at: str
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DataRFCRecord:
    rfc_id: str
    title: str
    hypothesis: str
    source_type: str
    status: str
    created_at: str
    path: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PromotionBundle:
    candidate_id: str
    baseline_id: str
    created_at: str
    decision: str
    gate_report: dict[str, Any]
    bundle_path: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ResearchState:
    portfolio_id: str
    baseline_manifest: str
    current_thesis: dict[str, Any]
    search_frontier: dict[str, Any]
    hard_constraints: dict[str, Any]
    open_questions: list[str]
    next_actions: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def canonical_patch_hash(patch: dict[str, Any]) -> str:
    payload = json.dumps(patch, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
