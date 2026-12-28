import argparse

import pytest

from scripts.events.nats import TLS_END_LINE
from scripts.gates import Who
from scripts.swarm import cli, master_critical
from scripts.swarm.store import RedisStore, SwarmError
from tests.swarm.test_master_critical import MINUTE, Alerts, Forced, alerts, critical  # noqa: F401
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit
SAID = "the new master could not start: no Claude account has room for a master"


@pytest.mark.parametrize(
    "printed, reason",
    [
        ("{refusal}\n{tls_end}\n", "{refusal}"),
        ("{tls_end}\n{refusal}\n", "{refusal}"),
        ('{{"swarm": "sw"}}\n\n{refusal}\nclosing the store\n', "{refusal}"),
        ("swarm: an earlier refusal\n{refusal}\n", "{refusal}"),
        ("starting\nValueError: no hive answered\n\n", "ValueError: no hive answered"),
    ],
)
@pytest.mark.feature("swarm-master-critical")
def test_a_failed_forced_start_keeps_the_refusal_its_command_printed_and_never_the_line_of_the_tls_end(
    store: RedisStore,  # noqa: F811
    alerts: Alerts,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    printed: str,
    reason: str,
) -> None:
    cli.failed(argparse.Namespace(), Who.from_env(), SwarmError(SAID))
    said = {"refusal": capsys.readouterr().err.strip(), "tls_end": TLS_END_LINE}
    at = critical(store, Forced())

    line = master_critical.ended(store, "sw", at, 1, printed.format(**said), at + MINUTE)

    [attempt] = master_critical.read(store, "sw")["attempts"]
    assert said["refusal"] == f"{master_critical.REFUSAL_PREFIX}{SAID}"
    assert attempt["reason"] == reason.format(**said)
    assert line == f"forced master up of swarm sw at 1970-01-01 00:30Z failed: {attempt['reason']}"
