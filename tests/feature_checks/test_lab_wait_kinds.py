from typing import Any

import pytest

from scripts.doctor import lab
from scripts.swarm import fresh_proof, lab_capacity

CHECK = "lab-wait-kinds"


@pytest.mark.feature("doctor-lab-health")
def test_the_registered_check_proves_the_installed_wait_finding() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("doctor-lab-health")
@pytest.mark.parametrize(
    "kinds",
    [
        ("pull_request",),
        ("queue", "promotion"),
        ("hotfix", "promotion"),
        ("hotfix", "queue"),
        ("hotfix", "queue", "promotion", "pull_request"),
        ("hotfix", "queue", "promotion", "backfill"),
    ],
)
def test_the_check_refuses_an_omitted_grading_kind_or_an_unwanted_wait(
    monkeypatch: pytest.MonkeyPatch, kinds: tuple[str, ...]
) -> None:
    def behind(reading: dict[str, Any] | None, now_ms: int) -> int:
        if not reading or now_ms - reading["at"] > lab_capacity.FRESH_MS:
            return 0
        return max(
            (int(reading["capacity"]["classes"].get(kind, {}).get("predicted_wait_s", 0)) // 60 for kind in kinds),
            default=0,
        )

    monkeypatch.setattr(lab_capacity, "behind", behind)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("doctor-lab-health")
def test_the_check_refuses_a_suppressed_doctor_finding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lab, "findings", lambda *args: [])
    assert not fresh_proof.CHECKS[CHECK]()
