from __future__ import annotations

import csv
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .kernel import AgentKernel
from .logging_utils import log_event
from .search import ParameterBounds, SearchPlan, enumerate_grid


def _utc_date() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def load_grid_plan(path: str | Path) -> dict[str, Any]:
    with open(path) as handle:
        return yaml.safe_load(handle) or {}


def build_search_plan(raw: dict[str, Any]) -> SearchPlan:
    return SearchPlan(
        optimizer=raw["optimizer"],
        metric=raw["metric"],
        mode=raw["mode"],
        budget=raw["budget"],
        bounds=[ParameterBounds(**bound) for bound in raw.get("bounds", [])],
    )


def run_grid_once(kernel: AgentKernel, plan_path: str | Path, logger: logging.Logger | None = None) -> dict[str, Any]:
    raw = load_grid_plan(plan_path)
    baseline_id = raw["baseline_id"]
    search_plan = build_search_plan(raw["search_plan"])
    patches = enumerate_grid(search_plan, raw["grid_values"])
    date_prefix = _utc_date()
    daily_budget = kernel.policy.constitution["budget"]["max_daily_backtests"]
    already_run = kernel.state_store.count_journal_events("candidate.created", date_prefix)
    remaining_daily_budget = max(daily_budget - already_run, 0)
    candidate_budget = min(search_plan.budget, len(patches), remaining_daily_budget)

    results = []
    total_started = time.perf_counter()
    log_event(
        logger,
        "grid.run.start",
        runner=raw["name"],
        baseline_id=baseline_id,
        total_grid_combinations=len(patches),
        candidate_budget=candidate_budget,
        remaining_daily_budget=remaining_daily_budget,
    )
    for index, patch in enumerate(patches[:candidate_budget], start=1):
        if already_run >= daily_budget:
            break
        candidate_started = time.perf_counter()
        log_event(
            logger,
            "grid.candidate.start",
            runner=raw["name"],
            candidate_index=index,
            candidate_budget=candidate_budget,
            patch=patch,
        )
        candidate = kernel.create_candidate(
            baseline_id,
            patch,
            metadata={"runner": raw["name"], "level": raw["level"]["code"], "mode": "background_grid"},
        )
        backtest_started = time.perf_counter()
        backtest = kernel.run_backtest(candidate.candidate_id)
        log_event(
            logger,
            "grid.candidate.backtest.complete",
            runner=raw["name"],
            candidate_id=candidate.candidate_id,
            step_elapsed_seconds=round(time.perf_counter() - backtest_started, 2),
            candidate_elapsed_seconds=round(time.perf_counter() - candidate_started, 2),
            ann_return_pct=backtest.metrics.get("ann_return_pct"),
            sharpe=backtest.metrics.get("sharpe"),
            diagnostics=backtest.notes,
        )
        stress_started = time.perf_counter()
        stress = kernel.run_stress_suite(candidate.candidate_id)
        log_event(
            logger,
            "grid.candidate.stress.complete",
            runner=raw["name"],
            candidate_id=candidate.candidate_id,
            step_elapsed_seconds=round(time.perf_counter() - stress_started, 2),
            candidate_elapsed_seconds=round(time.perf_counter() - candidate_started, 2),
            stress_pass_rate=stress.metrics.get("stress_pass_rate"),
            walk_forward_pass_rate=stress.metrics.get("walk_forward_pass_rate"),
            sensitivity_pass=stress.metrics.get("sensitivity_pass"),
            diagnostics=stress.notes,
        )
        comparison_started = time.perf_counter()
        comparison = kernel.compare_to_baseline(candidate.candidate_id)
        results.append(
            {
                "candidate_id": candidate.candidate_id,
                "patch": patch,
                "ann_return_delta_pct": comparison.metrics.get("ann_return_delta_pct"),
                "sharpe_delta": comparison.metrics.get("sharpe_delta"),
                "calmar_delta": comparison.metrics.get("calmar_delta"),
                "mdd_delta_pct": comparison.metrics.get("mdd_delta_pct"),
                "stress_pass_rate": stress.metrics.get("stress_pass_rate"),
            }
        )
        log_event(
            logger,
            "grid.candidate.complete",
            runner=raw["name"],
            candidate_index=index,
            candidate_budget=candidate_budget,
            candidate_id=candidate.candidate_id,
            step_elapsed_seconds=round(time.perf_counter() - comparison_started, 2),
            candidate_elapsed_seconds=round(time.perf_counter() - candidate_started, 2),
            ann_return_delta_pct=comparison.metrics.get("ann_return_delta_pct"),
            sharpe_delta=comparison.metrics.get("sharpe_delta"),
            calmar_delta=comparison.metrics.get("calmar_delta"),
            diagnostics=comparison.notes,
        )
        already_run += 1

    out_dir = kernel.policy.workspace_root / "research" / "grid_runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = out_dir / f"{raw['name']}_{stamp}.json"
    csv_path = out_dir / f"{raw['name']}_{stamp}.csv"
    with json_path.open("w") as handle:
        json.dump(results, handle, indent=2)
    if results:
        with csv_path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(results[0].keys()))
            writer.writeheader()
            writer.writerows(results)
    result = {
        "plan": raw["name"],
        "level": raw["level"]["code"],
        "baseline_id": baseline_id,
        "results_json": str(json_path),
        "results_csv": str(csv_path) if results else "",
        "results": results,
        "budget_remaining": max(daily_budget - already_run, 0),
    }
    log_event(
        logger,
        "grid.run.complete",
        runner=raw["name"],
        elapsed_seconds=round(time.perf_counter() - total_started, 2),
        candidates_evaluated=len(results),
        results_json=str(json_path),
    )
    return result


def run_grid_loop(
    kernel: AgentKernel,
    plan_path: str | Path,
    sleep_seconds: int,
    max_cycles: int,
    logger: logging.Logger | None = None,
) -> None:
    cycles = 0
    while True:
        run_grid_once(kernel, plan_path, logger=logger)
        cycles += 1
        if max_cycles and cycles >= max_cycles:
            return
        time.sleep(sleep_seconds)
