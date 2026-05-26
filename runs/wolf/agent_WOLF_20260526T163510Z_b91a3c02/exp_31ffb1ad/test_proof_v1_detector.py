from __future__ import annotations

from taxus.regimes.detectors.experimental import proof_v1_detector


def test_proof_v1_detector_describes_experimental_detector() -> None:
    description = proof_v1_detector.describe()

    assert description["detector_id"] == "proof_v1_detector_v0"
    assert description["status"] == "experimental"
