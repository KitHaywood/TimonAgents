from __future__ import annotations

from pathlib import Path

from timon_agents.models import CandidateRecord, utc_now
from timon_agents.state_store import StateStore


def test_save_and_load_candidate(tmp_path: Path):
    store = StateStore(tmp_path / "ledger.db")
    record = CandidateRecord(
        candidate_id="gen32_cand_test",
        baseline_id="gen32",
        manifest_path=str(tmp_path / "gen32_cand_test.yaml"),
        created_at=utc_now(),
        patch={"signal": {"mom_threshold": 0.08}},
    )
    store.save_candidate(record)

    loaded = store.get_candidate("gen32_cand_test")
    assert loaded.baseline_id == "gen32"
    assert loaded.patch["signal"]["mom_threshold"] == 0.08
