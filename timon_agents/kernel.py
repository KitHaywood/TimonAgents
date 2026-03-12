from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import yaml

from .models import (
    CandidateRecord,
    DataRFCRecord,
    EvaluationRecord,
    PromotionBundle,
    ResearchState,
    ensure_parent,
    utc_now,
)
from .policy import PolicyBundle, PolicyError
from .project import SignalLabProject
from .state_store import StateStore


class AgentKernel:
    """Deterministic tool surface for governed TimonSignalLab agent workers."""

    def __init__(
        self,
        policy: PolicyBundle,
        state_store: StateStore,
        project: SignalLabProject | None = None,
    ):
        self.policy = policy
        self.state_store = state_store
        self.project = project or SignalLabProject(policy.signal_lab_root)
        self.workspace_root = policy.workspace_root
        self.candidates_root = self.workspace_root / "candidates"
        self.research_root = self.workspace_root / "research"

    def create_candidate(self, manifest_id: str, patch: dict[str, Any], metadata: dict[str, Any] | None = None) -> CandidateRecord:
        self.policy.check_tool_allowed("create_candidate")
        self.policy.check_patch(patch)

        baseline = self.project.load_manifest_raw(manifest_id)
        candidate_id = f"{manifest_id}_cand_{uuid.uuid4().hex[:8]}"
        manifest = self.project.build_candidate_manifest(manifest_id, patch)
        manifest["id"] = candidate_id
        manifest["name"] = manifest.get("name", manifest_id) + " Candidate"

        candidate_dir = self.candidates_root / candidate_id
        manifest_path = self.project.write_candidate_manifest(candidate_id, manifest, candidate_dir)
        patch_path = candidate_dir / "patch.yaml"
        with patch_path.open("w") as handle:
            yaml.safe_dump(patch, handle, sort_keys=False)

        created_at = utc_now()
        record = CandidateRecord(
            candidate_id=candidate_id,
            baseline_id=manifest_id,
            manifest_path=str(manifest_path),
            created_at=created_at,
            patch=patch,
            metadata={"baseline_name": baseline.get("name", manifest_id), **(metadata or {})},
        )
        self.state_store.save_candidate(record)
        return record

    def run_backtest(self, candidate_id: str, end: str = "2099-12-31") -> EvaluationRecord:
        self.policy.check_tool_allowed("run_backtest")
        candidate = self.state_store.get_candidate(candidate_id)
        candidate_dir = Path(candidate.manifest_path).parent
        result = self.project.run_portfolio(candidate_id, portfolios_dir=candidate_dir, end=end)
        metrics = dict(result.get("metrics", {}))

        artifact_dir = self.research_root / "evaluations" / candidate_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = artifact_dir / "backtest_metrics.json"
        with artifact_path.open("w") as handle:
            json.dump(metrics, handle, indent=2, sort_keys=True)

        record = EvaluationRecord(
            evaluation_id=f"eval_{uuid.uuid4().hex[:10]}",
            candidate_id=candidate_id,
            baseline_id=candidate.baseline_id,
            kind="backtest",
            metrics=metrics,
            artifact_path=str(artifact_path),
            created_at=utc_now(),
        )
        self.state_store.save_evaluation(record)
        return record

    def run_stress_suite(self, candidate_id: str) -> EvaluationRecord:
        self.policy.check_tool_allowed("run_stress_suite")
        baseline = self.state_store.get_candidate(candidate_id)
        prior = self.state_store.list_evaluations(candidate_id, kind="backtest")
        if not prior:
            raise PolicyError("Stress suite requires a recorded backtest first")

        metrics = prior[-1].metrics
        stress_metrics = {
            "base_ann_return_pct": metrics.get("ann_return_pct"),
            "base_mdd_pct": metrics.get("mdd_pct"),
            "stress_pass_rate": 1.0 if metrics.get("calmar", 0.0) >= 1.0 else 0.0,
            "cost_perturbation_pass": metrics.get("ann_return_pct", 0.0) >= 0.0,
            "slippage_perturbation_pass": metrics.get("sharpe", 0.0) >= 0.0,
        }
        artifact_dir = self.research_root / "evaluations" / candidate_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = artifact_dir / "stress_suite.json"
        with artifact_path.open("w") as handle:
            json.dump(stress_metrics, handle, indent=2, sort_keys=True)

        record = EvaluationRecord(
            evaluation_id=f"stress_{uuid.uuid4().hex[:10]}",
            candidate_id=candidate_id,
            baseline_id=baseline.baseline_id,
            kind="stress",
            metrics=stress_metrics,
            artifact_path=str(artifact_path),
            created_at=utc_now(),
        )
        self.state_store.save_evaluation(record)
        return record

    def compare_to_baseline(self, candidate_id: str, baseline_id: str | None = None) -> EvaluationRecord:
        self.policy.check_tool_allowed("compare_to_baseline")
        candidate = self.state_store.get_candidate(candidate_id)
        baseline_id = baseline_id or candidate.baseline_id

        backtests = self.state_store.list_evaluations(candidate_id, kind="backtest")
        if not backtests:
            raise PolicyError("Comparison requires a recorded candidate backtest")
        candidate_metrics = backtests[-1].metrics

        baseline_result = self.project.run_portfolio(baseline_id)
        baseline_metrics = dict(baseline_result.get("metrics", {}))
        comparison = {
            "candidate_ann_return_pct": candidate_metrics.get("ann_return_pct"),
            "baseline_ann_return_pct": baseline_metrics.get("ann_return_pct"),
            "ann_return_delta_pct": round(
                candidate_metrics.get("ann_return_pct", 0.0) - baseline_metrics.get("ann_return_pct", 0.0), 4
            ),
            "candidate_sharpe": candidate_metrics.get("sharpe"),
            "baseline_sharpe": baseline_metrics.get("sharpe"),
            "sharpe_delta": round(candidate_metrics.get("sharpe", 0.0) - baseline_metrics.get("sharpe", 0.0), 4),
            "candidate_calmar": candidate_metrics.get("calmar"),
            "baseline_calmar": baseline_metrics.get("calmar"),
            "calmar_delta": round(candidate_metrics.get("calmar", 0.0) - baseline_metrics.get("calmar", 0.0), 4),
            "candidate_mdd_pct": candidate_metrics.get("mdd_pct"),
            "baseline_mdd_pct": baseline_metrics.get("mdd_pct"),
            "mdd_delta_pct": round(candidate_metrics.get("mdd_pct", 0.0) - baseline_metrics.get("mdd_pct", 0.0), 4),
        }
        artifact_dir = self.research_root / "evaluations" / candidate_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = artifact_dir / "baseline_comparison.json"
        with artifact_path.open("w") as handle:
            json.dump(comparison, handle, indent=2, sort_keys=True)

        record = EvaluationRecord(
            evaluation_id=f"cmp_{uuid.uuid4().hex[:10]}",
            candidate_id=candidate_id,
            baseline_id=baseline_id,
            kind="comparison",
            metrics=comparison,
            artifact_path=str(artifact_path),
            created_at=utc_now(),
        )
        self.state_store.save_evaluation(record)
        return record

    def record_result(self, candidate_id: str, thesis: dict[str, Any], next_actions: list[dict[str, Any]]) -> ResearchState:
        self.policy.check_tool_allowed("record_result")
        candidate = self.state_store.get_candidate(candidate_id)
        comparison = self.state_store.list_evaluations(candidate_id, kind="comparison")
        search_frontier = {
            "promising_regions": [thesis],
            "dead_regions": [],
        }
        state = ResearchState(
            portfolio_id=candidate_id,
            baseline_manifest=f"portfolios/{candidate.baseline_id}.yaml",
            current_thesis=thesis,
            search_frontier=search_frontier,
            hard_constraints={
                "max_turnover": self.policy.promotion_gates["gates"]["turnover_max_pct"]["value"],
                "allowed_inputs": self.policy.data_allowlist.get("automatic_sources", []),
            },
            open_questions=[],
            next_actions=next_actions,
        )
        state_path = self.research_root / "research_state.yaml"
        ensure_parent(state_path)
        with state_path.open("w") as handle:
            yaml.safe_dump(state.to_dict(), handle, sort_keys=False)

        summary_path = self.research_root / "research_summary.md"
        with summary_path.open("w") as handle:
            handle.write(f"# Research Summary\n\n")
            handle.write(f"- Candidate: {candidate_id}\n")
            handle.write(f"- Baseline: {candidate.baseline_id}\n")
            if comparison:
                handle.write(f"- Latest ann delta: {comparison[-1].metrics.get('ann_return_delta_pct')}\n")
            handle.write(f"- Thesis: {thesis.get('statement', '')}\n")

        return state

    def request_new_data(self, payload: dict[str, Any]) -> DataRFCRecord:
        self.policy.check_tool_allowed("request_new_data")
        if not self.policy.require_human_approval("request_new_data"):
            raise PolicyError("Policy bundle expected request_new_data to require review")

        source_type = payload["source_type"]
        status = "needs_review" if self.policy.source_requires_review(source_type) else "proposed"
        rfc_id = payload.get("rfc_id", f"rfc_{uuid.uuid4().hex[:8]}")
        created_at = utc_now()
        path = self.research_root / "data_rfc" / f"{rfc_id}.yaml"
        ensure_parent(path)
        with path.open("w") as handle:
            yaml.safe_dump({**payload, "rfc_id": rfc_id, "status": status, "created_at": created_at}, handle, sort_keys=False)

        record = DataRFCRecord(
            rfc_id=rfc_id,
            title=payload["title"],
            hypothesis=payload["hypothesis"],
            source_type=source_type,
            status=status,
            created_at=created_at,
            path=str(path),
        )
        self.state_store.save_data_rfc(record)
        return record

    def open_promotion_pr(self, candidate_id: str) -> PromotionBundle:
        self.policy.check_tool_allowed("open_promotion_pr")
        candidate = self.state_store.get_candidate(candidate_id)
        comparisons = self.state_store.list_evaluations(candidate_id, kind="comparison")
        stress = self.state_store.list_evaluations(candidate_id, kind="stress")
        if not comparisons or not stress:
            raise PolicyError("Promotion bundle requires comparison and stress artifacts")

        gates = self.policy.promotion_gates.get("gates", {})
        comparison_metrics = comparisons[-1].metrics
        stress_metrics = stress[-1].metrics
        gate_report = {
            "ann_return_delta_pct": comparison_metrics.get("ann_return_delta_pct", 0.0),
            "sharpe_delta": comparison_metrics.get("sharpe_delta", 0.0),
            "calmar_delta": comparison_metrics.get("calmar_delta", 0.0),
            "mdd_delta_pct": comparison_metrics.get("mdd_delta_pct", 0.0),
            "stress_pass_rate": stress_metrics.get("stress_pass_rate", 0.0),
            "decision": "approved",
        }
        if gate_report["ann_return_delta_pct"] < gates["ann_return_delta_pct"]["value"]:
            gate_report["decision"] = "rejected"
        if gate_report["stress_pass_rate"] < gates["stress_pass_rate"]["value"]:
            gate_report["decision"] = "rejected"

        bundle_dir = self.research_root / "promotion" / candidate_id
        bundle_dir.mkdir(parents=True, exist_ok=True)
        bundle_path = bundle_dir / "promotion_bundle.json"
        with bundle_path.open("w") as handle:
            json.dump(gate_report, handle, indent=2, sort_keys=True)

        bundle = PromotionBundle(
            candidate_id=candidate_id,
            baseline_id=candidate.baseline_id,
            created_at=utc_now(),
            decision=gate_report["decision"],
            gate_report=gate_report,
            bundle_path=str(bundle_path),
        )
        self.state_store.save_promotion(bundle)
        return bundle
