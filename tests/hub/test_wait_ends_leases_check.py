"""The live check of the wait ends leases answers no once the wait ends share one loop again."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts.hub import registry, runner
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "wait-ends-own-leases"


@pytest.mark.wall_clock
@pytest.mark.feature("hub-wait-ends-own-leases")
def test_the_registered_check_sees_every_other_wait_end_lease_taken() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.wall_clock
@pytest.mark.feature("hub-wait-ends-own-leases")
def test_the_registered_check_fails_once_the_wait_ends_share_one_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import wait_ends_leases

    configured: Callable[..., registry.Registry] = registry.configured
    begun: list[str] = []
    deliver = runner.HubRunner._deliver  # pyright: ignore[reportPrivateUsage]

    def delivered(hub: runner.HubRunner, reactor: registry.Reactor, delivery: Any) -> str:
        begun.append(reactor.name)
        return deliver(hub, reactor, delivery)

    def shared(*args: Any, **kwargs: Any) -> registry.Registry:
        found = configured(*args, **kwargs)
        ends = [reactor for reactor in found if reactor.name in wait_ends_leases.NAMES]
        return registry.Registry([], own_loop=ends)

    monkeypatch.setattr(wait_ends_leases, "TAKEN_S", 0.5)
    monkeypatch.setattr(registry, "configured", shared)
    monkeypatch.setattr(runner.HubRunner, "_deliver", delivered)
    assert not fresh_proof.CHECKS[CHECK]()
    assert begun == [wait_ends_leases.BUSY]
