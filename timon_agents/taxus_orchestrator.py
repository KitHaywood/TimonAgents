from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import yaml


VALID_TAXUS_ROLES = frozenset({"FOX", "WOLF", "PANTHER", "TIGER"})


@dataclass(frozen=True, slots=True)
class TaxusToolCall:
    name: str
    arguments: dict[str, Any]
    call_id: str = ""


@dataclass(frozen=True, slots=True)
class TaxusAgentTurn:
    final_response: str = ""
    tool_calls: tuple[TaxusToolCall, ...] = ()
    raw: dict[str, Any] | None = None


class TaxusToolGateway(Protocol):
    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        metadata: dict[str, Any] | None = None,
    ) -> TaxusAgentTurn:
        ...


class StaticTaxusToolGateway:
    """Deterministic gateway for tests and dry runs."""

    def __init__(self, turns: tuple[TaxusAgentTurn, ...]):
        self._turns = list(turns)

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        metadata: dict[str, Any] | None = None,
    ) -> TaxusAgentTurn:
        if self._turns:
            return self._turns.pop(0)
        return TaxusAgentTurn(final_response="Session complete.", raw={"provider": "static", "model": model})


class OpenAITaxusToolGateway:
    """Direct OpenAI API gateway for TimonAgents-owned Taxus tool sessions."""

    _ENV_KEYS = ("OPEN_AI_API_KEY", "OPENAI_API_KEY")

    def __init__(self, api_key: str | None = None, **default_kwargs: Any):
        self.api_key = api_key
        self.default_kwargs = default_kwargs

    def _load_api_key(self) -> str:
        key = self.api_key or next((os.environ.get(k) for k in self._ENV_KEYS if os.environ.get(k)), None)
        if not key:
            raise RuntimeError(f"OpenAI API key not found. Set one of: {', '.join(self._ENV_KEYS)}")
        return key

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        metadata: dict[str, Any] | None = None,
    ) -> TaxusAgentTurn:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError("openai package is not installed; add it before using the Taxus tool gateway") from exc

        client = OpenAI(api_key=self._load_api_key())
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            **self.default_kwargs,
        )
        message = response.choices[0].message
        calls: list[TaxusToolCall] = []
        for raw_call in message.tool_calls or []:
            arguments_raw = raw_call.function.arguments or "{}"
            try:
                arguments = json.loads(arguments_raw)
            except json.JSONDecodeError:
                arguments = {}
            calls.append(
                TaxusToolCall(
                    name=str(raw_call.function.name or ""),
                    arguments=arguments if isinstance(arguments, dict) else {},
                    call_id=str(raw_call.id or ""),
                )
            )
        usage = response.usage.model_dump() if getattr(response, "usage", None) is not None else {}
        return TaxusAgentTurn(
            final_response=str(message.content or ""),
            tool_calls=tuple(c for c in calls if c.name),
            raw={"provider": "openai", "model": model, "usage": usage, "metadata": metadata or {}},
        )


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


class _JsonEncoder(json.JSONEncoder):
    def default(self, obj: Any) -> Any:
        if isinstance(obj, (date, datetime)):
            return obj.isoformat()
        return super().default(obj)


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, sort_keys=False)
    tmp.rename(path)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True, cls=_JsonEncoder) + "\n")


def _load_taxus_modules(taxus_root: Path):
    src = taxus_root / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))

    from taxus.agent.experiment_namespace import make_namespace
    from taxus.agent.tool_facade import TAXUS_AGENT_TOOLS, ToolCallDispatcher

    return make_namespace, ToolCallDispatcher, TAXUS_AGENT_TOOLS


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, cls=_JsonEncoder)


def _tool_message(call: TaxusToolCall, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": call.call_id or call.name,
        "content": _dumps(payload),
    }


def _assistant_message(turn: TaxusAgentTurn) -> dict[str, Any]:
    if not turn.tool_calls:
        return {"role": "assistant", "content": turn.final_response}
    return {
        "role": "assistant",
        "content": turn.final_response or None,
        "tool_calls": [
            {
                "id": call.call_id or call.name,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": _dumps(call.arguments),
                },
            }
            for call in turn.tool_calls
        ],
    }


def _system_prompt(role: str) -> str:
    return (
        f"You are a {role} Taxus research agent running from TimonAgents. "
        "Use the supplied Taxus tools only. TimonAgents owns the agent session, "
        "audit log, prompt loop, and operational scratch state. Taxus owns "
        "research semantics, validation, execution, persistence, and promotion "
        "evidence. Read related research before designing or running experiments. "
        "Do not merge, mutate TimonData, or promote stable artifacts.\n\n"
        "Tool usage rules:\n"
        "- list_available_configs: config_type must be one of 'sweeps', 'bundles', "
        "'signals', 'policies', or 'all'. Never pass 'experimental_only' — use "
        "experimental_only=true as a separate boolean flag instead.\n"
        "- write_sweep_variant: base_config_path can be any config path returned "
        "by list_available_configs, including production configs.\n"
        "- run_fox_lifecycle: pass the output_path returned by write_sweep_variant "
        "as the config_path argument."
    )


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

    make_namespace, dispatcher_cls, _tools = _load_taxus_modules(taxus_root)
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


