"""The operator cut the release wait, the apply wait and the fleet red wait: a running swarm's admission composes no
check on a task's ``after_release``, a Doctor tune task's unapplied dependency or a pull request red only from
checks shared across the repository. A task none of those used to admit is admitted now."""

import json
import subprocess
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from scripts.swarm import readiness
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick.adapters import github

pytestmark = pytest.mark.unit

SLUG = "sw"
REPO = "o/r"
PR_URL = f"https://github.com/{REPO}/pull/9"


def task(task_id: str, **fields: Any) -> dict[str, Any]:
    return {"id": task_id, "title": f"title {task_id}", "phase": "p1", "state": "open", "lane": "eng", **fields}


def doc(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"overview": "o", "tasks": tasks, "phases": [{"id": "p1", "title": "build", "depends_on": []}]}


class FakeLedger:
    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document

    def metadata(self, slug: str) -> dict[str, Any]:
        return {"_meta": {"rev": 1}}

    def state(self, slug: str) -> dict[str, Any]:
        return self.document


def _fleet_red_listing() -> str:
    """A saved listing where ``PR_URL`` is red only from a check three other recent pull requests also fail."""
    at = datetime.now(UTC).isoformat()
    mine = [[PR_URL, [["Tests", "FAILURE", at]]]]
    others = [[f"https://github.com/{REPO}/pull/{n}", [["Tests", "FAILURE", at]]] for n in range(1, 4)]
    return json.dumps([*mine, *others])


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from tests.store_double import StoreDouble

    saved = RedisStore(StoreDouble())
    saved.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=0, repo_origin=f"github.com/{REPO}", template="doctor"))
    saved.redis.set(saved.key(SLUG, f"fleet-red-pulls:{REPO}"), _fleet_red_listing())

    def rest(caller: str, args: list[str], *, timeout: float, **options: object) -> subprocess.CompletedProcess[str]:
        refs = [{"ref": "refs/tags/v9.9.9", "object": {"sha": "sha"}}]
        return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(refs), "")

    monkeypatch.setattr(github.github_reads, "rest", rest)
    return saved


@pytest.mark.feature("claim-admission-no-release-apply-fleet-red-wait")
def test_a_running_swarm_admits_a_task_no_release_apply_or_fleet_red_wait_held(store: RedisStore) -> None:
    rows = [
        task("release", after_release="v9.9.9"),
        task("fix", kind="code", state="done"),
        task("tune", kind="tune", depends_on=["fix"]),
        task("fleet", pr_url=PR_URL),
    ]
    view = readiness.Source(store, cast(LedgerClient, FakeLedger(doc(rows)))).snapshot(SLUG)

    assert view.admits(view.rows["release"]) is True
    assert view.admits(view.rows["tune"]) is True
    assert view.admits(view.rows["fleet"]) is True
