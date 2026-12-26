"""A session launched for a proof swarm opens the store its launcher named, never the live one the env files name."""

import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import nats as nats_py
import pytest

from scripts import init_agent, operator_env, runtime_env
from scripts.events.config import INLINE_CREDENTIALS
from tests.events.nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")

CHECKOUT = Path(__file__).resolve().parents[1]
PROOF = "proof-323133-t1749-1"
NORMAL = "rig-grade-swarm"
OWN_NATS = "nats://127.0.0.1:4391"
LIVE_NATS = "nats://user:livesecret@127.0.0.1:4222"
OWN_REDIS = "redis://127.0.0.1:6391/0"
LIVE = {
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_BUS": "nats",
    "AGENTIHOOKS_BUS_URL": LIVE_NATS,
    "AGENTIHOOKS_BUS_CREDENTIALS": "openbao:live/nats",
    "AGENTIHOOKS_BUS_BIND": "1",
    "AGENTIHOOKS_BUS_SCOPED": "1",
    "AGENTIHOOKS_BUS_SWARMS": NORMAL,
    "AGENTIHOOKS_BUS_REPLICAS": "3",
    "AGENTIHOOKS_BUS_COPIED_STORES": "inbox",
    "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
    "AGENTIHOOKS_STATE_BACKEND": "bus",
    "AGENTIHOOKS_STATE_BUS_BUCKETS": "names",
    "REDIS_URL": "redis://127.0.0.1:6379/0",
}
LOAD = "from scripts import install; install._load_claude_runtime_env(); import hooks.config"
SHOW = f"{LOAD}; import json, os; print(json.dumps(dict(os.environ)))"
WRITE = f"{LOAD}; from scripts.swarm.store import redis_client; redis_client().set('own-store-probe', 'kept')"


def _home(tmp_path: Path, live: dict[str, str]) -> dict[str, str]:
    """The environment of a machine whose env files name the live store."""
    state = tmp_path / "machine" / ".agentihooks"
    state.mkdir(parents=True)
    (state / ".env").write_text("AGENTIHOOKS_MIN_QUOTA_PCT=99\n")
    (state / "swarm-client.env").write_text("".join(f"{name}={value}\n" for name, value in live.items()))
    return {"HOME": str(state.parent), "AGENTIHOOKS_HOME": str(state), "PATH": os.environ["PATH"]}


def _session(machine: dict[str, str], named: dict[str, str], swarm: str, code: str) -> str:
    """What `code` prints in a session the launcher starts for `swarm`, after every env file had its turn."""
    ledger = {"LEDGER_DIR": f"{machine['HOME']}/own-ledger"}
    environ = {**machine, **ledger, **named, "AGENTIHOOKS_SWARM": swarm, init_agent.SPAWN: "1"}
    operator_env.fill(environ)
    launched = init_agent._launch_environ(environ, "master", False)
    script = operator_env.source_line(launched) + init_agent._swarm_exports(launched)
    script += shlex.join([sys.executable, "-c", code])
    done = subprocess.run(["bash", "-c", script], env=machine, cwd=CHECKOUT, capture_output=True, text=True, timeout=90)
    assert done.returncode == 0, done.stderr[-3000:]
    return done.stdout


def _shown(machine: dict[str, str], named: dict[str, str], swarm: str) -> dict[str, str]:
    return json.loads(_session(machine, named, swarm, SHOW).splitlines()[-1])


def _streams(url: str) -> list[str]:
    async def read() -> list[str]:
        client = await nats_py.connect(url)
        try:
            return [str(info.config.name) for info in await client.jetstream().streams_info()]
        finally:
            await client.close()

    return asyncio.run(read())


@pytest.mark.feature("proof-session-own-store")
@pytest.mark.parametrize(("swarm", "opened"), [(PROOF, "own"), (NORMAL, "live")])
def test_a_session_writes_only_to_the_server_of_its_swarm(tmp_path: Path, swarm: str, opened: str) -> None:
    with running(tmp_path / "own") as own, running(tmp_path / "live") as live:
        store = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_SWARM_STORE_CREATE": "1"}
        machine = _home(tmp_path, {**store, "AGENTIHOOKS_BUS_URL": live})
        _session(machine, {**store, "AGENTIHOOKS_BUS_URL": own}, swarm, WRITE)
        assert {"own": bool(_streams(own)), "live": bool(_streams(live))} == {
            "own": opened == "own",
            "live": opened == "live",
        }


