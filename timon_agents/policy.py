from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class PolicyError(ValueError):
    """Raised when an attempted action violates the constitution."""


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open() as handle:
        return yaml.safe_load(handle) or {}


def _deep_paths(payload: dict[str, Any], prefix: str = "") -> list[str]:
    paths: list[str] = []
    for key, value in payload.items():
        current = f"{prefix}.{key}" if prefix else key
        paths.append(current)
        if isinstance(value, dict):
            paths.extend(_deep_paths(value, current))
    return paths


@dataclass(slots=True)
class PolicyBundle:
    constitution: dict[str, Any]
    allowed_tools: dict[str, Any]
    data_allowlist: dict[str, Any]
    promotion_gates: dict[str, Any]

    @classmethod
    def from_dir(cls, policy_dir: str | Path) -> "PolicyBundle":
        root = Path(policy_dir)
        return cls(
            constitution=_load_yaml(root / "constitution.yaml"),
            allowed_tools=_load_yaml(root / "allowed_tools.yaml"),
            data_allowlist=_load_yaml(root / "data_allowlist.yaml"),
            promotion_gates=_load_yaml(root / "promotion_gates.yaml"),
        )

    @property
    def signal_lab_root(self) -> Path:
        return Path(self.constitution["signal_lab_root"]).resolve()

    @property
    def workspace_root(self) -> Path:
        return Path(self.constitution["workspace_root"]).resolve()

    @property
    def required_approval_actions(self) -> set[str]:
        human = self.constitution.get("human_approval", {})
        return set(human.get("required_actions", []))

    @property
    def allowed_manifest_sections(self) -> set[str]:
        return set(self.constitution.get("allowed_manifest_sections", []))

    def check_tool_allowed(self, tool_name: str) -> None:
        tools = self.allowed_tools.get("tools", {})
        if tool_name not in tools:
            raise PolicyError(f"Tool '{tool_name}' is not present in allowed_tools.yaml")

    def check_patch(self, patch: dict[str, Any]) -> None:
        if not isinstance(patch, dict) or not patch:
            raise PolicyError("Candidate patch must be a non-empty mapping")

        paths = _deep_paths(patch)
        for path in paths:
            root = path.split(".", 1)[0]
            if root not in self.allowed_manifest_sections:
                raise PolicyError(f"Manifest mutation '{path}' is outside the allowed sections")

        status = patch.get("status")
        if status and status != self.constitution.get("candidate_status", "paper"):
            raise PolicyError("Candidates may only be created with paper status")

    def require_human_approval(self, action: str) -> bool:
        return action in self.required_approval_actions

    def source_requires_review(self, source_type: str) -> bool:
        review_only = self.data_allowlist.get("manual_review_required", [])
        return source_type in set(review_only)
