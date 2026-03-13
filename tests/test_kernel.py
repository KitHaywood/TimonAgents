from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml

from timon_agents.grid_runner import run_grid_once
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
        manifest = self.load_manifest_raw(manifest_id, portfolios_dir=portfolios_dir)
        stop = manifest.get("risk", {}).get("stop", -0.04)
        trail = manifest.get("risk", {}).get("trail", -0.03)
        commission = manifest.get("engine", {}).get("commission_bps", 25)
        dates = pd.date_range("2020-01-01", periods=12, freq="ME")
        if manifest_id == "gen32":
            ann = 12.0
            sharpe = 1.1
            mdd = -8.0
            calmar = 1.5
            daily_return = 0.01
        else:
            ann = 13.0 + (0.04 + stop) * 400 + (0.03 + trail) * 300 - max(commission - 25, 0) * 0.05
            sharpe = 1.2 + (0.04 + stop) * 20 + (0.03 + trail) * 10 - max(commission - 25, 0) * 0.005
            mdd = -7.5 - max(0.0, (-0.03 - stop) * 50)
            calmar = 1.7 + (0.04 + stop) * 25 + (0.03 + trail) * 15
            daily_return = 0.011 + (0.04 + stop) * 0.01
        nav = [1_000_000]
        for _ in range(1, len(dates)):
            nav.append(nav[-1] * (1 + daily_return))
        daily = pd.DataFrame(
            {
                "date": dates,
                "nav": nav,
                "daily_return": [daily_return] * len(dates),
            }
        )
        metrics = {"ann_return_pct": round(ann, 2), "mdd_pct": round(mdd, 2), "sharpe": round(sharpe, 4), "calmar": round(calmar, 4), "n_trades": 120}
        return {"metrics": metrics, "daily": daily}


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
    assert "walk_forward_pass_rate" in stress.metrics

    comparison = kernel.compare_to_baseline(candidate.candidate_id)
    assert comparison.metrics["ann_return_delta_pct"] == 1.0

    critic = kernel.run_critic(candidate.candidate_id)
    assert critic.metrics["decision"] in {"promote_candidate", "hold_for_review"}

    summary = kernel.record_result(
        candidate.candidate_id,
        thesis={"statement": "Tighter gate improved ann return", "confidence": 0.62},
        next_actions=[{"type": "param_search", "optimizer": "ray_tune", "budget": 10}],
    )
    assert summary.portfolio_id == candidate.candidate_id

    promotion = kernel.open_promotion_pr(candidate.candidate_id)
    assert promotion.decision in {"approved", "rejected"}


def test_grid_run_once_respects_plan_budget(tmp_path: Path):
    policy = make_policy(tmp_path)
    store = StateStore(tmp_path / "workspace" / "agent_lab.db")
    project = StubProject(tmp_path / "signal_lab")
    kernel = AgentKernel(policy=policy, state_store=store, project=project)

    plan = {
        "name": "phase1_fox_boot",
        "baseline_id": "gen32",
        "level": {"code": "FOX", "phase": 1, "description": "test"},
        "search_plan": {
            "optimizer": "grid",
            "metric": "ann_return_pct",
            "mode": "max",
            "budget": 2,
            "bounds": [
                {"path": "risk.stop", "kind": "float", "low": -0.035, "high": -0.025},
                {"path": "risk.trail", "kind": "float", "low": -0.025, "high": -0.02},
            ],
        },
        "grid_values": {
            "risk.stop": [-0.035, -0.033, -0.03],
            "risk.trail": [-0.025, -0.023, -0.022],
        },
    }
    plan_path = tmp_path / "fox_boot.yaml"
    with plan_path.open("w") as handle:
        yaml.safe_dump(plan, handle, sort_keys=False)

    result = run_grid_once(kernel, plan_path)

    assert len(result["results"]) == 2
