"""The refresh job reads the swarm's repository by the name its settings hold, on a machine with no checkout folder."""

import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.ci_budget import defects, flakes
from scripts.swarm import ci_speed, commands, grafana_alerts, lab_control, langfuse, lease, queue_priority, refresh_job
from scripts.swarm.health import standing
from scripts.swarm.store import RedisStore, SwarmConfig

CI_SPEED_READ = True
NOW_MS = int(datetime(2026, 12, 24, 12, 0, tzinfo=UTC).timestamp() * 1000)
FLAKY = "tests/swarm/test_page.py::test_reload"
GITHUB_STEPS = ("ci speed", "defects", "flakes")
GH = """
import io, json, os, sys, zipfile

path = sys.argv[2]
if "{owner}/{repo}" in path:
    path = path.replace("{owner}/{repo}", os.environ.get("GH_REPO") or sys.exit("no repository named"))
if not path.startswith("repos/o/r/"):
    sys.exit(f"HTTP 404: {path}")
path = path.removeprefix("repos/o/r/")
run = {
    "id": 1, "event": "pull_request", "status": "completed", "conclusion": "success", "head_branch": "eng-1",
    "head_sha": "abc", "created_at": "2026-12-24T11:00:00Z", "run_started_at": "2026-12-24T11:00:00Z",
    "updated_at": "2026-12-24T11:20:00Z", "run_attempt": 1,
}
gate = {
    "id": 9, "name": "Gate \\u2014 Required", "created_at": "2026-12-24T11:19:00Z",
    "started_at": "2026-12-24T11:19:00Z", "completed_at": "2026-12-24T11:20:00Z", "conclusion": "success",
    "html_url": "https://github.com/o/r/actions/runs/1/job/9",
}
if path.startswith("actions/workflows/test.yml/runs?"):
    print(json.dumps({"workflow_runs": [run] if "status=success" in path else []}))
elif path.startswith("actions/runs/1/jobs"):
    print(json.dumps(gate))
elif path.startswith("actions/artifacts?"):
    print("77")
elif path == "actions/artifacts/77/zip":
    budget = {"over_budget": [{"test": "FLAKY", "runs": ["31", "32"]}]}
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as written:
        written.writestr("flake-budget.json", json.dumps(budget))
    sys.stdout.buffer.write(archive.getvalue())
elif not path.startswith("commits?"):
    sys.exit(f"HTTP 404: {path}")
""".replace("FLAKY", FLAKY)


class Ledger:
    def __init__(self) -> None:
        self.filed: list[tuple[str, str]] = []

    def state(self, slug: str) -> dict[str, list[dict[str, str]]]:
        return {"tasks": []}

    def followup(self, slug: str, text: str, **kwargs: object) -> None:
        self.filed.append((slug, text))


@pytest.mark.feature("refresh-job-no-checkout")
def test_the_job_reads_speed_overruns_and_flaky_tests_with_no_checkout_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.store_double import StoreDouble

    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(f"#!{sys.executable}\n{GH}")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(gh.parent), prepend=":")
    for name in ("GH_REPO", "HIVE_GITHUB_AUTH_MODE"):
        monkeypatch.delenv(name, raising=False)
    for module in (queue_priority, langfuse, grafana_alerts):
        monkeypatch.setattr(module, "refresh", lambda *args: [])
    monkeypatch.setattr(commands, "hive_id", lambda: "home")
    store, ledger = RedisStore(StoreDouble()), Ledger()
    store.create(SwarmConfig("sw", str(tmp_path / "gone"), 2, 1, repo_origin="github.com/o/r"))
    assert lease.acquire(store, "sw", "home") is not None

    actions = refresh_job.run(store, "sw", ledger, NOW_MS)

    logged = capsys.readouterr().err
    assert "skipped" not in logged and "failed" not in logged, logged
    speed = ci_speed.get(store.redis, "sw")
    assert speed is not None
    assert (speed["minutes"], speed["runs"], speed["at"]) == (20.0, 1, NOW_MS)
    assert standing.read(store.redis, "sw")["ci_overrun"]["value"] == 20.0
    assert [slug for slug, _ in ledger.filed] == ["sw"]
    assert actions == [
        "updated the standing ci overrun finding for a pull request Tests run over fifteen minutes",
        "filed a ledger follow up for a test flaky in 2 dev runs within seven days",
    ]
    assert not store.redis.exists(refresh_job.lock_key(store, "sw"))


@pytest.mark.feature("refresh-job-no-checkout")
@pytest.mark.parametrize("remote", ["git@github.com:o/r.git", "git@gitlab.com:o/r.git"])
def test_a_swarm_with_no_stored_origin_reads_by_its_checkout_origin_and_never_by_its_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], remote: str
) -> None:
    from tests.store_double import StoreDouble

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text(f'[remote "origin"]\n\turl = {remote}\n')
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", str(tmp_path), 2, 1))
    seen: list[str] = []
    others: list[str] = []

    def refresh(slug: str, config: SwarmConfig, *rest: object) -> list[str]:
        seen.append(config.repo)
        return []

    for module in (ci_speed, defects, flakes):
        monkeypatch.setattr(module, "refresh", refresh)
    for name, module in {"queue": queue_priority, "langfuse": langfuse, "grafana": grafana_alerts}.items():
        monkeypatch.setattr(module, "refresh", lambda *args, name=name: others.append(name) or [])
    for step in refresh_job.refreshes(store, "sw", cast(Any, Ledger()), NOW_MS):
        assert step() == []
    named = "github" in remote
    assert seen == (["o/r"] * 3 if named else [])
    assert others == ["queue", "langfuse", "grafana"]
    said = [line for line in capsys.readouterr().err.splitlines() if "names no GitHub repository" in line]
    skipped = [f"sw: step {name} skipped: {tmp_path} names no GitHub repository" for name in GITHUB_STEPS]
    assert said == ([] if named else skipped)


@pytest.mark.feature("lab-flakes-reach-tick-budget")
def test_the_flake_step_reads_the_lab_its_swarm_names_with_the_token_of_this_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", str(tmp_path), 2, 1, lab_url="http://lab:8800", repo_origin="github.com/o/r"))
    asked: list[tuple[str, bool]] = []

    def rows(url: str, environ: Mapping[str, str]) -> list[dict[str, str]]:
        asked.append((url, environ is os.environ))
        return []

    monkeypatch.setattr(lab_control, "flakes", rows)
    monkeypatch.setattr(flakes, "read_budget", lambda *args: None)
    refresh_job.refreshes(store, "sw", cast(Any, Ledger()), NOW_MS)[3]()
    assert asked == [("http://lab:8800", True)]
