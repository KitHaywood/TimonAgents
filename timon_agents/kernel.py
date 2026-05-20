from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import yaml

from .analytics import compute_metrics_from_daily, daily_return_correlation, split_walk_forward_windows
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
    """Deterministic tool surface for governed TimonSignalEngine agent workers."""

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

    def _candidate_manifest(self, candidate_id: str) -> tuple[CandidateRecord, dict[str, Any]]:
        candidate = self.state_store.get_candidate(candidate_id)
        with open(candidate.manifest_path) as handle:
            manifest = yaml.safe_load(handle) or {}
        return candidate, manifest

    def _stress_record_is_legacy(self, record: EvaluationRecord) -> bool:
        required = {"walk_forward_pass_rate", "sensitivity_pass", "redundancy_pass", "critic_flags"}
        return not required.issubset(set(record.metrics.keys()))

    def _json_safe(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(k): self._json_safe(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._json_safe(v) for v in value]
        if hasattr(value, "item"):
            try:
                return value.item()
            except Exception:
                pass
        return value

    def _result_diagnostics(self, result: dict[str, Any]) -> dict[str, Any]:
        diagnostics = result.get("_agent_diagnostics", {})
        if not isinstance(diagnostics, dict):
            return {}
        return diagnostics

    def _diagnostic_notes(self, result: dict[str, Any]) -> str:
        diagnostics = self._result_diagnostics(result)
        warning_counts = diagnostics.get("warning_counts") or {}
        warning_total = diagnostics.get("warning_total", 0)
        suppressed_lines = diagnostics.get("suppressed_output_lines", 0)
        if not warning_total and not suppressed_lines:
            return ""
        return json.dumps(
            {
                "warning_total": warning_total,
                "warning_counts": warning_counts,
                "suppressed_output_lines": suppressed_lines,
            },
            sort_keys=True,
        )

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
            notes=self._diagnostic_notes(result),
        )
        self.state_store.save_evaluation(record)
        return record

    def run_stress_suite(self, candidate_id: str) -> EvaluationRecord:
        self.policy.check_tool_allowed("run_stress_suite")
        baseline = self.state_store.get_candidate(candidate_id)
        prior = self.state_store.list_evaluations(candidate_id, kind="backtest")
        if not prior:
            raise PolicyError("Stress suite requires a recorded backtest first")
        candidate, manifest = self._candidate_manifest(candidate_id)
        candidate_result = self.project.run_manifest(manifest)
        baseline_result = self.project.run_portfolio(candidate.baseline_id)
        baseline_manifest = self.project.load_manifest_raw(candidate.baseline_id)
        metrics = prior[-1].metrics
        base_commission = manifest.get("engine", {}).get("commission_bps", 25)
        baseline_commission = baseline_manifest.get("engine", {}).get("commission_bps", 25)

        cost_manifest = json.loads(json.dumps(manifest))
        cost_manifest.setdefault("engine", {})["commission_bps"] = base_commission + 10
        cost_result = self.project.run_manifest(cost_manifest)

        slippage_manifest = json.loads(json.dumps(manifest))
        slippage_manifest.setdefault("engine", {})["commission_bps"] = base_commission + 25
        slippage_result = self.project.run_manifest(slippage_manifest)

        baseline_cost_manifest = json.loads(json.dumps(baseline_manifest))
        baseline_cost_manifest.setdefault("engine", {})["commission_bps"] = baseline_commission + 10
        baseline_cost_result = self.project.run_manifest(baseline_cost_manifest)

        baseline_slippage_manifest = json.loads(json.dumps(baseline_manifest))
        baseline_slippage_manifest.setdefault("engine", {})["commission_bps"] = baseline_commission + 25
        baseline_slippage_result = self.project.run_manifest(baseline_slippage_manifest)

        stop = manifest.get("risk", {}).get("stop")
        trail = manifest.get("risk", {}).get("trail")
        sensitivity_runs = []
        for delta in (-0.002, 0.002):
            sensitivity_manifest = json.loads(json.dumps(manifest))
            sensitivity_manifest.setdefault("risk", {})
            if stop is not None:
                sensitivity_manifest["risk"]["stop"] = round(stop + delta, 4)
            if trail is not None:
                sensitivity_manifest["risk"]["trail"] = round(trail + delta, 4)
            sensitivity_runs.append(self.project.run_manifest(sensitivity_manifest))

        walk_forward_metrics = [
            compute_metrics_from_daily(window)
            for window in split_walk_forward_windows(candidate_result["daily"], windows=3)
        ]
        walk_forward_passes = [
            metrics_slice["ann_return_pct"] > 0 and metrics_slice["mdd_pct"] >= -20.0
            for metrics_slice in walk_forward_metrics
        ]
        sensitivity_ann_deltas = [
            round(run["metrics"].get("ann_return_pct", 0.0) - metrics.get("ann_return_pct", 0.0), 4)
            for run in sensitivity_runs
        ]
        sensitivity_calmar_deltas = [
            round(run["metrics"].get("calmar", 0.0) - metrics.get("calmar", 0.0), 4)
            for run in sensitivity_runs
        ]
        baseline_corr = daily_return_correlation(candidate_result["daily"], baseline_result["daily"])
        trades_per_year = round(
            metrics.get("n_trades", 0.0) / max(len(candidate_result["daily"]) / 252.0, 1 / 252.0),
            2,
        )
        cost_ann_delta = round(cost_result["metrics"].get("ann_return_pct", 0.0) - metrics.get("ann_return_pct", 0.0), 4)
        baseline_cost_ann_delta = round(
            baseline_cost_result["metrics"].get("ann_return_pct", 0.0) - baseline_result["metrics"].get("ann_return_pct", 0.0),
            4,
        )
        slippage_ann_delta = round(
            slippage_result["metrics"].get("ann_return_pct", 0.0) - metrics.get("ann_return_pct", 0.0),
            4,
        )
        baseline_slippage_ann_delta = round(
            baseline_slippage_result["metrics"].get("ann_return_pct", 0.0)
            - baseline_result["metrics"].get("ann_return_pct", 0.0),
            4,
        )
        cost_pass = cost_ann_delta >= baseline_cost_ann_delta - 0.5
        slippage_pass = slippage_ann_delta >= baseline_slippage_ann_delta - 0.5
        walk_forward_pass_rate = round(sum(1 for passed in walk_forward_passes if passed) / max(len(walk_forward_passes), 1), 4)
        walk_forward_pass = walk_forward_pass_rate >= 0.67
        sensitivity_pass = min(sensitivity_ann_deltas or [0.0]) > -2.5 and min(sensitivity_calmar_deltas or [0.0]) > -1.0
        redundancy_pass = baseline_corr < 0.995
        critic_flags = {
            "cost_pass": cost_pass,
            "slippage_pass": slippage_pass,
            "walk_forward_pass": walk_forward_pass,
            "sensitivity_pass": sensitivity_pass,
            "redundancy_pass": redundancy_pass,
        }
        stress_pass_rate = round(sum(1 for passed in critic_flags.values() if passed) / len(critic_flags), 4)
        stress_metrics = self._json_safe({
            "base_ann_return_pct": metrics.get("ann_return_pct"),
            "base_mdd_pct": metrics.get("mdd_pct"),
            "cost_ann_delta_pct": cost_ann_delta,
            "baseline_cost_ann_delta_pct": baseline_cost_ann_delta,
            "slippage_ann_delta_pct": slippage_ann_delta,
            "baseline_slippage_ann_delta_pct": baseline_slippage_ann_delta,
            "cost_perturbation_pass": cost_pass,
            "slippage_perturbation_pass": slippage_pass,
            "walk_forward_metrics": walk_forward_metrics,
            "walk_forward_pass_rate": walk_forward_pass_rate,
            "walk_forward_pass": walk_forward_pass,
            "sensitivity_ann_deltas": sensitivity_ann_deltas,
            "sensitivity_calmar_deltas": sensitivity_calmar_deltas,
            "sensitivity_pass": sensitivity_pass,
            "baseline_daily_return_corr": round(baseline_corr, 4),
            "redundancy_pass": redundancy_pass,
            "trades_per_year": trades_per_year,
            "stress_pass_rate": stress_pass_rate,
            "critic_flags": critic_flags,
        })
        diagnostic_runs = [
            candidate_result,
            baseline_result,
            cost_result,
            slippage_result,
            baseline_cost_result,
            baseline_slippage_result,
            *sensitivity_runs,
        ]
        combined_warning_counts: dict[str, int] = {}
        warning_total = 0
        suppressed_output_lines = 0
        for result in diagnostic_runs:
            diagnostics = self._result_diagnostics(result)
            warning_total += int(diagnostics.get("warning_total", 0) or 0)
            suppressed_output_lines += int(diagnostics.get("suppressed_output_lines", 0) or 0)
            for ticker, count in (diagnostics.get("warning_counts") or {}).items():
                combined_warning_counts[ticker] = combined_warning_counts.get(ticker, 0) + int(count)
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
            notes=json.dumps(
                {
                    "warning_total": warning_total,
                    "warning_counts": combined_warning_counts,
                    "suppressed_output_lines": suppressed_output_lines,
                },
                sort_keys=True,
            ),
        )
        self.state_store.save_evaluation(record)
        return record

    def run_critic(self, candidate_id: str) -> EvaluationRecord:
        self.policy.check_tool_allowed("run_stress_suite")
        comparisons = self.state_store.list_evaluations(candidate_id, kind="comparison")
        stress = self.state_store.list_evaluations(candidate_id, kind="stress")
        if not comparisons or not stress:
            raise PolicyError("Critic review requires comparison and stress artifacts")
        if self._stress_record_is_legacy(stress[-1]):
            stress = [self.run_stress_suite(candidate_id)]

        comparison = comparisons[-1].metrics
        stress_metrics = stress[-1].metrics
        decision = "promote_candidate"
        concerns: list[str] = []
        if comparison.get("ann_return_delta_pct", 0.0) <= 0:
            concerns.append("ann_return_delta_non_positive")
        if comparison.get("sharpe_delta", 0.0) <= 0:
            concerns.append("sharpe_delta_non_positive")
        if not stress_metrics.get("walk_forward_pass", False):
            concerns.append("walk_forward_failed")
        if not stress_metrics.get("sensitivity_pass", False):
            concerns.append("sensitivity_failed")
        if not stress_metrics.get("redundancy_pass", False):
            concerns.append("too_correlated_with_baseline")
        if concerns:
            decision = "hold_for_review"

        critic_metrics = {
            "decision": decision,
            "concerns": concerns,
            "summary": (
                "Candidate improved baseline on return, Sharpe, and drawdown."
                if not concerns
                else "Candidate has unresolved concerns and should remain in sandbox."
            ),
        }
        artifact_dir = self.research_root / "evaluations" / candidate_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = artifact_dir / "critic_review.json"
        with artifact_path.open("w") as handle:
            json.dump(critic_metrics, handle, indent=2, sort_keys=True)

        record = EvaluationRecord(
            evaluation_id=f"critic_{uuid.uuid4().hex[:10]}",
            candidate_id=candidate_id,
            baseline_id=self.state_store.get_candidate(candidate_id).baseline_id,
            kind="critic",
            metrics=critic_metrics,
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
            notes=self._diagnostic_notes(baseline_result),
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
        critic = self.state_store.list_evaluations(candidate_id, kind="critic")
        if not comparisons or not stress:
            raise PolicyError("Promotion bundle requires comparison and stress artifacts")
        if self._stress_record_is_legacy(stress[-1]):
            stress = [self.run_stress_suite(candidate_id)]
            critic = []
        if not critic:
            critic_record = self.run_critic(candidate_id)
            critic = [critic_record]

        gates = self.policy.promotion_gates.get("gates", {})
        comparison_metrics = comparisons[-1].metrics
        stress_metrics = stress[-1].metrics
        critic_metrics = critic[-1].metrics
        rejection_reasons: list[str] = []
        gate_report = {
            "ann_return_delta_pct": comparison_metrics.get("ann_return_delta_pct", 0.0),
            "sharpe_delta": comparison_metrics.get("sharpe_delta", 0.0),
            "calmar_delta": comparison_metrics.get("calmar_delta", 0.0),
            "mdd_delta_pct": comparison_metrics.get("mdd_delta_pct", 0.0),
            "stress_pass_rate": stress_metrics.get("stress_pass_rate", 0.0),
            "walk_forward_pass_rate": stress_metrics.get("walk_forward_pass_rate", 0.0),
            "sensitivity_pass": stress_metrics.get("sensitivity_pass", False),
            "redundancy_pass": stress_metrics.get("redundancy_pass", False),
            "critic_decision": critic_metrics.get("decision"),
            "cost_perturbation_pass": stress_metrics.get("cost_perturbation_pass", False),
            "slippage_perturbation_pass": stress_metrics.get("slippage_perturbation_pass", False),
            "decision": "approved",
            "rejection_reasons": rejection_reasons,
        }
        if gate_report["ann_return_delta_pct"] < gates["ann_return_delta_pct"]["value"]:
            gate_report["decision"] = "rejected"
            rejection_reasons.append("ann_return_delta_below_gate")
        if gate_report["sharpe_delta"] < gates["sharpe_delta"]["value"]:
            gate_report["decision"] = "rejected"
            rejection_reasons.append("sharpe_delta_below_gate")
        if gate_report["calmar_delta"] < gates["calmar_delta"]["value"]:
            gate_report["decision"] = "rejected"
            rejection_reasons.append("calmar_delta_below_gate")
        if gate_report["mdd_delta_pct"] < gates["mdd_delta_pct"]["value"]:
            gate_report["decision"] = "rejected"
            rejection_reasons.append("mdd_delta_pct_below_gate")
        if not gate_report["sensitivity_pass"] or not gate_report["redundancy_pass"]:
            gate_report["decision"] = "rejected"
            if not gate_report["sensitivity_pass"]:
                rejection_reasons.append("sensitivity_failed")
            if not gate_report["redundancy_pass"]:
                rejection_reasons.append("redundancy_failed")
        if gate_report["walk_forward_pass_rate"] < 0.67:
            gate_report["decision"] = "rejected"
            rejection_reasons.append("walk_forward_failed")
        if gate_report["critic_decision"] != "promote_candidate":
            gate_report["decision"] = "rejected"
            rejection_reasons.append("critic_not_promotable")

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
