"""The fresh session check of a malformed delivery answer answers no once the lab worker's delivery breaks."""

import json
import urllib.request
from collections.abc import Mapping
from typing import Any

import pytest

from scripts.ci_lab import worker
from scripts.feature_checks import lab_delivery_answer
from scripts.swarm import fresh_proof


def takes_any_answer(client: worker.Client, path: str, body: Mapping[str, object] | None) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(client.url + path, data=data), timeout=1) as reply:
        return json.loads(reply.read() or b"null")


def tells_the_token(client: worker.Client, path: str, body: Mapping[str, object] | None) -> dict[str, Any]:
    try:
        return SEND(client, path, body)
    except worker.Malformed as error:
        raise worker.Malformed(f"{error} at {path}") from None


SEND = vars(worker.Client)["_send"]


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_the_registered_delivery_check_passes_on_the_installed_worker() -> None:
    assert fresh_proof.CHECKS["lab-delivery-malformed-answer"] is lab_delivery_answer.tried_again
    assert lab_delivery_answer.tried_again() is True


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
@pytest.mark.parametrize("send", [takes_any_answer, tells_the_token])
def test_the_delivery_check_fails_once_the_send_helper_breaks(monkeypatch: pytest.MonkeyPatch, send: Any) -> None:
    monkeypatch.setattr(worker.Client, "_send", send)
    assert lab_delivery_answer.tried_again() is False


@pytest.mark.feature("lab-delivery-across-a-scheduler-roll")
def test_the_delivery_check_fails_once_a_malformed_answer_is_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "DELIVERY_SECONDS", 0.0)
    assert lab_delivery_answer.tried_again() is False
