import contextlib
import io
import json
import multiprocessing
import os
from multiprocessing.connection import Connection, wait
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from hooks import config
from scripts import codex_refresh
from tests.codex_fakes import BAO_TOKEN, BAO_URL, NOW, FakeBao, access_token

FLAG = "AGENTIHOOKS_AICODE_TOKEN_REFRESH"
PAIR = {"AH_CX_TOKEN_example": access_token(1), "AH_CX_REFRESH_example": "synthetic-once"}
FRESH = {"access_token": access_token(10), "refresh_token": "synthetic-replacement"}


def _machine(home: Path, authority: bool, channel: Connection, named: bool = False) -> None:
    def opener(request: Any, timeout: int) -> io.BytesIO:
        channel.send(("store", request, timeout))
        return io.BytesIO(channel.recv())

    def grant(refresh: str) -> dict[str, Any]:
        channel.send(("grant", refresh))
        if not channel.recv():
            raise codex_refresh.GrantError(400, "refresh_token_reused")
        return FRESH

    environ = {
        FLAG: str(authority).lower(),
        "AGENTIHOOKS_AICODE_TOKEN_STORE": "openbao",
        "OPENBAO_URL": BAO_URL,
        "OPENBAO_TOKEN": BAO_TOKEN,
    }
    output = io.StringIO()
    home.mkdir()
    state = home / ".agentihooks"
    state.mkdir()
    (state / "state.json").write_text(json.dumps({"codex_renewal_authority": "hive-gq8n"}))
    identity = "hive-gq8n" if not named or home.name == "0" else "hive-j5ba"
    (state / "installation.json").write_text(json.dumps({"created_at": "2026-10-08", "installation_id": "legacy"}))
    (state / "hive-identity.json").write_text(json.dumps({"name": identity}))
    with (
        patch.object(Path, "home", return_value=home),
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": str(state)}),
        patch.object(config, "AGENTIHOOKS_HOME", str(state)),
        contextlib.redirect_stdout(output),
    ):
        result = codex_refresh.main([], environ, codex_refresh.Deps(grant, opener, lambda: NOW))
    channel.send(("done", result, output.getvalue()))
    channel.close()


class _Store:
    def __init__(self, authorities: int) -> None:
        self.bao = FakeBao(PAIR)
        self.authorities = authorities
        self.attempts: list[str] = []
        self.results: list[tuple[int, str]] = []
        self.waiting: list[tuple[Connection, bytes]] = []
        self.reads = 0

    def reply(self, channel: Connection) -> bool:
        message = channel.recv()
        if message[0] == "store":
            request, timeout = message[1:]
            response = self.bao(request, timeout).read()
            if request.get_method() == "GET" and self.reads < self.authorities:
                self.reads += 1
                self.waiting.append((channel, response))
                if self.reads == self.authorities:
                    for pending, snapshot in self.waiting:
                        pending.send(snapshot)
            else:
                channel.send(response)
        elif message[0] == "grant":
            self.attempts.append(message[1])
            assert message[1] == PAIR["AH_CX_REFRESH_example"]
            channel.send(len(self.attempts) == 1)
        else:
            assert message[0] == "done"
            self.results.append((message[1], message[2]))
            return False
        return True


def _two_machines(
    tmp_path: Path, second_authority: bool, *, named: bool = False
) -> tuple[list[str], list[tuple[int, str]], FakeBao]:
    ctx = multiprocessing.get_context("fork")
    store = _Store(1 if named else 1 + second_authority)
    processes = []
    channels = []
    for index, authority in enumerate((True, second_authority)):
        parent, child = ctx.Pipe()
        process = ctx.Process(target=_machine, args=(tmp_path / str(index), authority, child, named))
        process.start()
        child.close()
        processes.append(process)
        channels.append(parent)
    try:
        while channels:
            ready = wait(channels, timeout=20)
            assert ready, "synthetic renewal machines stopped answering"
            for channel in cast(list[Connection], ready):
                if not store.reply(channel):
                    channels.remove(channel)
                    channel.close()
    finally:
        for channel in channels:
            channel.close()
        for process in processes:
            process.join(timeout=15)
            if process.is_alive():
                process.terminate()
                process.join(timeout=15)
    assert all(process.exitcode == 0 for process in processes)
    assert (tmp_path / "0" / ".agentihooks" / codex_refresh.LOCK_FILE).is_file()
    if second_authority and not named:
        assert (tmp_path / "1" / ".agentihooks" / codex_refresh.LOCK_FILE).is_file()
    return store.attempts, store.results, store.bao


@pytest.mark.feature("codex-single-renewal-authority")
def test_two_authority_machines_reuse_one_key_and_keep_the_successful_rotation(tmp_path: Path) -> None:
    attempts, results, bao = _two_machines(tmp_path, True)
    assert attempts == [PAIR["AH_CX_REFRESH_example"]] * 2
    assert sorted(result for result, _ in results) == [0, 1]
    assert sum("refresh_token_reused" in output for _, output in results) == 1
    assert sum("refreshed" in output for _, output in results) == 1
    assert len(bao.writes) == 1
    assert bao.data["AH_CX_TOKEN_example"] == FRESH["access_token"]
    assert bao.data["AH_CX_REFRESH_example"] == FRESH["refresh_token"]


@pytest.mark.feature("codex-single-renewal-authority")
def test_two_named_machines_with_true_flags_submit_the_shared_key_once(tmp_path: Path) -> None:
    attempts, results, bao = _two_machines(tmp_path, True, named=True)
    assert attempts == [PAIR["AH_CX_REFRESH_example"]]
    assert len(bao.writes) == 1
    assert bao.data["AH_CX_REFRESH_example"] == FRESH["refresh_token"]
    assert sorted(result for result, _ in results) == [0, 0]
    assert any(codex_refresh.NOT_AUTHORITY in output for _, output in results)


@pytest.mark.feature("codex-single-renewal-authority")
def test_a_disabled_second_authority_makes_no_store_or_grant_request(tmp_path: Path) -> None:
    attempts, results, bao = _two_machines(tmp_path, False)
    assert len(attempts) == 1
    assert sorted(result for result, _ in results) == [0, 0]
    assert any(codex_refresh.NOT_AUTHORITY in output for _, output in results)
    assert len(bao.writes) == 1
    assert bao.data["AH_CX_TOKEN_example"] == FRESH["access_token"]
    assert bao.data["AH_CX_REFRESH_example"] == FRESH["refresh_token"]