def run_taxus_agent_session(
    request: TaxusSessionRequest,
    *,
    gateway: TaxusToolGateway,
    model: str,
    max_turns: int = 12,
    system_prompt: str | None = None,
    stdout: Any = None,
) -> TaxusSessionResult:
    """Run a TimonAgents-owned model/tool loop against the Taxus tool facade."""
    import sys as _sys
    out = stdout or _sys.stderr

    def _log(msg: str) -> None:
        out.write(msg + "\n")
        out.flush()

    role = request.role.upper()
    if role not in VALID_TAXUS_ROLES:
        raise ValueError(f"Unknown Taxus role {request.role!r}. Valid roles: {sorted(VALID_TAXUS_ROLES)}")
    if not request.objective.strip():
        raise ValueError("objective is required")

    repo_root = request.repo_root.resolve()
    taxus_root = request.taxus_root.resolve()
    agent_run_root = request.agent_run_root.resolve()

    make_namespace, dispatcher_cls, tools = _load_taxus_modules(taxus_root)
    namespace = make_namespace(role, agent_run_root=agent_run_root)
    run_dir = Path(namespace.scratch_root_rel)
    run_dir.mkdir(parents=True, exist_ok=True)

    _log(f"[taxus-agent] role={role} model={model} max_turns={max_turns}")
    _log(f"[taxus-agent] session={namespace.session_id}  exp={namespace.experiment_id}")
    _log(f"[taxus-agent] run_dir={run_dir}")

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
        "model": model,
        "max_turns": max_turns,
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

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt or _system_prompt(role)},
        {"role": "user", "content": request.objective},
    ]

    tool_results: list[dict[str, Any]] = []
    final_response = ""
    issues: list[str] = []

    _log("[taxus-agent] dispatching create_experiment_manifest ...")
    manifest_result = dispatcher.dispatch(
        "create_experiment_manifest",
        {"objective": request.objective, "mode": "scratch_experiment", "budget": request.budget or {}},
    )
    manifest_payload = _result_to_dict(manifest_result)
    tool_results.append(manifest_payload)
    _append_jsonl(
        tool_calls_path,
        {"at": _utc_now(), "name": "create_experiment_manifest", "arguments": {"objective": request.objective}, "result": manifest_payload},
    )
    manifest_ok = "ok" if manifest_payload.get("ok") else "FAIL"
    _log(f"[taxus-agent] create_experiment_manifest -> {manifest_ok}")

    turns_used = 0
    budget_exhausted = False
    provider_error: str | None = None

    while turns_used < max_turns:
        turns_used += 1
        _log(f"[taxus-agent] turn {turns_used}/{max_turns}: calling {model} ...")
        try:
            turn = gateway.complete(
                model=model,
                messages=messages,
                tools=tools,
                metadata={"role": role, "session_id": namespace.session_id, "experiment_id": namespace.experiment_id},
            )
        except Exception as exc:
            provider_error = str(exc)
            _log(f"[taxus-agent] provider error: {exc}")
            _append_jsonl(operation_audit_path, {"event": "provider.error", "at": _utc_now(), "turn": turns_used, "error": str(exc)})
            break

        _append_jsonl(operation_audit_path, {"event": "model.turn", "at": _utc_now(), "turn": turns_used, "tool_call_count": len(turn.tool_calls)})

        if not turn.tool_calls:
            final_response = turn.final_response
            _log(f"[taxus-agent] turn {turns_used}: model finished (no tool calls)")
            messages.append(_assistant_message(turn))
            break

        _log(f"[taxus-agent] turn {turns_used}: {len(turn.tool_calls)} tool call(s)")
        messages.append(_assistant_message(turn))
        for call in turn.tool_calls:
            _log(f"[taxus-agent]   -> {call.name}")
            _append_jsonl(operation_audit_path, {"event": "tool.dispatch", "at": _utc_now(), "name": call.name})
            result = dispatcher.dispatch(call.name, call.arguments)
            payload = _result_to_dict(result)
            tool_results.append(payload)
            _append_jsonl(tool_calls_path, {"at": _utc_now(), "name": call.name, "arguments": call.arguments, "result": payload})
            messages.append(_tool_message(call, payload))
            ok_label = "ok" if payload.get("ok") else "FAIL"
            _log(f"[taxus-agent]   <- {call.name} [{ok_label}]")
    else:
        budget_exhausted = True

    # Determine terminal status: completed → budget_exhausted → failed
    if provider_error is not None:
        terminal_status = "failed"
        issues.append(f"provider error on turn {turns_used}: {provider_error}")
    elif budget_exhausted:
        terminal_status = "budget_exhausted"
        issues.append(f"max_turns ({max_turns}) reached without final response")
    else:
        terminal_status = "completed"

    _log(f"[taxus-agent] status={terminal_status}  turns={turns_used}  tool_results={len(tool_results)}")

    issues.extend(
        issue.get("message", str(issue))
        for result in tool_results
        for issue in result.get("issues", [])
    )
    ok = terminal_status == "completed" and not issues and all(bool(result.get("ok")) for result in tool_results)
    closeout = {
        "contract_version": "timon_agents.taxus_session_closeout.v1",
        "completed_at": _utc_now(),
        "status": terminal_status,
        "role": role,
        "objective": request.objective,
        "namespace": namespace.as_dict(),
        "model": model,
        "turns_used": turns_used,
        "final_response": final_response,
        "tool_result_count": len(tool_results),
        "issues": issues,
        "boundaries": {
            "created_github_pr": False,
            "merged": False,
            "mutated_timondata": False,
        },
    }
    _write_yaml(closeout_path, closeout)
    _append_jsonl(operation_audit_path, {"event": "session.closed", "at": _utc_now(), "ok": ok, "status": terminal_status, "issue_count": len(issues)})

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
        issues=tuple(issues),
    )
