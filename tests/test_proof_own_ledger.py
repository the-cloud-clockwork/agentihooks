"""A session launched for a proof swarm opens the ledger folder its launcher named, never the live ledger the env files
name, unless a setting says that the proof works on the live one on purpose."""

import json
import os
import shlex
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import init_agent, operator_env
from scripts.swarm import runtime
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_v2 import proof_swarm
from scripts.tick.adapters import writer_client
from tests.store_double import StoreDouble

CHECKOUT = Path(__file__).resolve().parents[1]
PROOF, NORMAL = "proof-323133-t1749-1", "rig-grade-swarm"
SETTING = "AGENTIHOOKS_PROOF_LEDGER"
STORE = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://127.0.0.1:4391"}
LIVE_URL, LIVE_DATABASE = "https://live.invalid:8765", "postgresql://live.invalid/ledger"
LIVE = {
    "AGENTIHOOKS_DEPLOYMENT": "remote",
    "AGENTIHOOKS_HOSTED_LEDGER_URL": LIVE_URL,
    "AGENTIHOOKS_SWARM_DATABASE_URL": LIVE_DATABASE,
    "LEDGER_URL": LIVE_URL,
    "SWARM_URL": LIVE_URL,
}
RENDERED = f"os.environ['AGENTIHOOKS_HOSTED_LEDGER_URL'] = {LIVE_URL!r}"
SHOW = """
import json, os
from scripts import install
install._load_claude_runtime_env(shell_wins={shell_wins})
{rendered}
import hooks.config
from scripts.swarm_ledger import hosted_probe, ledger_link
from scripts.swarm_ledger.repository import postgres
print(json.dumps({{
    "folder": str(ledger_link.folder()),
    "address": ledger_link.base(),
    "hosted": hosted_probe.address(),
    "database": postgres.url(os.environ),
    "setting": os.environ.get("AGENTIHOOKS_PROOF_LEDGER"),
}}))
"""


def _machine(tmp_path: Path) -> dict[str, str]:
    """The environment of a computer whose env files name the live ledger."""
    state = tmp_path / "machine" / ".agentihooks"
    state.mkdir(parents=True)
    (state / ".env").write_text("".join(f"{name}={value}\n" for name, value in LIVE.items()))
    return {"HOME": str(state.parent), "AGENTIHOOKS_HOME": str(state), "PATH": os.environ["PATH"]}


def _opened(
    machine: dict[str, str], named: dict[str, str], swarm: str, shell_wins: bool = False, rendered: str = ""
) -> dict[str, Any]:
    """The ledger a session of the swarm works on, after every env file had its turn."""
    launcher: Any = init_agent
    environ = {**machine, **STORE, **named, "AGENTIHOOKS_SWARM": swarm, init_agent.SPAWN: "1"}
    operator_env.fill(environ)
    launched = launcher._launch_environ(environ, "master", False)
    script = operator_env.source_line(launched) + launcher._swarm_exports(launched)
    script += shlex.join([sys.executable, "-c", SHOW.format(shell_wins=shell_wins, rendered=rendered)])
    pane = {**machine, **LIVE}
    done = subprocess.run(["bash", "-c", script], env=pane, cwd=CHECKOUT, capture_output=True, text=True, timeout=90)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.feature("proof-session-own-ledger")
@pytest.mark.parametrize("shell_wins", [False, True], ids=["claude", "codex"])
@pytest.mark.parametrize("rendered", ["", RENDERED], ids=["plain", "hosted address in the rendered settings"])
def test_a_proof_session_opens_the_ledger_folder_its_launcher_named(
    tmp_path: Path, shell_wins: bool, rendered: str
) -> None:
    folder = str(tmp_path / "own-ledger")
    named = {"LEDGER_DIR": folder, "LEDGER_PORT": "9871"}
    assert _opened(_machine(tmp_path), named, PROOF, shell_wins, rendered) == {
        "folder": folder,
        "address": "http://127.0.0.1:9871",
        "hosted": "",
        "database": None,
        "setting": "own",
    }


@pytest.mark.feature("proof-session-own-ledger")
def test_a_live_address_the_launcher_inherited_is_not_taken_for_the_proofs_own(tmp_path: Path) -> None:
    folder = str(tmp_path / "own-ledger")
    seen = _opened(_machine(tmp_path), {**LIVE, "LEDGER_DIR": folder}, PROOF)
    assert (seen["folder"], seen["hosted"], seen["database"]) == (folder, "", None)
    assert seen["address"] == "http://127.0.0.1:8765"


@pytest.mark.feature("proof-session-own-ledger")
@pytest.mark.parametrize(
    ("swarm", "named", "setting"),
    [(PROOF, {SETTING: "served"}, "served"), (NORMAL, {}, None)],
    ids=["served", "normal"],
)
def test_a_proof_on_the_live_ledger_by_setting_and_a_normal_swarm_open_the_live_one(
    tmp_path: Path, swarm: str, named: dict[str, str], setting: str | None
) -> None:
    seen = _opened(_machine(tmp_path), named, swarm)
    assert (seen["address"], seen["hosted"], seen["database"]) == (LIVE_URL, LIVE_URL, LIVE_DATABASE)
    assert seen["setting"] == setting


