from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .agent import build_patch_prompt, parse_patch_response
from .kernel import AgentKernel
from .logging_utils import log_event
from .models import canonical_patch_hash, utc_now
from .providers import LLMGateway
from .search import ParameterBounds


def current_snapshot_id() -> str:
    return f"prices_{datetime.now(timezone.utc).date().isoformat()}_close"


def load_runner_plan(path: str | Path) -> dict[str, Any]:
    with open(path) as handle:
        return yaml.safe_load(handle) or {}


def _nested_patch_from_values(values: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    for dotted_path, value in values.items():
        cursor = patch
        parts = dotted_path.split(".")
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[parts[-1]] = value
    return patch


def _sample_seed_patch(bounds: list[ParameterBounds]) -> dict[str, Any]:
    sampled: dict[str, Any] = {}
    for bound in bounds:
        if bound.kind == "choice":
            value = random.choice(bound.choices or [])
        elif bound.kind == "int":
            value = random.randint(int(bound.low), int(bound.high))
        else:
            value = round(random.uniform(float(bound.low), float(bound.high)), 4)
        bound.validate(value)
        sampled[bound.path] = value
    return _nested_patch_from_values(sampled)


def _candidate_seen(kernel: AgentKernel, baseline_id: str, snapshot_id: str, patch_hash: str) -> bool:
    for candidate in kernel.state_store.list_candidates(baseline_id=baseline_id):
        metadata = candidate.metadata or {}
        if metadata.get("data_snapshot_id") == snapshot_id and metadata.get("patch_hash") == patch_hash:
            return True
    return False


def remaining_llm_budget_gbp(kernel: AgentKernel) -> float:
    today = datetime.now(timezone.utc).date().isoformat()
    spent = kernel.state_store.sum_journal_field("llm.call", today, "actual_cost_gbp")
    if spent <= 0:
        spent = kernel.state_store.sum_journal_field("llm.call", today, "estimated_cost_gbp")
    daily = float(kernel.policy.constitution["budget"].get("max_daily_llm_gbp", 3.0))
    return round(max(daily - spent, 0.0), 4)


def run_continuous_cycle(
    kernel: AgentKernel,
    gateway: LLMGateway,
    model: str,
    plan_path: str | Path,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    plan = load_runner_plan(plan_path)
    baseline_id = plan["baseline_id"]
    snapshot_id = current_snapshot_id()
    per_call_cost = float(plan["runner"]["estimated_llm_call_gbp"])
    usd_to_gbp = float(kernel.policy.constitution["budget"].get("usd_to_gbp", 0.79))
    remaining = remaining_llm_budget_gbp(kernel)
    log_event(logger, "fox.cycle.start", runner=plan["name"], baseline_id=baseline_id, snapshot_id=snapshot_id, remaining_llm_budget_gbp=remaining)
    if remaining < per_call_cost:
        return {
            "runner": plan["name"],
            "level": plan["level"]["code"],
            "status": "budget_exhausted",
            "remaining_llm_budget_gbp": remaining,
            "required_llm_call_gbp": per_call_cost,
            "snapshot_id": snapshot_id,
        }

    bounds = [ParameterBounds(**bound) for bound in plan["search_plan"]["bounds"]]
    baseline_manifest = kernel.project.load_manifest_raw(baseline_id)
    tried_hashes: set[str] = set()
    proposed_patch: dict[str, Any] | None = None
    response_payload: dict[str, Any] | None = None
    started = time.perf_counter()

    for _ in range(8):
        seed_patch = _sample_seed_patch(bounds)
        messages = build_patch_prompt(
            baseline_id=baseline_id,
            baseline_manifest=baseline_manifest,
            seed_patch=seed_patch,
            policy=kernel.policy,
            prior_results=[],
        )
        response = gateway.complete(
            model=model,
            messages=messages,
            metadata={"baseline_id": baseline_id, "snapshot_id": snapshot_id, "runner": plan["name"]},
        )
        response_payload = response
        proposed = parse_patch_response(response["content"], kernel.policy)
        patch_hash = canonical_patch_hash(proposed.patch)
        if patch_hash in tried_hashes:
            continue
        tried_hashes.add(patch_hash)
        if not _candidate_seen(kernel, baseline_id, snapshot_id, patch_hash):
            proposed_patch = proposed.patch
            rationale = proposed.rationale
            break
    else:
        return {
            "runner": plan["name"],
            "level": plan["level"]["code"],
            "status": "no_novel_candidate_found",
            "snapshot_id": snapshot_id,
            "remaining_llm_budget_gbp": remaining,
        }

    patch_hash = canonical_patch_hash(proposed_patch)
    usage = response_payload.get("usage", {}) if response_payload else {}
    actual_cost_usd = response_payload.get("actual_cost_usd") if response_payload else None
    actual_cost_gbp = round(actual_cost_usd * usd_to_gbp, 6) if actual_cost_usd is not None else 0.0
    kernel.state_store.append_journal(
        "llm.call",
        {
            "runner": plan["name"],
            "model": model,
            "estimated_cost_gbp": per_call_cost,
            "actual_cost_usd": actual_cost_usd or 0.0,
            "actual_cost_gbp": actual_cost_gbp,
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "snapshot_id": snapshot_id,
        },
        utc_now(),
    )
    candidate = kernel.create_candidate(
        baseline_id,
        proposed_patch,
        metadata={
            "runner": plan["name"],
            "level": plan["level"]["code"],
            "data_snapshot_id": snapshot_id,
            "patch_hash": patch_hash,
            "rationale": rationale,
            "llm_provider": response_payload.get("provider") if response_payload else "",
            "llm_model": response_payload.get("model") if response_payload else model,
        },
    )
    log_event(
        logger,
        "fox.candidate.start",
        runner=plan["name"],
        candidate_id=candidate.candidate_id,
        snapshot_id=snapshot_id,
        patch=proposed_patch,
        rationale=rationale,
        llm_usage=usage,
        llm_actual_cost_gbp=actual_cost_gbp,
    )
    backtest_started = time.perf_counter()
    backtest = kernel.run_backtest(candidate.candidate_id)
    log_event(
        logger,
        "fox.candidate.backtest.complete",
        runner=plan["name"],
        candidate_id=candidate.candidate_id,
        snapshot_id=snapshot_id,
        step_elapsed_seconds=round(time.perf_counter() - backtest_started, 2),
        candidate_elapsed_seconds=round(time.perf_counter() - started, 2),
        ann_return_pct=backtest.metrics.get("ann_return_pct"),
        sharpe=backtest.metrics.get("sharpe"),
        diagnostics=backtest.notes,
    )
    stress_started = time.perf_counter()
    stress = kernel.run_stress_suite(candidate.candidate_id)
    log_event(
        logger,
        "fox.candidate.stress.complete",
        runner=plan["name"],
        candidate_id=candidate.candidate_id,
        snapshot_id=snapshot_id,
        step_elapsed_seconds=round(time.perf_counter() - stress_started, 2),
        candidate_elapsed_seconds=round(time.perf_counter() - started, 2),
        stress_pass_rate=stress.metrics.get("stress_pass_rate"),
        walk_forward_pass_rate=stress.metrics.get("walk_forward_pass_rate"),
        sensitivity_pass=stress.metrics.get("sensitivity_pass"),
        diagnostics=stress.notes,
    )
    comparison_started = time.perf_counter()
    comparison = kernel.compare_to_baseline(candidate.candidate_id)
    elapsed = round(time.perf_counter() - started, 2)
    result = {
        "runner": plan["name"],
        "level": plan["level"]["code"],
        "status": "candidate_evaluated",
        "snapshot_id": snapshot_id,
        "remaining_llm_budget_gbp": remaining_llm_budget_gbp(kernel),
        "llm_usage": usage,
        "llm_actual_cost_usd": actual_cost_usd,
        "llm_actual_cost_gbp": actual_cost_gbp,
        "elapsed_seconds": elapsed,
        "candidate": candidate.to_dict(),
        "backtest": backtest.to_dict(),
        "stress": stress.to_dict(),
        "comparison": comparison.to_dict(),
    }
    log_event(
        logger,
        "fox.cycle.complete",
        runner=plan["name"],
        candidate_id=candidate.candidate_id,
        snapshot_id=snapshot_id,
        elapsed_seconds=elapsed,
        comparison_step_elapsed_seconds=round(time.perf_counter() - comparison_started, 2),
        remaining_llm_budget_gbp=result["remaining_llm_budget_gbp"],
        llm_usage=usage,
        llm_actual_cost_gbp=actual_cost_gbp,
        ann_return_delta_pct=comparison.metrics.get("ann_return_delta_pct"),
        sharpe_delta=comparison.metrics.get("sharpe_delta"),
    )
    return result


def run_continuous_loop(
    kernel: AgentKernel,
    gateway: LLMGateway,
    model: str,
    plan_path: str | Path,
    sleep_seconds: int,
    max_cycles: int,
    logger: logging.Logger | None = None,
) -> None:
    cycles = 0
    while True:
        run_continuous_cycle(kernel, gateway, model, plan_path, logger=logger)
        cycles += 1
        if max_cycles and cycles >= max_cycles:
            return
        time.sleep(sleep_seconds)
