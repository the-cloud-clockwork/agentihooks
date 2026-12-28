"""The registered check of the one claim per image fails once the claim is kept per swarm or freed by any run."""

from argparse import Namespace
from typing import Any

import pytest

from scripts.feature_checks import seat_words_claim
from scripts.swarm import fresh_proof
from scripts.swarm import seat_words_smoke as smoke

pytestmark = pytest.mark.unit


def _per_swarm(store: Any, here: str) -> str:
    return store.key(store.slugs()[0], smoke.KEY, here)


def _freed_by_any(store: Any, _args: Namespace) -> None:
    store.redis.delete(smoke.claim(store, smoke.image()))


@pytest.mark.feature("master-seat-words-smoke")
@pytest.mark.parametrize(("name", "fault"), [("", None), ("claim", _per_swarm), ("command", _freed_by_any)])
def test_the_registered_check_fails_once_the_claim_is_per_swarm_or_freed_by_any_run(
    monkeypatch: pytest.MonkeyPatch, name: str, fault: Any
) -> None:
    if name:
        monkeypatch.setattr(smoke, name, fault)
    assert fresh_proof.CHECKS["seat-words-one-claim"] is seat_words_claim.once_per_image
    assert fresh_proof._observe("seat-words-one-claim") is not bool(name)


@pytest.mark.feature("master-seat-words-smoke")
@pytest.mark.parametrize(("name", "seconds"), [("CLAIM_S", 2_592_000), ("RESULT_S", 7_200)])
def test_the_registered_check_rejects_pending_and_kept_result_lifetime_regressions(
    monkeypatch: pytest.MonkeyPatch, name: str, seconds: int
) -> None:
    monkeypatch.setattr(smoke, name, seconds)
    assert not fresh_proof._observe("seat-words-one-claim")
