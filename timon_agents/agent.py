from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .kernel import AgentKernel
from .policy import PolicyBundle, PolicyError
from .project import SignalLabProject
from .providers import LLMGateway


def load_dotenv(path: str | Path) -> None:
    env_path = Path(path)
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


@dataclass(slots=True)
class ProposedPatch:
    patch: dict[str, Any]
    rationale: str
    model: str
    provider: str


def build_patch_prompt(
    baseline_id: str,
    baseline_manifest: dict[str, Any],
    seed_patch: dict[str, Any],
    policy: PolicyBundle,
    prior_results: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    system = (
        "You are the planner/tuner for Timon Agent Lab. "
        "Return one bounded YAML/JSON manifest patch only. "
        "Do not mutate id, status, output, universe, fees, or file paths. "
        "Stay close to the seed patch and propose at most 3 leaf-value changes. "
        "Reply as JSON with keys: patch, rationale."
    )
    user = {
        "baseline_id": baseline_id,
        "allowed_sections": sorted(policy.allowed_manifest_sections),
        "baseline_manifest": baseline_manifest,
        "seed_patch": seed_patch,
        "guidance": {
            "goal": "Improve ann_return_pct and sharpe without giving back too much drawdown improvement",
            "current_best_region": "risk_tighter_stop",
            "max_leaf_changes": 3,
        },
        "prior_results": prior_results or [],
        "format_example": {
            "patch": {"risk": {"stop": -0.0375, "trail": -0.0275}},
            "rationale": "Slightly tighter than baseline, slightly looser than the first winning candidate.",
        },
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(user, indent=2, sort_keys=True)},
    ]


def parse_patch_response(raw: str, policy: PolicyBundle) -> ProposedPatch:
    payload = json.loads(raw)
    patch = payload.get("patch")
    rationale = payload.get("rationale", "")
    policy.check_patch(patch)
    return ProposedPatch(
        patch=patch,
        rationale=rationale,
        model=payload.get("model", ""),
        provider=payload.get("provider", ""),
    )


def ai_trial_run(
    *,
    kernel: AgentKernel,
    gateway: LLMGateway,
    model: str,
    baseline_id: str,
    seed_patch_file: str | Path,
) -> dict[str, Any]:
    baseline_manifest = kernel.project.load_manifest_raw(baseline_id)
    with open(seed_patch_file) as handle:
        seed_patch = yaml.safe_load(handle) or {}

    messages = build_patch_prompt(
        baseline_id=baseline_id,
        baseline_manifest=baseline_manifest,
        seed_patch=seed_patch,
        policy=kernel.policy,
    )
    response = gateway.complete(
        model=model,
        messages=messages,
        metadata={"baseline_id": baseline_id, "seed_patch_file": str(seed_patch_file)},
    )
    proposed = parse_patch_response(response["content"], kernel.policy)
    candidate = kernel.create_candidate(
        baseline_id,
        proposed.patch,
        metadata={
            "rationale": proposed.rationale,
            "seed_patch_file": str(seed_patch_file),
            "llm_provider": response.get("provider"),
            "llm_model": response.get("model"),
        },
    )
    backtest = kernel.run_backtest(candidate.candidate_id)
    stress = kernel.run_stress_suite(candidate.candidate_id)
    comparison = kernel.compare_to_baseline(candidate.candidate_id)
    state = kernel.record_result(
        candidate.candidate_id,
        thesis={
            "statement": proposed.rationale or f"AI trial run for {candidate.candidate_id}",
            "confidence": 0.55,
            "evidence_runs": [backtest.evaluation_id, stress.evaluation_id, comparison.evaluation_id],
        },
        next_actions=[
            {"type": "review_results", "candidate_id": candidate.candidate_id},
            {"type": "ai_followup", "baseline_id": baseline_id, "seed_patch_file": str(seed_patch_file)},
        ],
    )
    return {
        "llm_response": {
            "provider": response.get("provider"),
            "model": response.get("model"),
            "content": response.get("content"),
        },
        "candidate": candidate.to_dict(),
        "backtest": backtest.to_dict(),
        "stress": stress.to_dict(),
        "comparison": comparison.to_dict(),
        "research_state": state.to_dict(),
    }


def ai_batch_run(
    *,
    kernel: AgentKernel,
    gateway: LLMGateway,
    model: str,
    baseline_id: str,
    seed_patch_file: str | Path,
    iterations: int,
) -> list[dict[str, Any]]:
    history: list[dict[str, Any]] = []
    baseline_manifest = kernel.project.load_manifest_raw(baseline_id)
    with open(seed_patch_file) as handle:
        current_seed = yaml.safe_load(handle) or {}

    for _ in range(iterations):
        messages = build_patch_prompt(
            baseline_id=baseline_id,
            baseline_manifest=baseline_manifest,
            seed_patch=current_seed,
            policy=kernel.policy,
            prior_results=history[-3:],
        )
        response = gateway.complete(
            model=model,
            messages=messages,
            metadata={"baseline_id": baseline_id, "seed_patch_file": str(seed_patch_file)},
        )
        proposed = parse_patch_response(response["content"], kernel.policy)
        candidate = kernel.create_candidate(
            baseline_id,
            proposed.patch,
            metadata={
                "rationale": proposed.rationale,
                "seed_patch_file": str(seed_patch_file),
                "llm_provider": response.get("provider"),
                "llm_model": response.get("model"),
            },
        )
        backtest = kernel.run_backtest(candidate.candidate_id)
        stress = kernel.run_stress_suite(candidate.candidate_id)
        comparison = kernel.compare_to_baseline(candidate.candidate_id)
        result = {
            "llm_response": {
                "provider": response.get("provider"),
                "model": response.get("model"),
                "content": response.get("content"),
            },
            "candidate": candidate.to_dict(),
            "backtest": backtest.to_dict(),
            "stress": stress.to_dict(),
            "comparison": comparison.to_dict(),
        }
        history.append(
            {
                "candidate_id": candidate.candidate_id,
                "patch": proposed.patch,
                "rationale": proposed.rationale,
                "ann_return_delta_pct": comparison.metrics.get("ann_return_delta_pct"),
                "sharpe_delta": comparison.metrics.get("sharpe_delta"),
                "calmar_delta": comparison.metrics.get("calmar_delta"),
                "mdd_delta_pct": comparison.metrics.get("mdd_delta_pct"),
            }
        )
        current_seed = proposed.patch
        result["history_entry"] = history[-1]
        yield result
