from __future__ import annotations

from pathlib import Path

import yaml

from timon_agents.kernel import AgentKernel
from timon_agents.policy import PolicyBundle
from timon_agents.project import SignalLabProject
from timon_agents.state_store import StateStore


class StubProject(SignalLabProject):
    def __init__(self, tmp_root: Path):
        self.root = tmp_root
        self.portfolios_dir = tmp_root / "portfolios"
        self.portfolios_dir.mkdir(parents=True, exist_ok=True)
        baseline = {
            "id": "gen32",
            "name": "Gen32",
            "status": "live",
            "description": "baseline",
            "generation": 32,
            "signal": {"mode": "composite_v3", "weights": {"momentum": 0.5}},
            "allocator": {"type": "score_weighted"},
            "risk": {"stop": -0.04},
            "engine": {"start": "2020-01-01"},
            "fees": {},
            "output": {},
            "universe": {},
        }
        with (self.portfolios_dir / "gen32.yaml").open("w") as handle:
            yaml.safe_dump(baseline, handle, sort_keys=False)

    def run_portfolio(self, manifest_id: str, portfolios_dir: Path | None = None, end: str = "2099-12-31") -> dict:
        if manifest_id == "gen32":
            metrics = {"ann_return_pct": 12.0, "mdd_pct": -8.0, "sharpe": 1.1, "calmar": 1.5}
        else:
            metrics = {"ann_return_pct": 13.0, "mdd_pct": -7.5, "sharpe": 1.2, "calmar": 1.7}
        return {"metrics": metrics}


def make_policy(tmp_path: Path) -> PolicyBundle:
    policy = PolicyBundle.from_dir(Path(__file__).resolve().parent.parent / "policy")
    policy.constitution["workspace_root"] = str(tmp_path / "workspace")
    return policy


def test_candidate_lifecycle(tmp_path: Path):
    policy = make_policy(tmp_path)
    store = StateStore(tmp_path / "workspace" / "agent_lab.db")
    project = StubProject(tmp_path / "signal_lab")
    kernel = AgentKernel(policy=policy, state_store=store, project=project)

    candidate = kernel.create_candidate("gen32", {"signal": {"mom_threshold": 0.08}})
    assert candidate.candidate_id.startswith("gen32_cand_")

    backtest = kernel.run_backtest(candidate.candidate_id)
    assert backtest.metrics["ann_return_pct"] == 13.0

    stress = kernel.run_stress_suite(candidate.candidate_id)
    assert stress.metrics["stress_pass_rate"] == 1.0

    comparison = kernel.compare_to_baseline(candidate.candidate_id)
    assert comparison.metrics["ann_return_delta_pct"] == 1.0

    summary = kernel.record_result(
        candidate.candidate_id,
        thesis={"statement": "Tighter gate improved ann return", "confidence": 0.62},
        next_actions=[{"type": "param_search", "optimizer": "ray_tune", "budget": 10}],
    )
    assert summary.portfolio_id == candidate.candidate_id

    promotion = kernel.open_promotion_pr(candidate.candidate_id)
    assert promotion.decision == "approved"
