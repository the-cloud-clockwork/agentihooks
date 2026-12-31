from __future__ import annotations

import importlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from hooks.lifecycle.liveness import Snapshot
from hooks.proc import processes
from scripts import owned_launches, process_launch_inventory
from tests.lifecycle.test_owned import process

ROOT = Path(__file__).resolve().parents[2]
GRACE = 259200
ONE, TWO = "1" * 64, "2" * 64


def containers() -> ModuleType:
    return importlib.import_module("hooks.lifecycle.owned_containers")


class Docker:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.proc, self.home = tmp / "proc", tmp / "state"
        boot = self.proc / "sys/kernel/random/boot_id"
        boot.parent.mkdir(parents=True)
        boot.write_text("boot-one")
        self.listed: list[str] = []
        self.calls: list[list[str]] = []
        self.fails: Exception | None = None
        monkeypatch.setattr(containers().shutil, "which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(containers().subprocess, "run", self.run)

    def run(self, argv: list[str], **options: Any) -> SimpleNamespace:
        assert options["timeout"] > 0
        if self.fails:
            raise self.fails
        if argv[1] == "ps":
            assert "label=agentihooks.owner" in argv and "--all" in argv
            return SimpleNamespace(returncode=0, stdout="\n".join(self.listed), stderr="")
        self.calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def sweep(self, now: float, act: bool = True, scope: str = "") -> list[dict[str, Any]]:
        snap = Snapshot("boot-one", now, now, processes(self.proc))
        return containers().sweep_containers(snap, self.home, scope, act, self.proc)

    def reasons(self, now: float, act: bool = True) -> list[tuple[str, str]]:
        return [(row["action"], row["reason"]) for row in self.sweep(now, act)]


@pytest.fixture
def docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Docker:
    return Docker(tmp_path, monkeypatch)


def switch_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(owned_launches.POLICIES, "container", replace(owned_launches.POLICIES["container"], ends=True))


@pytest.mark.feature("owned-containers")
@pytest.mark.parametrize(
    ("owner", "reason"),
    [
        ("boot-one:101:1001", "owner alive"),
        ("boot-one:101", "owner uncertain"),
        ("boot-one:x:1001", "owner uncertain"),
        ("", "owner uncertain"),
    ],
)
def test_a_container_with_a_living_or_unclear_starter_is_kept(
    docker: Docker, monkeypatch: pytest.MonkeyPatch, owner: str, reason: str
) -> None:
    switch_on(monkeypatch)
    process(docker.proc, 101, 1001)
    docker.listed = [f"{ONE} running {owner}"]
    docker.reasons(0)
    assert docker.reasons(10 * GRACE) == [("keep", reason)]
    assert docker.calls == []


@pytest.mark.feature("owned-containers")
@pytest.mark.parametrize("owner", ["boot-one:101:1001", "boot-zero:101:1001"])
def test_a_container_without_its_starter_is_named_after_three_days_and_kept_while_its_kind_is_off(
    docker: Docker, owner: str
) -> None:
    docker.listed = [f"{ONE} running {owner}", f"{TWO} exited {owner}"]
    assert docker.reasons(100) == [("keep", "owner gone, confirmation grace remains")] * 2
    assert docker.reasons(GRACE) == [("keep", "owner gone, confirmation grace remains")] * 2
    gone = "owner gone for the whole grace"
    assert docker.reasons(GRACE + 200) == [("would stop", gone), ("would remove", gone)]
    assert docker.calls == []
    logged = json.loads((docker.home / "gc-owned.jsonl").read_text().splitlines()[-1])
    assert [row["reason"] for row in logged["containers"]] == [gone, gone]


@pytest.mark.feature("owned-containers")
def test_a_switched_on_kind_asks_a_running_container_first_and_removes_an_ended_one(
    docker: Docker, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_on(monkeypatch)
    docker.listed = [f"{ONE} running boot-one:101:1001", f"{TWO} exited boot-one:101:1001"]
    docker.sweep(100)
    assert [row["action"] for row in docker.sweep(GRACE + 200, act=False)] == ["would stop", "would remove"]
    assert docker.calls == []
    assert [row["action"] for row in docker.sweep(GRACE + 300)] == ["stop", "remove"]
    assert docker.calls == [["docker", "stop", "-t", "30", ONE], ["docker", "container", "rm", TWO]]
    outcomes = [json.loads(line) for line in (docker.home / "gc-owned.jsonl").read_text().splitlines()[-2:]]
    assert [(row["id"], row["action"], row["reason"]) for row in outcomes] == [
        (ONE, "stop done", "owner gone for the whole grace"),
        (TWO, "remove done", "owner gone for the whole grace"),
    ]


@pytest.mark.feature("owned-containers")
def test_a_container_that_left_and_came_back_starts_its_grace_over(docker: Docker) -> None:
    line = f"{ONE} running boot-one:101:1001"
    docker.listed = [line]
    docker.sweep(100)
    docker.listed = []
    assert docker.sweep(200) == []
    docker.listed = [line]
    assert docker.reasons(GRACE + 200) == [("keep", "owner gone, confirmation grace remains")]


@pytest.mark.feature("owned-containers")
@pytest.mark.parametrize("fails", [OSError("no daemon"), subprocess.TimeoutExpired("docker", 20)])
def test_a_docker_that_does_not_answer_ends_nothing_and_keeps_the_sweep_going(docker: Docker, fails: Exception) -> None:
    docker.fails = fails
    assert docker.sweep(100) == [{"kind": "container", "action": "error", "reason": type(fails).__name__}]


@pytest.mark.feature("owned-containers")
def test_docker_is_not_asked_where_it_is_missing_or_for_one_folder(
    docker: Docker, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker.fails = AssertionError("asked")
    assert docker.sweep(100, scope="/one") == []
    monkeypatch.setattr(containers().shutil, "which", lambda name: None)
    assert docker.sweep(100) == []


@pytest.mark.feature("owned-containers")
def test_the_existing_sweep_reports_the_containers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.lifecycle import run

    seen: list[tuple[Any, ...]] = []

    def swept(*given: Any) -> list[dict[str, Any]]:
        seen.append(given)
        return [{"kind": "container"}]

    monkeypatch.setattr(run, "sweep_containers", swept)
    snap = Snapshot("boot-one", 1000, 1000)
    report = run.sweep([], snap, tmp_path, scope="/isolated")
    assert report["owned_containers"] == [{"kind": "container"}]
    assert seen == [(snap, tmp_path, "/isolated", False)]


@pytest.mark.feature("owned-containers")
def test_the_label_of_a_drill_names_the_shell_that_runs_it() -> None:
    script = 'source scripts/packaging/owned-label.sh; printf "%s\\n" "${owned[@]}" "$$"; read -r _'
    shell = subprocess.Popen(["bash", "-c", script], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert shell.stdout and shell.stdin
    flag, label, pid = (shell.stdout.readline().strip() for _ in range(3))
    identity = owned_launches.identity(int(pid or 0), Path("/proc"))
    shell.communicate("end\n", timeout=30)
    assert identity and int(pid) == shell.pid
    assert flag == "--label"
    assert label == f"agentihooks.owner={identity['boot_id']}:{identity['pid']}:{identity['start_time']}"


@pytest.mark.feature("owned-containers")
@pytest.mark.parametrize(
    ("start", "refused"),
    [
        ("docker run -d --name one image\n", True),
        ("docker create --name one image\n", True),
        ('docker run -d --name one "${owned[@]}" image\n', False),
        ("docker run --rm image true\n", False),
    ],
)
def test_a_container_that_can_stay_needs_the_label(tmp_path: Path, start: str, refused: bool) -> None:
    folder = tmp_path / "scripts"
    folder.mkdir()
    (folder / "example.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + start)
    [site] = process_launch_inventory.collect(tmp_path)
    found = process_launch_inventory.check(tmp_path, {site.key: "container"})
    assert [error.split(":")[0] for error in found] == (["detached launch without a record"] if refused else [])
