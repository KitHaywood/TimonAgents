from __future__ import annotations

import json
from pathlib import Path

import pytest

from timon_agents.agent import build_patch_prompt, parse_patch_response
from timon_agents.policy import PolicyBundle, PolicyError


@pytest.fixture
def policy() -> PolicyBundle:
    return PolicyBundle.from_dir(Path(__file__).resolve().parent.parent / "policy")


def test_build_patch_prompt(policy: PolicyBundle):
    messages = build_patch_prompt(
        baseline_id="gen32",
        baseline_manifest={"id": "gen32", "signal": {"mom_threshold": 0.05}},
        seed_patch={"risk": {"stop": -0.035}},
        policy=policy,
    )
    assert messages[0]["role"] == "system"
    assert "allowed_sections" in messages[1]["content"]


def test_parse_patch_response_accepts_allowed_patch(policy: PolicyBundle):
    raw = json.dumps({"patch": {"risk": {"stop": -0.0375}}, "rationale": "Test"})
    proposal = parse_patch_response(raw, policy)
    assert proposal.patch["risk"]["stop"] == -0.0375


def test_parse_patch_response_rejects_disallowed_patch(policy: PolicyBundle):
    raw = json.dumps({"patch": {"output": {"db_name": "bad.db"}}, "rationale": "Nope"})
    with pytest.raises(PolicyError):
        parse_patch_response(raw, policy)
