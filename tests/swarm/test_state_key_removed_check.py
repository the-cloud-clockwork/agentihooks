"""The fresh session check that a removed state key is not erased and a login record is."""

import json
from typing import Any

import pytest

from scripts.events import nats_state
from scripts.feature_checks import state_key_removed_unerased
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "state-key-removed-unerased"


@pytest.mark.feature("state-key-removed-unerased")
def test_the_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is state_key_removed_unerased.marked
    assert state_key_removed_unerased.marked() is True


@pytest.mark.feature("state-key-removed-unerased")
@pytest.mark.parametrize("asked", [{}, {"no_erase": True}], ids=["all-erased", "none-erased"])
def test_the_check_fails_once_all_stores_are_treated_alike(
    monkeypatch: pytest.MonkeyPatch, asked: dict[str, bool]
) -> None:
    async def remove(js: Any, stream: str, sequence: int, store: str = "") -> None:
        await js._api_request(
            f"{js._prefix}.STREAM.MSG.DELETE.{stream}", json.dumps({"seq": sequence, **asked}).encode()
        )

    monkeypatch.setattr(nats_state.nats_remove, "remove", remove)
    assert state_key_removed_unerased.marked() is False
