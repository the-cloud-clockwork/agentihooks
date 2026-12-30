"""The live check of a swarm without settings answers no once it stops the others or hides a silent store."""

from typing import Any

import pytest

from scripts.feature_checks import hive_unreadable_swarm
from scripts.swarm import fresh_proof, readable_swarms

CHECK = "hive-beside-unreadable-swarm"


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
def test_the_registered_check_sees_the_others_served() -> None:
    assert fresh_proof.CHECKS[CHECK] is hive_unreadable_swarm.serves_the_others
    assert hive_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
def test_the_registered_check_fails_once_one_swarm_without_settings_stops_the_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def every(store: Any) -> dict[str, Any]:
        return {slug: store.config(slug) for slug in store.slugs()}

    monkeypatch.setattr(readable_swarms, "configs", every)
    assert not hive_unreadable_swarm.serves_the_others()


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
def test_the_registered_check_fails_once_a_silent_store_reads_as_no_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    read = readable_swarms.configs

    def hiding(store: Any) -> dict[str, Any]:
        try:
            return read(store)
        except Exception:
            return {}

    monkeypatch.setattr(readable_swarms, "configs", hiding)
    assert not hive_unreadable_swarm.serves_the_others()
