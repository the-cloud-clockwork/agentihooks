"""The fresh session check of the published chart answers no once a part that opens the store is not told where it is."""

import json
import subprocess
from typing import Any

import pytest

from scripts.feature_checks import chart_store_every_part
from scripts.swarm import fresh_proof
from tests.swarm.test_chart_refuses_redis import Answer, helm

pytestmark = pytest.mark.unit
CHECK = "chart-store-every-part"
URL, LOGIN = "AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BUS_CREDENTIALS"
ADDRESS_AT, LOGIN_AT = {"name": "probe", "key": "address"}, {"name": "probe", "key": "login"}
STORE = {"name": "AGENTIHOOKS_SWARM_STORE", "value": "records"}


def held(url: str = URL, address: dict[str, str] = ADDRESS_AT) -> list[dict[str, Any]]:
    rows = ((url, address), (LOGIN, LOGIN_AT))
    return [STORE, *({"name": name, "valueFrom": {"secretKeyRef": at}} for name, at in rows)]


def workload(container: str, rows: list[dict[str, Any]], place: str = "containers") -> str:
    pod = {place: [{"name": container, "env": rows}]}
    return json.dumps({"kind": "Deployment", "spec": {"template": {"spec": pod}}})


def told_everywhere(*others: str, without: str = "") -> str:
    parts = sorted(chart_store_every_part.PARTS - {without})
    return "\n---\n".join([*(workload(name, held()) for name in parts), *others])


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize(
    ("answer", "passes"),
    [
        (helm(plain=told_everywhere()), True),
        (helm(plain=told_everywhere(without="ledger")), False),
        (helm(plain=told_everywhere(without="wait")), False),
        (helm(plain=told_everywhere(workload("hub", held()[:2]), without="hub")), False),
        (helm(plain=told_everywhere(workload("auth", held()))), False),
        (helm(plain=told_everywhere(workload("auth", held()[2:]))), False),
        (helm(plain=told_everywhere(workload("seed", held(), "initContainers"), without="hub")), False),
        (helm(plain=told_everywhere(json.dumps({"kind": "ConfigMap", "data": {"hub": held()}}), without="hub")), False),
        (helm(plain=told_everywhere(workload("hub", held(url="OTHER_URL")), without="hub")), False),
        (helm(plain=told_everywhere(workload("hub", held(address=LOGIN_AT)), without="hub")), False),
        (
            helm(plain=told_everywhere(workload("hub", held(address={**ADDRESS_AT, "name": "other"})), without="hub")),
            False,
        ),
        (helm(plain=told_everywhere(), code=1), False),
    ],
    ids=[
        "told",
        "ledger-untold",
        "wait-untold",
        "hub-without-login",
        "auth-told-too",
        "auth-gets-login",
        "init-container-alone",
        "config-map-alone",
        "other-variable",
        "other-key",
        "other-secret",
        "not-rendered",
    ],
)
def test_the_published_chart_check_fails_once_a_part_is_not_told_of_the_store(
    monkeypatch: pytest.MonkeyPatch, answer: Answer, passes: bool
) -> None:
    monkeypatch.setattr(subprocess, "run", answer)
    assert fresh_proof.CHECKS[CHECK]() is passes
