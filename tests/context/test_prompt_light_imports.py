"""What the store steps of a prompt load in a fresh interpreter, which a busy machine pays for on every prompt."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UNUSED = (
    "scripts.inbox.cli",
    "scripts.inbox.wake",
    "scripts.tick.ports.contracts",
    "scripts.tick.ports.source_control",
    "cryptography.hazmat.primitives.serialization.ssh",
)
PROBE = """
import json, sys
from hooks.context import inbox_delivery, swarm_heartbeat
from scripts.inbox import hook_records
from scripts.swarm import hook_redis, store
name = inbox_delivery.identity({"AGENTIHOOKS_AGENT_NAME": "bob"})
print(json.dumps([name, sorted(set(sys.modules) & set(json.loads(sys.argv[1])))]))
"""


@pytest.mark.feature("prompt-store-steps-load-light")
def test_the_store_steps_of_a_prompt_load_no_module_they_never_use() -> None:
    found = subprocess.run(
        [sys.executable, "-c", PROBE, json.dumps(UNUSED)], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert found.returncode == 0, found.stderr
    assert json.loads(found.stdout.splitlines()[-1]) == ["bob", []]


@pytest.mark.feature("prompt-store-steps-load-light")
def test_a_session_without_a_name_in_its_environment_is_named_by_the_message_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.context import inbox_delivery
    from scripts.inbox import cli

    monkeypatch.setattr(cli, "registered_name", lambda: "registered")
    assert inbox_delivery.identity({}) == "registered"
    assert inbox_delivery.identity({"AGENTIHOOKS_AGENT_NAME": "bob"}) == "bob"


@pytest.mark.feature("prompt-store-steps-load-light")
def test_the_tick_ports_still_give_every_name_they_list() -> None:
    from scripts.tick import ports
    from scripts.tick.ports import contracts, tools

    assert {name: getattr(ports, name) for name in ports.__all__} == {
        name: getattr(tools if name == "Tools" else contracts, name) for name in ports.__all__
    }
    with pytest.raises(AttributeError, match="no attribute 'Nothing'"):
        _ = ports.Nothing
