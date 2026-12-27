"""A tick started by hand for a proof swarm works on the ledger folder of the proof, never on the live ledger that the env
files or the shell name; the tick of every other swarm keeps the live one."""

import os
from argparse import Namespace
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from hooks.context import documentation_session
from scripts import herdr_gc, operator_env
from scripts.swarm import cli, tick_reaper
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import hosted_probe, ledger_link, storage
from scripts.swarm_ledger.storage_migration import hosted
from scripts.tick.adapters import writer_client
from tests.store_double import StoreDouble
from tests.test_proof_own_ledger import LIVE, LIVE_DATABASE, LIVE_URL, NORMAL, PROOF, SETTING, _machine

HOST, SWARM = "swarm tick", "swarm <id> tick"
COMMANDS = pytest.mark.parametrize("command", [HOST, SWARM])
SHELLS = pytest.mark.parametrize("shell", ["", NORMAL, PROOF], ids=["no swarm", "a real swarm", "the proof"])


def _look() -> dict[str, Any]:
    """The ledger this process works on now."""
    try:
        writer_client.connected(1, Path("no-writer.sock")).close()
    except OSError as reason:
        writer = "refused" if "own ledger" in str(reason) else "asked"
    else:
        writer = "asked"
    return {
        "folder": str(ledger_link.folder()),
        "address": ledger_link.base(),
        "hosted": hosted_probe.address(),
        "database": storage.shared(),
        "writer": writer,
    }


def _store(tmp_path: Path, *swarms: tuple[str, bool]) -> RedisStore:
    store = RedisStore(StoreDouble())
    for slug, scratch in swarms:
        store.create(SwarmConfig(slug, str(tmp_path), 1, 0, scratch=scratch))
    return store


@pytest.fixture
def ticked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[dict[str, Any]]]:
    """Runs one tick command on a computer whose env files name the live ledger and gives the ledger in force at every
    step that reads one."""
    seen: list[dict[str, Any]] = []

    def tickable(slug: str) -> bool:
        seen.append(_look())
        return True

    def run_tick(store: RedisStore, slug: str, scheduled: bool = False) -> list[str]:
        seen.append(_look())
        return []

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_tickable", tickable)
    monkeypatch.setattr(cli, "run_tick", run_tick)
    monkeypatch.setattr(cli, "_reconcile_services", lambda: None)
    monkeypatch.setattr(cli.timer, "installed_refusal", lambda: "")
    monkeypatch.setattr(tick_reaper, "reap", lambda: [])
    monkeypatch.setattr(operator_env, "classifier", lambda environ: [])
    monkeypatch.setattr(documentation_session, "schedule_retry", lambda: None)
    monkeypatch.setattr(herdr_gc, "run", lambda *args, **kwargs: [])
    monkeypatch.setattr(hosted, "server_secret", lambda: "made-up")

    def tick(
        command: str, store: RedisStore, named: dict[str, str], slug: str = PROOF, filed: str = ""
    ) -> list[dict[str, Any]]:
        environ = {**_machine(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path / "runtime"), **named}
        (Path(environ["AGENTIHOOKS_HOME"]) / "ledger.env").write_text(filed)
        with patch.dict(os.environ, environ, clear=True):
            if command == HOST:
                cli.cmd_tick(store, None)
            else:
                cli.cmd_swarm_tick(store, Namespace(slug=slug))
        return seen

    vars(tick)["seen"] = seen
    return tick


@pytest.mark.feature("proof-tick-own-ledger")
@COMMANDS
@SHELLS
@pytest.mark.parametrize("inherited", [{}, LIVE], ids=["env files name it", "the shell names it too"])
def test_a_tick_of_a_proof_opens_the_ledger_folder_of_the_proof(
    tmp_path: Path, ticked: Callable[..., list[dict[str, Any]]], command: str, shell: str, inherited: dict[str, str]
) -> None:
    folder = str(tmp_path / "own-ledger")
    named = {**inherited, "LEDGER_DIR": folder, "LEDGER_PORT": "9871"}
    if shell:
        named["AGENTIHOOKS_SWARM"] = shell
    own = {
        "folder": folder,
        "address": "http://127.0.0.1:9871",
        "hosted": "",
        "database": None,
        "writer": "refused",
    }
    assert ticked(command, _store(tmp_path, (PROOF, True)), named) == [own] * (2 if command == HOST else 1)


