"""The live check of the canary launch sees a launcher that routes with a folder that is no install."""

from collections.abc import Mapping

import pytest

from scripts.doctrine import canary
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _passes() -> bool:
    return fresh_proof.CHECKS["canary-routes-on-install-state"]()


@pytest.mark.feature("doctrine-canary")
def test_the_check_holds_while_the_launcher_routes_with_an_install() -> None:
    assert _passes() is True


@pytest.mark.feature("doctrine-canary")
@pytest.mark.parametrize("dropped", [(), ("AGENTIHOOKS_HOME",)], ids=["always kept", "always dropped"])
def test_the_check_fails_once_the_state_is_always_kept_or_always_dropped(
    monkeypatch: pytest.MonkeyPatch, dropped: tuple[str, ...]
) -> None:
    def given(environ: Mapping[str, str]) -> dict[str, str]:
        return {name: value for name, value in environ.items() if name not in dropped}

    monkeypatch.setattr(canary, "launcher_environment", given)
    assert _passes() is False
