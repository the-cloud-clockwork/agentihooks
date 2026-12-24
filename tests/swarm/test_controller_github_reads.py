"""The tick's detached GitHub jobs read the swarm's repository by owner and name, never through the working folder."""

import subprocess
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import delivery_week, hold_expiry
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick.adapters.host import local_host
from scripts.tick.deadline import Deadline

DELIVERY_SPAWN = True
NOW = 1_797_000_000_000
REPO = "the-cloud-clockwork/agentihooks"
WEEK = datetime(2026, 12, 7, tzinfo=UTC)
FEATURE = "swarm-controller-github-reads"


def _store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    swarm = SwarmConfig("sw", "/gone", max_eng=1, max_ci=0, repo_origin=f"github.com/{REPO}")
    monkeypatch.setattr(store, "config", lambda slug: swarm)
    return store


@pytest.mark.feature("swarm-controller-github-reads")
@pytest.mark.parametrize(("job", "module"), [("delivery week", "delivery_week"), ("hold expiry", "hold_expiry")])
def test_a_tick_start_spawns_the_job_with_the_swarms_github_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str, module: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    spawned: list[list[str]] = []

    def popen(argv: list[str], **options: Any) -> None:
        spawned.append(argv)

    spawner = SimpleNamespace(Popen=popen, DEVNULL=subprocess.DEVNULL)
    monkeypatch.setattr(import_module(f"scripts.swarm.{module}"), "subprocess", spawner)
    probe = hold_expiry.HoldSpec("probe", "merged", hold_expiry.UP, hold_expiry.GITHUB)
    monkeypatch.setattr(hold_expiry, "HOLDS", {"probe": probe})
    host = local_host(_store(monkeypatch), "sw", {})
    assert host.run({"job": job, "now_ms": NOW}, deadline=Deadline.after(5)) is True
    assert len(spawned) == 1
    assert spawned[0][1:3] == ["-m", f"scripts.swarm.{module}"]
    assert spawned[0][-2:] == ["--repo-dir", REPO]


def _recorder(calls: list[dict[str, Any]]) -> Any:
    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append(options)
        joined = " ".join(argv)
        if "full_name" in joined:
            return subprocess.CompletedProcess(argv, 0, "o/r\n", "")
        if "graphql" in joined:
            return subprocess.CompletedProcess(argv, 0, '{"issueCount": 0, "pageInfo": {}, "nodes": []}\n', "")
        return subprocess.CompletedProcess(argv, 0, '{"total_count": 0, "workflow_runs": []}', "")

    return run


@pytest.mark.feature("swarm-controller-github-reads")
def test_a_window_read_by_owner_and_name_points_every_gh_call_at_it_and_a_path_keeps_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    monkeypatch.delenv("GH_REPO", raising=False)
    named: list[dict[str, Any]] = []
    assert delivery_week.read_window(REPO, WEEK, WEEK + timedelta(days=7), _recorder(named)) == ("o/r", [], [])
    assert len(named) == 3
    assert all("cwd" not in options and options["env"]["GH_REPO"] == REPO for options in named)
    pathed: list[dict[str, Any]] = []
    assert delivery_week.read_window(str(tmp_path), WEEK, WEEK + timedelta(days=7), _recorder(pathed)) == (
        "o/r",
        [],
        [],
    )
    assert len(pathed) == 3
    assert all(options["cwd"] == str(tmp_path) and "env" not in options for options in pathed)