@pytest.mark.feature("proof-tick-own-ledger")
def test_a_tick_of_a_proof_leaves_out_the_port_and_host_the_env_files_filled_in(
    tmp_path: Path, ticked: Callable[..., list[dict[str, Any]]]
) -> None:
    filed = "LEDGER_HOST=live.invalid\nLEDGER_PORT=9999\n"
    named = {"LEDGER_DIR": str(tmp_path / "own-ledger")}
    seen = ticked(HOST, _store(tmp_path, (PROOF, True)), named, filed=filed)
    assert [look["address"] for look in seen] == ["http://127.0.0.1:8765"] * 2


@pytest.mark.feature("proof-tick-own-ledger")
@COMMANDS
@pytest.mark.parametrize("kind", ["real swarm", "made on the shared ledger", "made by the controller", "says served"])
def test_a_tick_of_every_other_swarm_opens_the_live_ledger(
    tmp_path: Path, ticked: Callable[..., list[dict[str, Any]]], command: str, kind: str
) -> None:
    slug = NORMAL if kind == "real swarm" else PROOF
    store = _store(tmp_path, (slug, kind in ("made by the controller", "says served")))
    if kind == "made by the controller":
        store.redis.set(store.key(slug, "served-ledger"), "1")
    seen = ticked(command, store, {**LIVE, **({SETTING: "served"} if kind == "says served" else {})}, slug)
    assert len(seen) == (2 if command == HOST else 1)
    for look in seen:
        assert (look["address"], look["hosted"], look["database"]) == (LIVE_URL, LIVE_URL, LIVE_DATABASE)
        assert look["writer"] == "asked"


@pytest.mark.feature("proof-tick-own-ledger")
def test_every_proof_of_one_store_ticks_on_the_ledger_folder_the_tick_names(
    tmp_path: Path, ticked: Callable[..., list[dict[str, Any]]]
) -> None:
    folder = str(tmp_path / "own-ledger")
    store = _store(tmp_path, (PROOF, True), ("proof-323133-t1749-2", True))
    seen = ticked(HOST, store, {**LIVE, "LEDGER_DIR": folder})
    assert len(seen) == 4
    assert {(look["folder"], look["hosted"], look["database"], look["writer"]) for look in seen} == {
        (folder, "", None, "refused")
    }


@pytest.mark.feature("proof-tick-own-ledger")
def test_a_store_that_also_holds_a_real_swarm_ticks_on_the_live_ledger(
    tmp_path: Path, ticked: Callable[..., list[dict[str, Any]]]
) -> None:
    seen = ticked(HOST, _store(tmp_path, (PROOF, True), (NORMAL, False)), LIVE)
    assert len(seen) == 4
    assert {look["database"] for look in seen} == {LIVE_DATABASE}


@pytest.mark.feature("proof-tick-own-ledger")
@COMMANDS
@pytest.mark.parametrize("named", ["nothing", "shared folder", "folder of the env files"])
def test_a_tick_of_a_proof_that_names_no_ledger_refuses_and_prints_no_value(
    tmp_path: Path, ticked: Any, command: str, named: str
) -> None:
    shared = {"LEDGER_DIR": str(tmp_path / "machine" / "development-ledger")}
    given = {**LIVE, **(shared if named == "shared folder" else {})}
    filed = f"LEDGER_DIR={tmp_path / 'kept-ledger'}\n" if named == "folder of the env files" else ""
    with pytest.raises(SwarmError) as refused:
        ticked(command, _store(tmp_path, (PROOF, True)), given, filed=filed)
    said = str(refused.value)
    assert PROOF in said and "LEDGER_DIR" in said and f"{SETTING}=served" in said
    assert LIVE_URL not in said and LIVE_DATABASE not in said
    assert ticked.seen == []
