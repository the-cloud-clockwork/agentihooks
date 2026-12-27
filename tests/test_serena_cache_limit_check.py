"""The fresh session check of the Serena cache limit answers no once an old cache is kept or a small one is lost."""

import shutil
from pathlib import Path

import pytest

from scripts.feature_checks import serena_cache_limit
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("serena-router-clears-oversized-cache")
def test_the_registered_check_passes_on_the_router_as_it_is() -> None:
    assert fresh_proof.CHECKS["serena-router-cache-limit"] is serena_cache_limit.clears
    assert serena_cache_limit.clears() is True


@pytest.mark.feature("serena-router-clears-oversized-cache")
async def test_the_check_fails_once_an_oversized_cache_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.serena_router import pool

    def keeps(_root: Path) -> None:
        return None

    monkeypatch.setattr(pool, "clear_oversized_cache", keeps)
    assert await serena_cache_limit.limited() is False


@pytest.mark.feature("serena-router-clears-oversized-cache")
async def test_the_check_fails_once_a_small_cache_is_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.serena_router import pool

    def clears_all(root: Path) -> None:
        shutil.rmtree(root / ".serena" / "cache")

    monkeypatch.setattr(pool, "clear_oversized_cache", clears_all)
    assert await serena_cache_limit.limited() is False
