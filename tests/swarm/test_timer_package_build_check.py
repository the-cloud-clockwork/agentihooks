"""The fresh session check of the timer service answers no once it misses a package build or takes a half one."""

from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.feature_checks import timer_package_build
from scripts.scheduler import service
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _unnamed(root: Path) -> str:
    return ""


def _half(root: Path) -> str:
    return next(iter(root.glob("*.dist-info/direct_url.json"))).read_text()[-43:-3]


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
@pytest.mark.parametrize("broken", [_unnamed, _half])
def test_the_registered_check_fails_once_a_package_build_is_missed_or_taken_half_replaced(
    monkeypatch: pytest.MonkeyPatch, broken: Callable[[Path], str]
) -> None:
    check = fresh_proof.CHECKS["timer-service-package-build"]
    assert check is timer_package_build.followed
    assert check() is True
    monkeypatch.setattr(service, "_package_build", broken)
    assert check() is False