@pytest.mark.feature("proof-session-own-ledger")
@pytest.mark.parametrize("named", ["nothing", "live address", "shared folder", "folder of the env files"])
def test_a_proof_launch_that_names_no_ledger_of_its_own_refuses_and_prints_no_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], named: str
) -> None:
    machine = _machine(tmp_path)
    kept = tmp_path / "kept-ledger"
    if named == "folder of the env files":
        (Path(machine["AGENTIHOOKS_HOME"]) / "ledger.env").write_text(f"LEDGER_DIR={kept}\n")
    given = {
        "nothing": {},
        "live address": LIVE,
        "shared folder": {"LEDGER_DIR": str(Path(machine["HOME"]) / "development-ledger")},
        "folder of the env files": {"LEDGER_DIR": str(kept)},
    }[named]
    session = {
        "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
        "AGENTIHOOKS_SWARM": PROOF,
        "AGENTIHOOKS_AGENT_NAME": "master",
    }
    argv = ["--dir", str(tmp_path), "--name", "master", "--agent", "claude", "--host", "herdr", "--dry-run"]
    assert init_agent.main(argv, {**machine, **STORE, **given, **session}) == 2
    printed = "".join(capsys.readouterr())
    assert PROOF in printed and "LEDGER_DIR" in printed and f"{SETTING}=served" in printed
    assert LIVE_DATABASE not in printed and LIVE_URL not in printed
    assert not list((tmp_path / "runtime").rglob("*.sh"))


@pytest.mark.feature("proof-session-own-ledger")
@pytest.mark.parametrize(
    ("swarm", "setting", "asks"),
    [(PROOF, "own", False), (PROOF, "served", True), (NORMAL, "own", True), ("proof-swarm", "own", True)],
)
def test_only_a_proof_on_its_own_ledger_leaves_the_writer_of_this_computer_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swarm: str, setting: str, asks: bool
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", swarm)
    monkeypatch.setenv(SETTING, setting)
    monkeypatch.chdir(tmp_path)
    with socket.socket(socket.AF_UNIX) as writer:
        writer.bind("writer.sock")
        writer.listen()
        if asks:
            writer_client.connected(1, Path("writer.sock")).close()
        else:
            with pytest.raises(OSError, match="own ledger"):
                writer_client.connected(1, Path("writer.sock"))


def _launched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: RedisStore, slug: str) -> dict[str, str]:
    """The environment the tick hands the launcher for an agent of the swarm."""
    handed: dict[str, str] = {}

    def run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        if "init-agent" in argv:
            handed.update(kwargs["env"])
        return SimpleNamespace(returncode=1, stdout="", stderr="stopped by the test")

    monkeypatch.setenv(SETTING, "served")
    monkeypatch.setattr(runtime, "connect", lambda: store)
    rig: Any = runtime.HerdrRuntime(home=tmp_path, run=run)
    argv = ["agentihooks", "init-agent", "--dir", str(tmp_path), "--agent", "claude", "--profile", "engineer"]
    with pytest.raises(runtime.SpawnError):
        rig._launch(store.config(slug), "eng", "t1", "engineer@323133-0001", argv)
    return handed


@pytest.mark.feature("proof-session-own-ledger")
@pytest.mark.parametrize(
    ("slug", "scratch", "setting"), [(PROOF, True, None), (PROOF, False, "served"), (NORMAL, False, None)]
)
def test_the_tick_says_served_only_for_a_proof_made_on_the_shared_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slug: str, scratch: bool, setting: str | None
) -> None:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(slug, str(tmp_path), 1, 0, scratch=scratch))
    assert _launched(tmp_path, monkeypatch, store, slug).get(SETTING) == setting


@pytest.mark.feature("proof-session-own-ledger")
@pytest.mark.parametrize("already", [False, True], ids=["new", "made before the mark"])
def test_the_tick_says_served_for_a_proof_the_controller_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, already: bool
) -> None:
    from tests.test_swarm_v2_proof_swarm import Ledger

    store = RedisStore(StoreDouble())
    if already:
        store.create(SwarmConfig(PROOF, str(tmp_path), 1, 0, scratch=True))
    entry = {"swarm": PROOF, "agent": "engineer@323133-3110", "task": "t1749", "repo": str(tmp_path)}
    ledger: Any = Ledger(named=PROOF)
    proof_swarm.reconcile({proof_swarm.SCRATCH_ENV: json.dumps([entry])}, store, "", ledger)
    assert store.config(PROOF).scratch
    assert _launched(tmp_path, monkeypatch, store, PROOF).get(SETTING) == "served"
