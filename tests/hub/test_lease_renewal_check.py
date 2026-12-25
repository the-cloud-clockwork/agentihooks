"""The live check of the hub lease renewals answers no once they wait in one line again or pass over a held lease."""

from collections.abc import Callable

import pytest

from scripts.hub.runner import HubRunner
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

RENEW_ONE = HubRunner._renew  # pyright: ignore[reportPrivateUsage]


def _in_one_line(hub: HubRunner) -> None:
    for name in sorted(hub._holding):  # pyright: ignore[reportPrivateUsage]
        RENEW_ONE(hub, name)


def _all_but_the_last(hub: HubRunner, name: str) -> None:
    if name != max(hub._holding):  # pyright: ignore[reportPrivateUsage]
        RENEW_ONE(hub, name)


@pytest.mark.feature("hub-lease-renewals-side-by-side")
def test_the_registered_check_sees_18_leases_renewed_side_by_side() -> None:
    assert fresh_proof.CHECKS["hub-leases-side-by-side"]()


@pytest.mark.feature("hub-lease-renewals-side-by-side")
@pytest.mark.parametrize(("method", "broken"), [("renew", _in_one_line), ("_renew", _all_but_the_last)])
def test_the_registered_check_fails_once_the_renewals_are_broken(
    monkeypatch: pytest.MonkeyPatch, method: str, broken: Callable[..., None]
) -> None:
    from scripts.feature_checks import hub_leases_together

    monkeypatch.setattr(hub_leases_together, "MEET_S", 0.2)
    monkeypatch.setattr(HubRunner, method, broken)
    assert not fresh_proof.CHECKS["hub-leases-side-by-side"]()
