"""The fresh session check of the waiting lab check answers no when a limit ends a check or a plain refusal does not."""

import time

import pytest
import requests

from scripts.ci_lab import manifests
from scripts.feature_checks import lab_limited_check
from scripts.swarm import fresh_proof

CHECK = "lab-limited-check-waits"


def never(_: requests.Response) -> float | None:
    """Read every refusal as final, as every reader did before."""
    return None


def always(_: requests.Response) -> float | None:
    """Read every refusal as a limit of one minute."""
    return time.time() + 60


@pytest.mark.feature("lab-limited-check-waits")
def test_the_registered_check_passes_on_the_installed_lab() -> None:
    assert fresh_proof.CHECKS[CHECK] is lab_limited_check.waits
    assert lab_limited_check.waits() is True


@pytest.mark.feature("lab-limited-check-waits")
@pytest.mark.parametrize("reading", [never, always])
def test_the_check_fails_when_refusals_are_read_alike(monkeypatch: pytest.MonkeyPatch, reading: object) -> None:
    monkeypatch.setattr(manifests, "limited_until", reading)
    assert lab_limited_check.waits() is False
