"""The fresh session check of the Serena idle loop answers no once an error ends the loop or its eviction is lost."""

from typing import TYPE_CHECKING

import pytest

from scripts.feature_checks import serena_idle_loop
from scripts.swarm import fresh_proof

if TYPE_CHECKING:
    from hooks.serena_router.pool import Pool

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("serena-router-idle-loop-survives-errors")
def test_the_registered_check_passes_on_the_loop_as_it_is() -> None:
    assert fresh_proof.CHECKS["serena-router-idle-loop"] is serena_idle_loop.survives
    assert serena_idle_loop.survives() is True


@pytest.mark.feature("serena-router-idle-loop-survives-errors")
async def test_the_check_fails_once_an_error_ends_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.serena_router import app

    async def unguarded(pool: "Pool") -> None:
        while True:
            await app.scheduled_wait(app.EVICT_EVERY_SECONDS)
            await pool.evict_idle()

    monkeypatch.setattr(app, "_evict_forever", unguarded)
    assert await serena_idle_loop.released() is False


@pytest.mark.feature("serena-router-idle-loop-survives-errors")
async def test_the_check_fails_once_the_round_of_a_failed_wait_releases_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.serena_router.pool import Pool

    async def nothing(_pool: Pool) -> list[object]:
        return []

    monkeypatch.setattr(Pool, "evict_idle", nothing)
    assert await serena_idle_loop.released() is False
