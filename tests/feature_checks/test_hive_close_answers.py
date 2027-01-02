from unittest.mock import patch

import pytest

from scripts.hive import auth
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

NAME = "hive-close-answers"
KEPT = ("swarm:landing-kept:*:*:*", "swarm:ci-only-sources:*:*:*:*", "swarm:*:dev-push:repair:*")


@pytest.mark.feature("hive-close-answers-kept")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.merge_queue.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("hive-close-answers-kept")
@pytest.mark.parametrize("gone", KEPT)
def test_the_check_fails_once_a_right_is_gone(gone: str) -> None:
    with patch.object(auth, "WORKER_KEYS", tuple(key for key in auth.WORKER_KEYS if key != gone)):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("hive-close-answers-kept")
@pytest.mark.parametrize("wider", ["swarm:landing-kept:*", "swarm:ci-only-sources:*", "swarm:*:dev-push:*"])
def test_the_check_fails_on_a_wider_right(wider: str) -> None:
    with patch.object(auth, "WORKER_KEYS", (*auth.WORKER_KEYS, wider)):
        assert fresh_proof.CHECKS[NAME]() is False