@pytest.mark.feature("proof-session-own-store")
def test_a_proof_on_nats_keeps_its_address_credentials_reference_and_store(tmp_path: Path) -> None:
    named = {
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": OWN_NATS,
        "AGENTIHOOKS_BUS_CREDENTIALS": "/proof/bus.creds",
        "AGENTIHOOKS_BUS_SWARMS": PROOF,
    }
    seen = _shown(_home(tmp_path, LIVE), named, PROOF)
    own = {**dict.fromkeys(LIVE, ""), **named, "AGENTIHOOKS_SWARM_STORE": "records"}
    assert {name: seen.get(name) for name in LIVE} == own
    assert seen["AGENTIHOOKS_MIN_QUOTA_PCT"] == "99"


@pytest.mark.feature("proof-session-own-store")
def test_a_proof_that_names_no_credentials_gets_none_of_the_live_ones(tmp_path: Path) -> None:
    named = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": OWN_NATS}
    assert _shown(_home(tmp_path, LIVE), named, PROOF)["AGENTIHOOKS_BUS_CREDENTIALS"] == ""


@pytest.mark.feature("proof-session-own-store")
def test_a_proof_on_records_carries_no_redis_address(tmp_path: Path) -> None:
    named = {
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": OWN_NATS,
        "AGENTIHOOKS_SWARM_REDIS_URL": OWN_REDIS,
    }
    seen = _shown(_home(tmp_path, LIVE), named, PROOF)
    assert (seen["AGENTIHOOKS_SWARM_STORE"], seen["AGENTIHOOKS_BUS_URL"]) == ("records", OWN_NATS)
    assert (seen["AGENTIHOOKS_SWARM_REDIS_URL"], seen["REDIS_URL"]) == ("", "")


@pytest.mark.feature("proof-session-own-store")
def test_a_normal_swarm_session_takes_the_env_files_as_before(tmp_path: Path) -> None:
    named = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": OWN_NATS, "AGENTIHOOKS_SWARM_REDIS_URL": OWN_REDIS}
    seen = _shown(_home(tmp_path, LIVE), named, NORMAL)
    assert {name: seen.get(name) for name in LIVE} == LIVE
    assert "AGENTIHOOKS_SWARM_REDIS_URL" not in seen
    exports = init_agent._swarm_exports({**named, "AGENTIHOOKS_SWARM": NORMAL})
    assert "AGENTIHOOKS_SWARM_STORE" not in exports and "AGENTIHOOKS_SWARM_REDIS_URL" not in exports
    assert runtime_env.shell_kept({**named, "AGENTIHOOKS_SWARM": NORMAL}) == set()


@pytest.mark.feature("proof-session-own-store")
@pytest.mark.parametrize(
    ("named", "told"),
    [
        ({}, "AGENTIHOOKS_BUS_URL"),
        ({"AGENTIHOOKS_BUS": "nats"}, "AGENTIHOOKS_BUS_URL"),
        ({"AGENTIHOOKS_BUS_URL": OWN_NATS}, "AGENTIHOOKS_BUS"),
        ({"AGENTIHOOKS_SWARM_STORE": "redis", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": OWN_NATS}, "2.17.1581"),
        ({"AGENTIHOOKS_SWARM_REDIS_URL": OWN_REDIS}, "2.17.1581"),
        (
            {
                "AGENTIHOOKS_BUS": "nats",
                "AGENTIHOOKS_BUS_URL": OWN_NATS,
                "AGENTIHOOKS_BUS_CREDENTIALS": f"{INLINE_CREDENTIALS} livesecret",
            },
            "AGENTIHOOKS_BUS_CREDENTIALS",
        ),
    ],
)
def test_a_proof_launch_that_names_no_store_refuses_and_prints_no_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], named: dict[str, str], told: str
) -> None:
    runtime = tmp_path / "runtime"
    environ = {
        **_home(tmp_path, LIVE),
        **named,
        "XDG_RUNTIME_DIR": str(runtime),
        "AGENTIHOOKS_SWARM": PROOF,
        "AGENTIHOOKS_AGENT_NAME": "master",
    }
    argv = ["--dir", str(tmp_path), "--name", "master", "--agent", "claude", "--host", "herdr", "--dry-run"]
    assert init_agent.main(argv, environ) == 2
    printed = "".join(capsys.readouterr())
    assert told in printed and PROOF in printed
    assert "livesecret" not in printed and OWN_NATS not in printed
    assert not list(runtime.rglob("*.sh"))
