from __future__ import annotations

from timon_agents.search import ParameterBounds, SearchPlan, build_ray_tune_space, enumerate_grid


def test_enumerate_grid_respects_budget():
    plan = SearchPlan(
        optimizer="ray_tune",
        metric="ann_return_pct",
        mode="max",
        budget=2,
        bounds=[
            ParameterBounds(path="signal.mom_threshold", kind="float", low=0.0, high=0.2),
            ParameterBounds(path="risk.stop", kind="float", low=-0.08, high=-0.02),
        ],
    )
    patches = enumerate_grid(
        plan,
        {
            "signal.mom_threshold": [0.05, 0.10],
            "risk.stop": [-0.04, -0.05],
        },
    )
    assert len(patches) == 2
    assert patches[0]["signal"]["mom_threshold"] == 0.05


def test_build_ray_tune_space():
    plan = SearchPlan(
        optimizer="ray_tune",
        metric="ann_return_pct",
        mode="max",
        budget=10,
        bounds=[ParameterBounds(path="allocator.max_positions", kind="int", low=5, high=20)],
    )
    space = build_ray_tune_space(plan)
    assert space["allocator.max_positions"] == ("randint", 5, 20)
