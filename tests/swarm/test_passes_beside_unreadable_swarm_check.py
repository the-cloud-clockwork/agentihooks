"""The live check of both passes answers no once an unreadable swarm stops one of them or a silent store is hidden."""

from typing import Any

import pytest

from scripts.feature_checks import unreadable_swarm_passes
from scripts.swarm import fresh_proof, readable_swarms

CHECK = "passes-beside-unreadable-swarm"


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_the_registered_check_sees_both_passes_serve_the_other_swarm() -> None:
    assert fresh_proof.CHECKS[CHECK] is unreadable_swarm_passes.serve_the_others
    assert unreadable_swarm_passes.serve_the_others()


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_the_registered_check_fails_once_one_swarm_without_settings_stops_a_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def every(store: Any) -> dict[str, Any]:
        return {slug: store.config(slug) for slug in store.slugs()}

    monkeypatch.setattr(readable_swarms, "configs", every)
    assert not unreadable_swarm_passes.serve_the_others()


@pytest.mark.feature("passes-beside-unreadable-swarm")
def test_the_registered_check_fails_once_a_silent_store_reads_as_no_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    read = readable_swarms.configs

    def hiding(store: Any) -> dict[str, Any]:
        try:
            return read(store)
        except Exception:
            return {}

    monkeypatch.setattr(readable_swarms, "configs", hiding)
    assert not unreadable_swarm_passes.serve_the_others()
