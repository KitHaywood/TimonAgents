from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class WorkerRole:
    name: str
    tools: list[str]
    approvals_required: list[str] = field(default_factory=list)


DEFAULT_WORKER_ROLES = {
    "planner": WorkerRole(
        name="planner",
        tools=["record_result", "compare_to_baseline"],
    ),
    "tuner": WorkerRole(
        name="tuner",
        tools=["create_candidate", "run_backtest", "run_stress_suite"],
    ),
    "critic": WorkerRole(
        name="critic",
        tools=["compare_to_baseline", "run_stress_suite", "record_result"],
    ),
    "data_scout": WorkerRole(
        name="data_scout",
        tools=["request_new_data"],
        approvals_required=["request_new_data"],
    ),
    "gatekeeper": WorkerRole(
        name="gatekeeper",
        tools=["open_promotion_pr"],
        approvals_required=["open_promotion_pr"],
    ),
}
