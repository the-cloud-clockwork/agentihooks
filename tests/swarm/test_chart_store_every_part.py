"""The fresh session check of the published chart answers no once a part that opens the store is not told where it is."""

import subprocess

import pytest

from scripts.feature_checks import chart_store_every_part
from scripts.swarm import fresh_proof
from tests.swarm.test_chart_refuses_redis import Answer, helm

pytestmark = pytest.mark.unit
CHECK = "chart-store-every-part"


def part(name: str, *keys: str) -> str:
    return "\n".join([f"kind: Deployment\napp.kubernetes.io/component: {name}", *(f"key: {key}" for key in keys)])


def told_everywhere(*without: str) -> str:
    held = chart_store_every_part.HELD.values()
    return "\n---\n".join(part(name, *held) for name in sorted(chart_store_every_part.PARTS - set(without)))


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize(
    ("answer", "passes"),
    [
        (helm(plain=told_everywhere()), True),
        (helm(plain=told_everywhere("ledger")), False),
        (helm(plain="\n---\n".join([told_everywhere("hub"), part("hub", "probe-address")])), False),
        (helm(plain="\n---\n".join([told_everywhere(), part("auth", "probe-address", "probe-login")])), False),
        (helm(plain=told_everywhere(), code=1), False),
    ],
    ids=["told", "ledger-untold", "hub-without-login", "auth-told-too", "not-rendered"],
)
def test_the_published_chart_check_fails_once_a_part_is_not_told_of_the_store(
    monkeypatch: pytest.MonkeyPatch, answer: Answer, passes: bool
) -> None:
    monkeypatch.setattr(subprocess, "run", answer)
    assert fresh_proof.CHECKS[CHECK]() is passes
