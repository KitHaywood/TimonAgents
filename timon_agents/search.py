from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Any


@dataclass(slots=True)
class ParameterBounds:
    path: str
    kind: str
    low: float | int | None = None
    high: float | int | None = None
    choices: list[Any] | None = None

    def validate(self, value: Any) -> None:
        if self.kind == "choice":
            if value not in (self.choices or []):
                raise ValueError(f"{value!r} not allowed for {self.path}")
            return
        if self.low is not None and value < self.low:
            raise ValueError(f"{value!r} is below lower bound for {self.path}")
        if self.high is not None and value > self.high:
            raise ValueError(f"{value!r} is above upper bound for {self.path}")


@dataclass(slots=True)
class SearchPlan:
    optimizer: str
    metric: str
    mode: str
    budget: int
    bounds: list[ParameterBounds]


def _set_path(target: dict[str, Any], dotted_path: str, value: Any) -> None:
    cursor = target
    parts = dotted_path.split(".")
    for part in parts[:-1]:
        cursor = cursor.setdefault(part, {})
    cursor[parts[-1]] = value


def enumerate_grid(plan: SearchPlan, grid_values: dict[str, list[Any]]) -> list[dict[str, Any]]:
    keys = list(grid_values)
    candidates: list[dict[str, Any]] = []
    bounds_map = {bound.path: bound for bound in plan.bounds}
    for combo in product(*(grid_values[key] for key in keys)):
        patch: dict[str, Any] = {}
        for key, value in zip(keys, combo):
            bounds_map[key].validate(value)
            _set_path(patch, key, value)
        candidates.append(patch)
        if len(candidates) >= plan.budget:
            break
    return candidates


def build_ray_tune_space(plan: SearchPlan) -> dict[str, tuple[str, Any, Any]]:
    space: dict[str, tuple[str, Any, Any]] = {}
    for bound in plan.bounds:
        if bound.kind == "choice":
            space[bound.path] = ("choice", bound.choices or [], None)
        elif bound.kind == "int":
            space[bound.path] = ("randint", bound.low, bound.high)
        else:
            space[bound.path] = ("uniform", bound.low, bound.high)
    return space
