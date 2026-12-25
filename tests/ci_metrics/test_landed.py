import io
import json
import re
import subprocess
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from scripts.ci_metrics import __main__ as entry
from scripts.swarm import metrics_outbox

pytestmark = pytest.mark.unit

OWNER = "the-cloud-clockwork"
UNTIL = datetime(2026, 12, 25, 12, tzinfo=UTC)
ARGS = ["landed", "--until", "2026-12-25T12:00:00Z"]
SETTINGS = metrics_outbox.Settings("http://clickhouse:8123", "swarm", "secret")
INSERT = "INSERT INTO swarm.ci_landed FORMAT JSONEachRow"
ALIASED = re.compile(r'(\w+): ?object\(oid: ?"(\w+)"\)')


def ms(when: datetime) -> int:
    return round(when.timestamp() * 1000)


def commit(sha: str, subject: str, hours_ago: float, login: str | None = "octo", name: str = "Octo Cat") -> Any:
    return {
        "oid": sha,
        "message": f"{subject}\n\nbody (#999)",
        "committedDate": (UNTIL - timedelta(hours=hours_ago)).isoformat(),
        "author": {"name": name, "user": {"login": login} if login else None},
    }


class Github:
    def __init__(self) -> None:
        self.defaults: dict[str, str] = {}
        self.branches: dict[tuple[str, str], list[Any]] = {}
        self.pulls: dict[str, list[dict[str, Any]]] = {}
        self.broken: set[str] = set()
        self.since: dict[str, str] = {}
        self.asked: set[str] = set()
        self.last_merge = UNTIL

    def add(self, name: str, branch: str, commits: list[Any], default: str = "main") -> None:
        self.defaults[name] = default
        self.branches[(name, branch)] = commits

    def run(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        assert command[:2] == ["gh", "api"]
        if "graphql" not in command:
            assert any(part.startswith("installation/repositories") for part in command)
            listed = [
                json.dumps({"full_name": f"{OWNER}/{name}", "default_branch": default})
                for name, default in self.defaults.items()
            ]
            return subprocess.CompletedProcess(command, 0, "\n".join(listed), "")
        given = dict(part.split("=", 1) for part in command if re.match(r"\w+=", part))
        assert "email" not in given["query"]
        if given["name"] in self.broken:
            raise subprocess.CalledProcessError(1, command, "", "HTTP 502")
        if "history(" in given["query"]:
            found = self.history(given)
        elif "states:MERGED" in given["query"]:
            found = self.merged(given["branch"])
        else:
            found = self.named(given["query"])
        return subprocess.CompletedProcess(command, 0, json.dumps({"data": {"repository": found}}), "")

    def merged(self, branch: str) -> dict[str, Any]:
        when = self.last_merge.isoformat()
        nodes = [
            {"mergedAt": when, "updatedAt": when}
            for pulls in self.pulls.values()
            for pull in pulls
            if pull["merged"] and pull["baseRefName"] == branch
        ]
        return {"pullRequests": {"pageInfo": {"hasNextPage": False}, "nodes": nodes}}

    def named(self, query: str) -> dict[str, Any]:
        self.asked.update(sha for _, sha in ALIASED.findall(query))
        return {
            alias: {"associatedPullRequests": {"nodes": self.pulls.get(sha, [])}}
            for alias, sha in ALIASED.findall(query)
        }

    def history(self, given: dict[str, str]) -> dict[str, Any]:
        name, rev = given["name"], given["rev"]
        self.since.setdefault(name, given["since"])
        for (repo, branch), commits in self.branches.items():
            if repo == name and commits and rev in (f"refs/heads/{branch}", commits[0]["oid"]):
                break
        else:
            return {"object": None}
        window = [
            item
            for item in commits
            if datetime.fromisoformat(given["since"])
            <= datetime.fromisoformat(item["committedDate"])
            <= datetime.fromisoformat(given["until"])
        ]
        start = int(given.get("after") or 0)
        end = start + 100
        page = {"hasNextPage": end < len(window), "endCursor": str(end)}
        return {
            "object": {
                "oid": commits[0]["oid"],
                "history": {"totalCount": len(window), "pageInfo": page, "nodes": window[start:end]},
            }
        }


class Store:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes]] = []
        self.refused = False

    def post(self, settings: metrics_outbox.Settings, query: str, body: bytes) -> bool:
        assert settings == SETTINGS
        self.sent.append((query, body))
        return True

    def rows(self) -> list[dict[str, Any]]:
        return [json.loads(line) for query, body in self.sent if query == INSERT for line in body.splitlines()]

    def read(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        assert timeout > 0
        assert request.headers["X-clickhouse-user"] == "reader"
        if self.refused:
            raise OSError("HTTP Error 403: Forbidden")
        assert any(query.startswith("CREATE TABLE IF NOT EXISTS swarm.ci_landed ") for query, _ in self.sent)
        newest: dict[str, int] = {}
        for row in self.rows():
            newest[row["ledger"]] = max(newest.get(row["ledger"], 0), row["landed_ms"])
        lines = [json.dumps({"ledger": name, "newest": str(value)}) for name, value in newest.items()]
        return io.BytesIO("\n".join(lines).encode())


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Github:
    fake = Github()
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return fake


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    fake = Store()
    monkeypatch.setattr(metrics_outbox, "post", fake.post)
    monkeypatch.setattr(urllib.request, "urlopen", fake.read)
    monkeypatch.setenv(metrics_outbox.URL_ENV, SETTINGS.url)
    monkeypatch.setenv(metrics_outbox.USER_ENV, SETTINGS.user)
    monkeypatch.setenv(metrics_outbox.PASSWORD_ENV, SETTINGS.password)
    monkeypatch.setenv("AGENTIHOOKS_METRICS_READ_USER", "reader")
    monkeypatch.setenv("AGENTIHOOKS_METRICS_READ_PASSWORD", "secret")
    return fake


@pytest.mark.feature("ci-landed-commits")
def test_a_squash_merge_carries_the_number_that_ends_its_subject(github: Github, store: Store) -> None:
    github.add("antoncore", "dev", [commit("aa1", "Repair the probe of (#7) again (#42)", 1)])
    assert entry.main(ARGS) == 0
    landed = ms(UNTIL - timedelta(hours=1))
    assert store.rows() == [
        {
            "event_id": f"ci-landed:{OWNER}/antoncore:aa1",
            "ledger": f"{OWNER}/antoncore",
            "ts_ms": landed,
            "plan": "",
            "phase": "",
            "slice": "",
            "task": "",
            "branch": "dev",
            "sha": "aa1",
            "landed_ms": landed,
            "pull_request": 42,
            "author": "octo",
        }
    ]


@pytest.mark.feature("ci-landed-commits")
def test_a_direct_push_carries_no_pull_request(github: Github, store: Store) -> None:
    github.add("agentihooks", "dev", [commit("bb1", "Repair the probe", 1), commit("bb2", "Say (#5) in the middle", 2)])
    github.pulls["bb1"] = [
        {"number": 8, "merged": True, "baseRefName": "main"},
        {"number": 9, "merged": False, "baseRefName": "dev"},
    ]
    github.pulls["elsewhere"] = [{"number": 10, "merged": True, "baseRefName": "dev"}]
    assert entry.main(ARGS) == 0
    assert {row["sha"]: row["pull_request"] for row in store.rows()} == {"bb1": 0, "bb2": 0}
    assert github.asked == {"bb1", "bb2"}


@pytest.mark.feature("ci-landed-commits")
def test_github_is_asked_only_about_commits_up_to_the_last_merge(github: Github, store: Store) -> None:
    github.add("agentihub", "dev", [commit("cc2", "Pushed later", 1), commit("cc1", "Merge the branch", 5)])
    github.pulls["cc1"] = [{"number": 11, "merged": True, "baseRefName": "dev"}]
    github.last_merge = UNTIL - timedelta(hours=4)
    assert entry.main(ARGS) == 0
    assert {row["sha"]: row["pull_request"] for row in store.rows()} == {"cc1": 11, "cc2": 0}
    assert github.asked == {"cc1"}


@pytest.mark.feature("ci-landed-commits")
def test_a_commit_without_a_squash_number_takes_the_merged_pull_request_github_names(
    github: Github, store: Store
) -> None:
    github.add("agentihub", "dev", [commit("cc1", "Merge the branch", 1)])
    github.pulls["cc1"] = [
        {"number": 8, "merged": False, "baseRefName": "dev"},
        {"number": 11, "merged": True, "baseRefName": "dev"},
    ]
    assert entry.main(ARGS) == 0
    assert [row["pull_request"] for row in store.rows()] == [11]


@pytest.mark.feature("ci-landed-commits")
def test_a_repository_without_dev_counts_its_default_branch(github: Github, store: Store) -> None:
    github.add("site", "trunk", [commit("dd1", "First", 1)], default="trunk")
    github.add("empty", "main", [])
    assert entry.main(ARGS) == 0
    assert [(row["ledger"], row["branch"]) for row in store.rows()] == [(f"{OWNER}/site", "trunk")]


@pytest.mark.feature("ci-landed-commits")
def test_a_repeated_run_reads_from_the_newest_stored_commit_and_builds_the_same_ids(
    github: Github, store: Store
) -> None:
    github.add("agentihooks", "dev", [commit("ee2", "Second", 2), commit("ee1", "First", 5), commit("ee0", "Old", 90)])
    assert entry.main(ARGS) == 0
    first = {row["event_id"] for row in store.rows()}
    assert datetime.fromisoformat(github.since["agentihooks"]) == UNTIL - timedelta(days=120)
    assert len(first) == 3
    store_before = len(store.rows())
    github.since.clear()
    assert entry.main(ARGS) == 0
    assert datetime.fromisoformat(github.since["agentihooks"]) == UNTIL - timedelta(hours=8)
    again = store.rows()[store_before:]
    assert [row["sha"] for row in again] == ["ee1", "ee2"]
    assert {row["event_id"] for row in again} < first


@pytest.mark.feature("ci-landed-commits")
def test_one_repository_that_fails_loses_no_other_and_ends_the_run_with_its_name(github: Github, store: Store) -> None:
    for name in ("alpha", "broken", "zulu"):
        github.add(name, "dev", [commit(f"f{name[0]}", "Change", 1)])
    github.broken.add("broken")
    with pytest.raises(SystemExit) as failed:
        entry.main(ARGS)
    assert {row["ledger"] for row in store.rows()} == {f"{OWNER}/alpha", f"{OWNER}/zulu"}
    assert f"{OWNER}/broken" in str(failed.value.code)
    assert "HTTP 502" in str(failed.value.code)
    assert "alpha" not in str(failed.value.code)


@pytest.mark.feature("ci-landed-commits")
def test_a_start_from_the_argument_needs_no_stored_time(github: Github, store: Store) -> None:
    store.refused = True
    github.add("agentihooks", "dev", [commit("aa2", "New", 3), commit("aa1", "Old", 30)])
    assert entry.main([*ARGS, "--hours", "24"]) == 0
    assert [row["sha"] for row in store.rows()] == ["aa2"]


@pytest.mark.feature("ci-landed-commits")
def test_a_refused_read_of_the_stored_times_refuses_the_run(github: Github, store: Store) -> None:
    store.refused = True
    github.add("agentihooks", "dev", [commit("aa2", "New", 3)])
    with pytest.raises(SystemExit) as refused:
        entry.main(ARGS)
    assert str(refused.value.code).startswith("ci landed refused: the stored commit times could not be read")
    assert store.rows() == []


@pytest.mark.feature("ci-landed-commits")
def test_a_history_of_many_pages_ships_every_commit_oldest_first(github: Github, store: Store) -> None:
    listed = [commit(f"a{index:04}", "Change", index / 100) for index in range(1205)]
    github.add("agentihooks", "dev", listed)
    assert entry.main(ARGS) == 0
    assert [row["sha"] for row in store.rows()] == [item["oid"] for item in reversed(listed)]


@pytest.mark.parametrize(
    ("login", "name", "stored"),
    [
        ("octo", "octo@example.com", "octo"),
        (None, "Octo Cat", "Octo Cat"),
        (None, "Octo <octo@example.com>", "Octo"),
        (None, "octo@example.com", ""),
    ],
)
@pytest.mark.feature("ci-landed-commits")
def test_no_mail_address_is_stored(github: Github, store: Store, login: str | None, name: str, stored: str) -> None:
    github.add("agentihooks", "dev", [commit("aa1", "Change", 1, login, name)])
    assert entry.main(ARGS) == 0
    assert [row["author"] for row in store.rows()] == [stored]


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("Octo  Cat", "Octo  Cat"),
        ("Octo octo@example.com Cat", "Octo  Cat"),
        ("Octo\ta@b@c\u00a0Cat", "Octo\t\u00a0Cat"),
        (" @ Octo @cat cat@ ", "Octo"),
        ("", ""),
    ],
)
@pytest.mark.feature("ci-landed-commits")
def test_a_name_loses_only_its_mail_words(github: Github, store: Store, name: str, stored: str) -> None:
    github.add("agentihooks", "dev", [commit("aa1", "Change", 1, None, name)])
    assert entry.main(ARGS) == 0
    assert [row["author"] for row in store.rows()] == [stored]


