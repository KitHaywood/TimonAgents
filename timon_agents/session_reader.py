from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def _load_closeout(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _session_summary(closeout_path: Path) -> dict[str, Any]:
    data = _load_closeout(closeout_path)
    ns = data.get("namespace") or {}
    issues = data.get("issues") or []
    run_dir = str(closeout_path.parent)
    objective = str(data.get("objective") or "")
    return {
        "session_id": ns.get("session_id") or data.get("role", ""),
        "experiment_id": ns.get("experiment_id", ""),
        "role": data.get("role", ""),
        "status": data.get("status", ""),
        "completed_at": data.get("completed_at", ""),
        "model": data.get("model", ""),
        "turns_used": data.get("turns_used"),
        "tool_result_count": data.get("tool_result_count"),
        "issue_count": len(issues),
        "objective_excerpt": objective[:80] + ("…" if len(objective) > 80 else ""),
        "run_dir": run_dir,
        "closeout_path": str(closeout_path),
    }


def list_sessions(
    agent_run_root: Path,
    role: str | None = None,
    status: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Scan agent_run_root for closeout.yaml files and return summaries sorted newest-first."""
    root = agent_run_root.resolve()
    # Structure: <root>/<role_lc>/agent_<ROLE>_<ts>_<id>/<exp_id>/closeout.yaml
    closeouts = sorted(root.glob("*/agent_*/*/closeout.yaml"))
    summaries = []
    for path in closeouts:
        try:
            summary = _session_summary(path)
        except Exception:
            continue
        if role and summary["role"].upper() != role.upper():
            continue
        if status and summary["status"] != status:
            continue
        summaries.append(summary)

    summaries.sort(key=lambda s: s["completed_at"] or "", reverse=True)
    return summaries[:limit]


def show_session(agent_run_root: Path, session_id: str) -> dict[str, Any] | None:
    """Return full closeout data plus sibling file paths for a given session_id."""
    root = agent_run_root.resolve()
    matches = list(root.glob(f"*/{session_id}/*/closeout.yaml"))
    if not matches:
        return None
    closeout_path = matches[0]
    run_dir = closeout_path.parent

    closeout = _load_closeout(closeout_path)
    return {
        "closeout": closeout,
        "run_dir": str(run_dir),
        "files": {
            "closeout": str(closeout_path),
            "task_envelope": str(run_dir / "task_envelope.yaml"),
            "tool_calls": str(run_dir / "tool_calls.jsonl"),
            "operation_audit": str(run_dir / "operation_audit.jsonl"),
            "experiment_manifest": str(run_dir / "experiment_manifest.yaml"),
        },
    }
