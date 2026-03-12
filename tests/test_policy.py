from __future__ import annotations

from pathlib import Path

import pytest

from timon_agents.policy import PolicyBundle, PolicyError


@pytest.fixture
def policy() -> PolicyBundle:
    return PolicyBundle.from_dir(Path(__file__).resolve().parent.parent / "policy")


def test_patch_accepts_allowed_sections(policy: PolicyBundle):
    policy.check_patch({"signal": {"mom_threshold": 0.08}, "risk": {"stop": -0.05}})


def test_patch_rejects_disallowed_sections(policy: PolicyBundle):
    with pytest.raises(PolicyError):
        policy.check_patch({"output": {"db_name": "bad.db"}})


def test_request_new_data_requires_review(policy: PolicyBundle):
    assert policy.source_requires_review("macro_series") is True