@pytest.mark.feature("ci-landed-commits")
def test_a_long_name_without_a_mail_sign_is_read_quickly(github: Github, store: Store) -> None:
    name = "o" * 100_000
    github.add("agentihooks", "dev", [commit("aa1", "Change", 1, None, name)])
    began = time.process_time()
    assert entry.main(ARGS) == 0
    assert time.process_time() - began < 2
    assert [row["author"] for row in store.rows()] == [name]


@pytest.mark.feature("ci-landed-commits")
def test_a_sink_that_takes_no_rows_fails_the_repository(
    github: Github, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    accept: Callable[..., bool] = store.post
    monkeypatch.setattr(metrics_outbox, "post", lambda sink, query, body: query != INSERT and accept(sink, query, body))
    github.add("agentihooks", "dev", [commit("aa1", "Change", 1)])
    with pytest.raises(SystemExit) as failed:
        entry.main(ARGS)
    assert f"{OWNER}/agentihooks: the metrics sink took 0 of 1 rows" in str(failed.value.code)


@pytest.mark.feature("ci-landed-commits")
def test_the_mode_refuses_without_the_metrics_sink_settings(github: Github, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(metrics_outbox.URL_ENV, raising=False)
    monkeypatch.delenv(metrics_outbox.USER_ENV, raising=False)
    with pytest.raises(SystemExit) as refused:
        entry.main(ARGS)
    assert refused.value.code == "ci landed refused: the metrics sink settings are not set"
