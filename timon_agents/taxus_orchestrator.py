from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml


VALID_TAXUS_ROLES = frozenset({"FOX", "WOLF", "PANTHER", "TIGER"})


@dataclass(frozen=True, slots=True)
class TaxusToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class TaxusSessionRequest:
    role: str
    objective: str
    repo_root: Path
    taxus_root: Path
    agent_run_root: Path
    task_id: str
    author: str
    tool_calls: tuple[TaxusToolCall, ...] = ()
    budget: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TaxusSessionResult:
    ok: bool
    role: str
    session_id: str
    experiment_id: str
    run_dir: str
    task_envelope_path: str
    tool_calls_path: str
    operation_audit_path: str
    closeout_path: str
    tool_results: tuple[dict[str, Any], ...]
    issues: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "role": self.role,
            "session_id": self.session_id,
            "experiment_id": self.experiment_id,
            "run_dir": self.run_dir,
            "task_envelope_path": self.task_envelope_path,
            "tool_calls_path": self.tool_calls_path,
            "operation_audit_path": self.operation_audit_path,
            "closeout_path": self.closeout_path,
            "tool_results": list(self.tool_results),
            "issues": list(self.issues),
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, sort_keys=False)
    tmp.rename(path)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


def _load_taxus_modules(taxus_root: Path):
    src = taxus_root / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))

    from taxus.agent.experiment_namespace import make_namespace
    from taxus.agent.tool_facade import ToolCallDispatcher

    return make_namespace, ToolCallDispatcher


def _result_to_dict(result: Any) -> dict[str, Any]:
    if hasattr(result, "as_dict"):
        return result.as_dict()
    if hasattr(result, "as_json"):
        return json.loads(result.as_json())
    if isinstance(result, dict):
        return result
    return {"ok": False, "result": {}, "issues": [f"unsupported result type {type(result).__name__}"]}


def run_taxus_tool_session(request: TaxusSessionRequest) -> TaxusSessionResult:
    role = request.role.upper()
    if role not in VALID_TAXUS_ROLES:
        raise ValueError(f"Unknown Taxus role {request.role!r}. Valid roles: {sorted(VALID_TAXUS_ROLES)}")
    if not request.objective.strip():
        raise ValueError("objective is required")

    repo_root = request.repo_root.resolve()
    taxus_root = request.taxus_root.resolve()
    agent_run_root = request.agent_run_root.resolve()

    make_namespace, dispatcher_cls = _load_taxus_modules(taxus_root)
    namespace = make_namespace(role, agent_run_root=agent_run_root)
    run_dir = Path(namespace.scratch_root_rel)
    run_dir.mkdir(parents=True, exist_ok=True)

    task_envelope_path = run_dir / "task_envelope.yaml"
    tool_calls_path = run_dir / "tool_calls.jsonl"
    operation_audit_path = run_dir / "operation_audit.jsonl"
    closeout_path = run_dir / "closeout.yaml"

    envelope = {
        "contract_version": "timon_agents.taxus_task_envelope.v1",
        "created_at": _utc_now(),
        "role": role,
        "objective": request.objective,
        "task_id": request.task_id,
        "author": request.author,
        "repo_root": str(repo_root),
        "taxus_root": str(taxus_root),
        "agent_run_root": str(agent_run_root),
        "budget": request.budget or {},
        "namespace": namespace.as_dict(),
        "boundaries": {
            "taxus_owns_research_semantics": True,
            "timon_agents_owns_operational_state": True,
            "may_merge": False,
            "may_mutate_timondata": False,
        },
    }
    _write_yaml(task_envelope_path, envelope)
    _append_jsonl(operation_audit_path, {"event": "session.started", "at": _utc_now(), "namespace": namespace.as_dict()})

    dispatcher = dispatcher_cls(
        repo_root=repo_root,
        scratch_base=agent_run_root,
        task_id=request.task_id,
        author=request.author,
        namespace=namespace,
    )

    tool_results: list[dict[str, Any]] = []
    manifest_result = dispatcher.dispatch(
        "create_experiment_manifest",
        {
            "objective": request.objective,
            "mode": "scratch_experiment",
            "budget": request.budget or {},
        },
    )
    manifest_payload = _result_to_dict(manifest_result)
    tool_results.append(manifest_payload)
    _append_jsonl(tool_calls_path, {"at": _utc_now(), "name": "create_experiment_manifest", "arguments": {"objective": request.objective}, "result": manifest_payload})

    for call in request.tool_calls:
        _append_jsonl(operation_audit_path, {"event": "tool.dispatch", "at": _utc_now(), "name": call.name})
        result = dispatcher.dispatch(call.name, call.arguments)
        payload = _result_to_dict(result)
        tool_results.append(payload)
        _append_jsonl(tool_calls_path, {"at": _utc_now(), "name": call.name, "arguments": call.arguments, "result": payload})

    issues = tuple(
        issue.get("message", str(issue))
        for result in tool_results
        for issue in result.get("issues", [])
    )
    ok = all(bool(result.get("ok")) for result in tool_results)
    closeout = {
        "contract_version": "timon_agents.taxus_session_closeout.v1",
        "completed_at": _utc_now(),
        "status": "completed" if ok else "failed",
        "role": role,
        "objective": request.objective,
        "namespace": namespace.as_dict(),
        "tool_result_count": len(tool_results),
        "issues": list(issues),
        "boundaries": {
            "created_github_pr": False,
            "merged": False,
            "mutated_timondata": False,
        },
    }
    _write_yaml(closeout_path, closeout)
    _append_jsonl(operation_audit_path, {"event": "session.closed", "at": _utc_now(), "ok": ok, "issue_count": len(issues)})

    return TaxusSessionResult(
        ok=ok,
        role=role,
        session_id=namespace.session_id,
        experiment_id=namespace.experiment_id,
        run_dir=str(run_dir),
        task_envelope_path=str(task_envelope_path),
        tool_calls_path=str(tool_calls_path),
        operation_audit_path=str(operation_audit_path),
        closeout_path=str(closeout_path),
        tool_results=tuple(tool_results),
        issues=issues,
    )
