"""The registered check of the lab's single record steps fails once each goes to the message server as a batch."""

from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts.feature_checks import lab_lone_step
from scripts.inbox.records import Records
from scripts.swarm import fresh_proof

STORED = cast(Any, Records)._batch


async def _always_a_batch(owner: Any, messages: list[Any], name: str, started: bool = False) -> dict[str, Any]:
    batch = {"Nats-Batch-Id": name, "Nats-Batch-Sequence": "1", "Nats-Batch-Commit": "1"}
    if len(messages) == 1:
        messages = [(subject, data, {**headers, **batch}) for subject, data, headers in messages]
    return await STORED(owner, messages, name, started)


async def _without_its_guard(owner: Any, messages: list[Any], name: str, started: bool = False) -> dict[str, Any]:
    return await STORED(owner, [(subject, data, {}) for subject, data, _ in messages], name, started)


async def _never_a_batch(owner: Any, messages: list[Any], name: str, started: bool = False) -> dict[str, Any]:
    *ahead, last = messages
    for message in ahead:
        await STORED(owner, [message], name, started)
    return await STORED(owner, [last], name, started)


@pytest.mark.feature("lab-lone-step-plain-check")
@pytest.mark.parametrize("broken", [_always_a_batch, _without_its_guard, _never_a_batch])
def test_the_single_record_check_fails_once_a_batch_goes_out_for_one_a_guard_is_lost_or_two_go_alone(
    broken: Any,
) -> None:
    check = lab_lone_step.plain
    assert fresh_proof.CHECKS["lab-lone-step-plain"] is check
    assert check()
    with patch.object(Records, "_batch", broken):
        assert not check()
