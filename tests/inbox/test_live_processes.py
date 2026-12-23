"""The processes of this host and the connections of a real Redis, as someone about to move the records reads them."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox import live_processes
from scripts.swarm import store
from tests.inbox.test_write_stop_nats import PW, RealRedis

HELD = """
import socket, sys, time
if sys.argv[1] != "none":
    held = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
    held.sendall(f"AUTH swarm {sys.stdin.readline()}\\r\\n".encode())
    held.recv(100)
print("up", flush=True)
time.sleep(600)
"""


@pytest.fixture
def server(tmp_path: Path) -> Iterator[RealRedis]:
    found = RealRedis(tmp_path)
    found.users.touch()
    try:
        found.start()
        yield found
    finally:
        found.stop()


def installation(folder: Path, release: str) -> tuple[Path, Path]:
    """A Python whose environment holds this release of agentihooks."""
    program = folder / release / "bin" / "python"
    program.parent.mkdir(parents=True)
    program.symlink_to(sys.executable)
    packages = folder / release / "lib" / "python3" / "site-packages" / f"agentihooks-{release}.dist-info"
    packages.mkdir(parents=True)
    return program, packages


@pytest.mark.feature("records-live-processes")
def test_a_process_of_an_older_release_or_with_a_redis_connection_stands_in_the_way(
    server: RealRedis, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "held.py"
    script.write_text(HELD)
    monkeypatch.setattr(store, "redis_client", lambda: server.user("swarm"))
    children: dict[str, subprocess.Popen[str]] = {}
    folders: dict[str, Path] = {}
    cases = {"old": ("2.17.9", "none"), "new": ("2.18.0", "none"), "open": ("2.18.1", str(server.port))}
    cases["upgraded"] = ("2.18.2", "none")
    try:
        for name, (release, port) in cases.items():
            program, folders[name] = installation(tmp_path, release)
            earlier = folders[name].stat().st_mtime - 60
            os.utime(folders[name], (earlier, earlier))
            children[name] = subprocess.Popen(
                [str(program), str(script), port, "a-secret"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            given, told = children[name].stdin, children[name].stdout
            assert given is not None and told is not None
            given.write(f"{PW}\n")
            given.flush()
            assert told.readline() == "up\n"
        later = folders["upgraded"].stat().st_mtime + 120
        os.utime(folders["upgraded"], (later, later))

        assert live_processes.main(["--older-than", "2.18.0", "--port", str(server.port), "--server"]) == 1
        printed = capsys.readouterr().out
        found: list[dict[str, Any]] = [json.loads(line) for line in printed.splitlines()]
        named = {process.pid: name for name, process in children.items()}
        mine = {named[row["pid"]]: row for row in found if row.get("pid") in named}
        assert {name: row["release"] for name, row in mine.items()} == {
            "old": "2.17.9",
            "open": "2.18.1",
            "upgraded": "before 2.18.2",
        }
        assert {row["runs"] for row in mine.values()} == {"held.py"}
        assert mine["open"]["redis connections"] == [f"127.0.0.1:{server.port}"]
        assert [(row["redis user"], row["from"]) for row in found if "redis user" in row] == [("swarm", "127.0.0.1")]
        assert "a-secret" not in printed and PW not in printed
    finally:
        for process in children.values():
            process.kill()
            process.wait(20)


@pytest.mark.feature("records-live-processes")
def test_a_process_that_ends_during_the_look_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "7").mkdir()
    monkeypatch.setattr(live_processes, "PROC", tmp_path)
    assert list(live_processes.rows({6379})) == []
