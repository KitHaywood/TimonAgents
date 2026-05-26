from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from timon_agents import taxus_orchestrator
from timon_agents.taxus_orchestrator import (
    StaticTaxusToolGateway,
    TaxusAgentTurn,
    TaxusSessionRequest,
    TaxusToolCall,
    run_taxus_agent_session,
    run_taxus_tool_session,
)


@dataclass(frozen=True)
class FakeNamespace:
    role: str
    agent_run_root: str
    agent_id: str = "fox"
    session_id: str = "agent_FOX_20260526T000000Z_fake0000"
    experiment_id: str = "exp_fake0000"
    idempotency_key: str = "fake-idempotency-key"

    @property
    def scratch_root_rel(self) -> Path:
        return Path(self.agent_run_root) / self.agent_id / self.session_id / self.experiment_id

    def as_dict(self) -> dict[str, str]:
        return {
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "experiment_id": self.experiment_id,
            "idempotency_key": self.idempotency_key,
            "role": self.role,
            "agent_run_root": self.agent_run_root,
        }


class FakeToolResult:
    def __init__(self, ok: bool, name: str, result: dict[str, Any], issues: list[dict[str, str]] | None = None) -> None:
        self.ok = ok
        self.name = name
        self.result = result
        self.issues = issues or []

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "tool_name": self.name, "result": self.result, "issues": self.issues}


class FakeDispatcher:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    def dispatch(self, name: str, arguments: dict[str, Any]) -> FakeToolResult:
        if name == "create_experiment_manifest":
            namespace = self.kwargs["namespace"]
            manifest_path = Path(namespace.scratch_root_rel) / "experiment_manifest.yaml"
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text("contract_version: fake\n", encoding="utf-8")
        return FakeToolResult(True, name, {"arguments": arguments})


def test_taxus_tool_session_writes_operational_state_outside_taxus(tmp_path, monkeypatch):
    repo_root = tmp_path / "TimonResearchLab"
    taxus_root = repo_root / "Taxus"
    agent_run_root = tmp_path / "TimonAgents" / "runs"

    def fake_loader(_taxus_root: Path):
        def make_namespace(role: str, agent_run_root: Path):
            return FakeNamespace(role=role, agent_run_root=str(agent_run_root), agent_id=role.lower())

        return make_namespace, FakeDispatcher, [{"type": "function", "function": {"name": "get_experiment_manifest"}}]

    monkeypatch.setattr(taxus_orchestrator, "_load_taxus_modules", fake_loader)

    result = run_taxus_tool_session(
        TaxusSessionRequest(
            role="FOX",
            objective="Inspect existing Taxus sweep behavior.",
            repo_root=repo_root,
            taxus_root=taxus_root,
            agent_run_root=agent_run_root,
            task_id="fox_test",
            author="tester",
            tool_calls=(TaxusToolCall(name="get_experiment_manifest", arguments={}),),
        )
    )

    assert result.ok
    run_dir = Path(result.run_dir)
    assert agent_run_root in run_dir.parents
    assert not (repo_root / "Taxus" / "agent_scratch").exists()
    assert Path(result.task_envelope_path).exists()
    assert Path(result.tool_calls_path).exists()
    assert Path(result.operation_audit_path).exists()
    assert Path(result.closeout_path).exists()

    envelope = yaml.safe_load(Path(result.task_envelope_path).read_text(encoding="utf-8"))
    assert envelope["boundaries"]["timon_agents_owns_operational_state"] is True
    assert envelope["boundaries"]["taxus_owns_research_semantics"] is True

    tool_lines = Path(result.tool_calls_path).read_text(encoding="utf-8").strip().splitlines()
    assert len(tool_lines) == 2


def test_taxus_tool_session_rejects_unknown_role(tmp_path):
    request = TaxusSessionRequest(
        role="BADGER",
        objective="x",
        repo_root=tmp_path / "repo",
        taxus_root=tmp_path / "repo" / "Taxus",
        agent_run_root=tmp_path / "runs",
        task_id="bad",
        author="tester",
    )
    try:
        run_taxus_tool_session(request)
    except ValueError as exc:
        assert "Unknown Taxus role" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_taxus_agent_session_runs_static_tool_loop(tmp_path, monkeypatch):
    repo_root = tmp_path / "TimonResearchLab"
    taxus_root = repo_root / "Taxus"
    agent_run_root = tmp_path / "TimonAgents" / "runs"

    def fake_loader(_taxus_root: Path):
        def make_namespace(role: str, agent_run_root: Path):
            return FakeNamespace(role=role, agent_run_root=str(agent_run_root), agent_id=role.lower())

        return make_namespace, FakeDispatcher, [{"type": "function", "function": {"name": "get_experiment_manifest"}}]

    monkeypatch.setattr(taxus_orchestrator, "_load_taxus_modules", fake_loader)
    gateway = StaticTaxusToolGateway(
        (
            TaxusAgentTurn(
                tool_calls=(
                    TaxusToolCall(name="get_experiment_manifest", arguments={}, call_id="call_1"),
                )
            ),
            TaxusAgentTurn(final_response="Done."),
        )
    )

    result = run_taxus_agent_session(
        TaxusSessionRequest(
            role="FOX",
            objective="Inspect existing Taxus sweep behavior.",
            repo_root=repo_root,
            taxus_root=taxus_root,
            agent_run_root=agent_run_root,
            task_id="fox_test",
            author="tester",
        ),
        gateway=gateway,
        model="static-taxus",
        max_turns=3,
    )

    assert result.ok
    closeout = yaml.safe_load(Path(result.closeout_path).read_text(encoding="utf-8"))
    assert closeout["final_response"] == "Done."
    assert closeout["turns_used"] == 2
    assert closeout["boundaries"]["merged"] is False
    tool_lines = Path(result.tool_calls_path).read_text(encoding="utf-8").strip().splitlines()
    assert len(tool_lines) == 2


def test_taxus_agent_session_records_budget_exhaustion(tmp_path, monkeypatch):
    repo_root = tmp_path / "TimonResearchLab"
    taxus_root = repo_root / "Taxus"
    agent_run_root = tmp_path / "TimonAgents" / "runs"

    def fake_loader(_taxus_root: Path):
        def make_namespace(role: str, agent_run_root: Path):
            return FakeNamespace(role=role, agent_run_root=str(agent_run_root), agent_id=role.lower())

        return make_namespace, FakeDispatcher, [{"type": "function", "function": {"name": "get_experiment_manifest"}}]

    monkeypatch.setattr(taxus_orchestrator, "_load_taxus_modules", fake_loader)
    gateway = StaticTaxusToolGateway(
        (
            TaxusAgentTurn(
                tool_calls=(TaxusToolCall(name="get_experiment_manifest", arguments={}, call_id="call_1"),)
            ),
        )
    )

    result = run_taxus_agent_session(
        TaxusSessionRequest(
            role="FOX",
            objective="Inspect existing Taxus sweep behavior.",
            repo_root=repo_root,
            taxus_root=taxus_root,
            agent_run_root=agent_run_root,
            task_id="fox_test",
            author="tester",
        ),
        gateway=gateway,
        model="static-taxus",
        max_turns=1,
    )

    assert not result.ok
    assert any("max_turns" in issue for issue in result.issues)
