import base64
import io
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime, timedelta, tzinfo
from email.message import Message
from http.client import IncompleteRead, RemoteDisconnected
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pytest
import yaml

from scripts import ci_image_cleanup as cleanup

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
APP = "agentihooks-worker"


class Clock(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "Clock":
        return cls.fromisoformat(NOW.isoformat())


def digest(number: int) -> str:
    return f"sha256:{number:064x}"


def running(*numbers: int, start: float = 15.1, end: float = 0.1) -> dict[str, Any]:
    return {
        "from": (NOW - timedelta(days=start)).isoformat(),
        "to": (NOW - timedelta(days=end)).isoformat(),
        "digests": [digest(number) for number in numbers],
    }


class GitHub:
    def __init__(self) -> None:
        self.versions: dict[str, list[dict[str, Any]]] = {APP: []}
        self.parts: dict[str, list[str]] = {}
        self.lists: list[tuple[dict[str, Any], str]] = [(running(999), "main")]
        self.unseen: list[str] = []
        self.broken: set[str] = set()
        self.retagged: set[int] = set()
        self.locked: set[int] = set()
        self.deleted: list[int] = []
        self.tokens: list[tuple[str, str]] = []
        self.logins: set[str] = set()
        self.uncounted = 0

    def add(self, number: int, *tags: str, parts: tuple[int, ...] = (), days: float = 40, package: str = APP) -> None:
        created = NOW - timedelta(days=days) + timedelta(seconds=number)
        row = {
            "id": number,
            "name": digest(number),
            "metadata": {"container": {"tags": list(tags)}},
            "created_at": created.isoformat(),
        }
        self.versions.setdefault(package, []).append(row)
        self.parts[digest(number)] = [digest(part) for part in parts]

    def fetch(self, url: str, headers: dict[str, str], method: str = "GET") -> bytes:
        parsed = urlparse(url)
        if parsed.path == "/token":
            self.logins.add(base64.b64decode(headers["Authorization"].removeprefix("Basic ")).decode())
            return b'{"token": "registry"}'
        if parsed.path.endswith("/tags/list"):
            package = parsed.path.removeprefix("/v2/the-cloud-clockwork/").removesuffix("/tags/list")
            rows = self.versions.get(package, [])
            tags = [tag for row in rows for tag in row["metadata"]["container"]["tags"]] + self.unseen
            last = parse_qs(parsed.query).get("last", [""])[0]
            return json.dumps({"tags": sorted(tag for tag in tags if tag > last)[: cleanup.TAGS_PAGE]}).encode()
        if "/manifests/" in parsed.path:
            name = parsed.path.rsplit("/", 1)[1]
            if name in self.broken:
                raise urllib.error.HTTPError(url, 403, "denied", None, None)  # pyright: ignore[reportArgumentType]
            found = [{"digest": part} for part in self.parts[name]]
            return json.dumps({"manifests": found} if found else {}).encode()
        match = re.fullmatch(r"/orgs/the-cloud-clockwork/packages/container/([^/]+)(/versions)?(/\d+)?", parsed.path)
        assert match, url
        package = unquote(match[1])
        self.tokens.append((method, headers["Authorization"]))
        if not match[2]:
            return json.dumps({"version_count": len(self.versions.get(package, [])) + self.uncounted}).encode()
        if match[3]:
            return self._one(url, int(match[3][1:]), method)
        page = int(parse_qs(parsed.query)["page"][0])
        return json.dumps(self.versions.get(package, [])[(page - 1) * 100 : page * 100]).encode()

    def _one(self, url: str, number: int, method: str) -> bytes:
        if method == "GET":
            original = next(row for rows in self.versions.values() for row in rows if row["id"] == number)
            tags = ["lab"] if number in self.retagged else original["metadata"]["container"]["tags"]
            return json.dumps({"metadata": {"container": {"tags": tags}}}).encode()
        assert method == "DELETE"
        if number in self.locked:
            raise urllib.error.HTTPError(url, 403, "denied", None, None)  # pyright: ignore[reportArgumentType]
        self.deleted.append(number)
        return b""

    def gh(self, path: str) -> bytes:
        named = {
            f"running-images-{(NOW - timedelta(days=age)).date()}": (age, found, branch)
            for age, (found, branch) in enumerate(self.lists)
        }
        if path.endswith("/zip"):
            index = int(path.split("/")[-2])
            packed = io.BytesIO()
            with zipfile.ZipFile(packed, "w") as archive:
                archive.writestr("running-images.json", json.dumps(self.lists[index][0]))
            return packed.getvalue()
        assert path.startswith("repos/the-cloud-clockwork/antoncore/actions/artifacts?name=")
        name = parse_qs(urlparse(path).query)["name"][0]
        if name not in named:
            return b'{"artifacts": []}'
        index, _, branch = named[name]
        row = {"id": index, "expired": False, "workflow_run": {"head_branch": branch}}
        return json.dumps({"artifacts": [row]}).encode()


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(cleanup, "fetch", fake.fetch)
    monkeypatch.setattr(cleanup, "gh", fake.gh)
    monkeypatch.setattr(cleanup, "datetime", Clock)
    monkeypatch.setattr(cleanup, "PACKAGES", (APP,))
    monkeypatch.setenv("READ_TOKEN", "reader")
    monkeypatch.setenv("GITHUB_TOKEN", "writer")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return fake


def run(root: Path, *arguments: str, apply: bool = True) -> int:
    report = str(root / "report.json")
    return cleanup.main(["--root", str(root), "--report", report, *arguments, *(["--apply"] if apply else [])])


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_an_untagged_part_of_a_tagged_image_is_kept(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2)
    github.add(3, parts=(2,))
    github.add(4, "sha-abc", parts=(1, 3))
    github.add(5)
    assert run(tmp_path) == 0
    assert github.deleted == [5]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("tag", ["lab", "dev", "release", "2.17.1582", "dev-1234567", "tools-1"])
def test_every_tagged_version_stays(github: GitHub, tmp_path: Path, tag: str) -> None:
    github.add(1, tag, days=400)
    assert run(tmp_path) == 0
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_an_image_younger_than_fourteen_days_keeps_its_older_parts(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2, parts=(1,), days=13)
    github.add(3, days=15)
    assert run(tmp_path) == 0
    assert github.deleted == [3]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_a_hive_image_stays_forty_five_days_with_its_parts(
    github: GitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hive = "agentihooks-hive-worker"
    monkeypatch.setattr(cleanup, "PACKAGES", (APP, hive))
    github.add(1, days=44)
    github.add(2, days=60, package=hive)
    github.add(3, parts=(2,), days=44, package=hive)
    github.add(4, days=46, package=hive)
    assert run(tmp_path) == 0
    assert github.deleted == [1, 4]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_an_image_the_cluster_ran_is_kept_with_its_parts(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2, parts=(1,))
    github.add(3)
    github.lists = [(running(999), "main"), (running(2, start=20, end=5), "main")]
    assert run(tmp_path) == 0
    assert github.deleted == [3]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_an_image_stays_while_the_cluster_runs_one_of_its_parts(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2)
    github.add(3, parts=(1, 2))
    github.add(4, parts=(3,))
    github.add(5)
    github.lists = [(running(1), "main")]
    assert run(tmp_path) == 0
    assert github.deleted == [5]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_a_digest_written_in_the_repository_is_kept(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "pins.md").write_text(f"pinned: app@{digest(1)}")
    assert run(tmp_path) == 0
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize(
    "lists",
    [
        [],
        [(running(999, start=10), "main")],
        [(running(999, start=20, end=3), "main")],
        [(running(999, start=2), "main"), (running(999, start=20, end=5), "main")],
        [(running(999), "somebody")],
        [(running(), "main")],
    ],
    ids=["none", "short", "old", "gap", "other branch", "empty"],
)
def test_nothing_is_deleted_unless_the_lists_cover_fifteen_days(
    github: GitHub, tmp_path: Path, lists: list[tuple[dict[str, Any], str]], capsys: pytest.CaptureFixture[str]
) -> None:
    github.add(1)
    github.lists = lists
    assert run(tmp_path) == 1
    assert github.deleted == []
    assert run(tmp_path, apply=False) == 0
    assert "do not cover" in capsys.readouterr().out


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_lists_that_follow_each_other_cover_the_days_together(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.lists = [(running(999, start=8), "main"), (running(999, start=16, end=7), "dev")]
    assert run(tmp_path) == 0
    assert github.deleted == [1]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_a_listing_names_the_versions_and_deletes_nothing(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2, "dev")
    assert run(tmp_path, apply=False) == 0
    assert github.deleted == []
    assert json.loads((tmp_path / "report.json").read_text())["delete"] == {APP: [digest(1)]}


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_build_tag_listing_keeps_running_images_parts_grace_and_pins(github: GitHub, tmp_path: Path) -> None:
    github.add(1, "dev-1234567", parts=(2,))
    github.add(2)
    github.add(3, "sha-" + "a" * 40)
    github.add(4, "dev-" + "b" * 40, days=13)
    github.add(5, "dev-7654321")
    (tmp_path / "values.yaml").write_text(f"image: ghcr.io/example@{digest(5)}")
    github.lists = [(running(999), "main"), (running(1, start=20, end=5), "main")]

    assert run(tmp_path, "--include-build-tags", apply=False) == 0
    assert github.deleted == []
    report = json.loads((tmp_path / "report.json").read_text())
    assert [row["digest"] for row in report["candidates"][APP]] == [digest(3)]
    assert report["candidates"][APP][0]["tags"] == ["sha-" + "a" * 40]
    assert report["newest_candidate_age_seconds"][APP] == 40 * 86400 - 3
    assert report["delete"] == {}
    assert report["protection"] == {
        "runtime_history_covered": True,
        "runtime_history_days": 15,
        "checkout_digests": 1,
        "antoncore_main_and_open_changes": False,
        "pod_and_chart_tags": False,
        "complete": False,
    }


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize(
    "tags",
    [
        ("dev",),
        ("release",),
        ("lab",),
        ("v1.2.3",),
        ("tools-1",),
        ("dev-1234567", "v1.2.3"),
        ("dev-unrecognized",),
        ("sha-1234567",),
    ],
)
def test_build_tag_listing_keeps_release_mixed_and_unknown_tags(
    github: GitHub, tmp_path: Path, tags: tuple[str, ...]
) -> None:
    github.add(1, *tags, parts=(2,))
    github.add(2)
    assert run(tmp_path, "--include-build-tags", apply=False) == 0
    assert json.loads((tmp_path / "report.json").read_text())["candidates"][APP] == []
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_build_tag_listing_refuses_apply_before_reading_registry(
    github: GitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.add(1, "dev-1234567")
    monkeypatch.delenv("READ_TOKEN")
    monkeypatch.delenv("GITHUB_TOKEN")
    assert run(tmp_path, "--include-build-tags") == 1
    assert github.deleted == []
    assert github.tokens == []
    assert not (tmp_path / "report.json").exists()


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_build_tag_listing_discloses_missing_runtime_coverage(github: GitHub, tmp_path: Path) -> None:
    github.add(1, "dev-1234567")
    github.lists = []
    assert run(tmp_path, "--include-build-tags", apply=False) == 0
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["protection"]["runtime_history_covered"] is False
    assert report["protection"]["complete"] is False
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_versions_on_every_page_are_read(github: GitHub, tmp_path: Path) -> None:
    for number in range(100, 350):
        github.add(number, f"t{number}")
    github.add(1)
    assert run(tmp_path) == 0
    assert github.deleted == [1]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_an_image_goes_before_its_parts_and_the_budget_holds(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2)
    github.add(3, parts=(1,))
    github.add(4, parts=(1, 2))
    assert run(tmp_path, "--budget", "3") == 0
    assert github.deleted == [3, 4, 1]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_an_image_tagged_since_the_list_keeps_its_parts(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2, parts=(1,))
    github.add(3)
    github.retagged = {2}
    assert run(tmp_path) == 0
    assert github.deleted == [3]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_a_refused_delete_fails_the_run_and_keeps_the_parts(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.add(2, parts=(1,))
    github.add(3)
    github.locked = {2}
    assert run(tmp_path) == 1
    assert github.deleted == [3]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_a_manifest_that_cannot_be_read_stops_its_package(
    github: GitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cleanup, "PACKAGES", (APP, "agentihooks-swarm"))
    github.add(1)
    github.add(2, "dev")
    github.add(3, package="agentihooks-swarm")
    github.broken = {digest(2)}
    assert run(tmp_path) == 1
    assert github.deleted == [3]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_a_tag_the_listing_missed_stops_its_package(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.unseen = ["moved-while-reading"]
    assert run(tmp_path) == 1
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_the_app_only_reads_and_the_workflow_token_only_deletes(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    assert run(tmp_path) == 0
    assert set(github.tokens) == {("GET", "Bearer reader"), ("DELETE", "Bearer writer")}
    assert github.logins == {"token:reader"}


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_a_listing_shorter_than_the_package_stops_it(github: GitHub, tmp_path: Path) -> None:
    github.add(1)
    github.uncounted = 1
    assert run(tmp_path) == 1
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize(("code", "asked", "calls"), [(403, "7", 2), (403, None, 1), (429, None, 2)])
def test_a_read_waits_as_long_as_github_asks(
    monkeypatch: pytest.MonkeyPatch, code: int, asked: str | None, calls: int
) -> None:
    waits: list[float] = []
    seen: list[str] = []

    def refuse_once(request: urllib.request.Request, timeout: int) -> io.BytesIO:
        seen.append(request.full_url)
        if len(seen) > 1:
            return io.BytesIO(b"done")
        headers = Message()
        if asked:
            headers["Retry-After"] = asked
        raise urllib.error.HTTPError(request.full_url, code, "slow down", headers, None)

    monkeypatch.setattr(urllib.request, "urlopen", refuse_once)
    monkeypatch.setattr(cleanup.time, "sleep", waits.append)
    if calls == 1:
        with pytest.raises(urllib.error.HTTPError):
            cleanup.fetch("https://api.github.com/x", {})
    else:
        assert cleanup.fetch("https://api.github.com/x", {}) == b"done"
        assert waits == [int(asked or 1)]
    assert len(seen) == calls


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("fault", [RemoteDisconnected("no response"), IncompleteRead(b"half"), ConnectionResetError()])
@pytest.mark.parametrize(("method", "calls"), [("GET", 2), ("DELETE", 1)])
def test_a_read_whose_connection_ends_is_asked_again_and_a_delete_is_not(
    monkeypatch: pytest.MonkeyPatch, fault: Exception, method: str, calls: int
) -> None:
    seen: list[str] = []

    def drop_once(request: urllib.request.Request, timeout: int) -> io.BytesIO:
        seen.append(request.full_url)
        if len(seen) > 1:
            return io.BytesIO(b"done")
        raise fault

    monkeypatch.setattr(urllib.request, "urlopen", drop_once)
    monkeypatch.setattr(cleanup.time, "sleep", lambda seconds: None)
    if calls == 1:
        with pytest.raises(type(fault)):
            cleanup.fetch("https://api.github.com/x", {}, method)
    else:
        assert cleanup.fetch("https://api.github.com/x", {}, method) == b"done"
    assert len(seen) == calls


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_an_answer_cut_short_stops_its_package_and_not_the_run(
    github: GitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def cut(url: str, headers: dict[str, str], method: str = "GET") -> bytes:
        if url.endswith(f"/{APP}/manifests/{digest(2)}"):
            raise IncompleteRead(b"half")
        return github.fetch(url, headers, method)

    monkeypatch.setattr(cleanup, "PACKAGES", (APP, "agentihooks-swarm"))
    monkeypatch.setattr(cleanup, "fetch", cut)
    github.add(1)
    github.add(2, "dev")
    github.add(3, package="agentihooks-swarm")
    assert run(tmp_path) == 1
    assert github.deleted == [3]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_the_workflow_deletes_weekly_and_by_hand_only_when_asked() -> None:
    path = Path(__file__).parents[1] / ".github/workflows/image-cleanup.yml"
    workflow = yaml.safe_load(path.read_text())
    assert workflow[True]["schedule"] == [{"cron": "20 5 * * 0"}]
    assert workflow[True]["workflow_dispatch"]["inputs"]["delete"]["default"] is False
    job = workflow["jobs"]["clean"]
    assert job["permissions"] == {"contents": "read", "packages": "write"}
    token = next(step for step in job["steps"] if step.get("id") == "app-token")["with"]
    assert {key: value for key, value in token.items() if key.startswith("permission-")} == {
        "permission-actions": "read",
        "permission-contents": "read",
        "permission-packages": "read",
        "permission-pull-requests": "read",
    }
    step = next(step for step in job["steps"] if "scripts.ci_image_cleanup" in step.get("run", ""))
    assert step["env"]["APPLY"] == "${{ (github.event_name == 'schedule' || inputs.delete) && 'yes' || '' }}"
    assert step["run"].rstrip().endswith(" ${APPLY:+--apply}")
    assert workflow[True]["workflow_dispatch"]["inputs"]["build_tags"]["default"] is False
    assert "--image-references image-references.json" in step["run"]


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_build_listing_keeps_live_tag_and_hive_grace(github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    hive = "agentihooks-hive-worker"
    github.add(1, "dev-1234567", parts=(2,), days=60, package=hive)
    github.add(2, days=60, package=hive)
    github.add(3, "dev-7654321", days=46, package=hive)
    github.add(4, "sha-" + "a" * 40, days=40, package=hive)
    reports = cleanup.inspect(
        cleanup.Packages("reader", "writer"),
        hive,
        set(),
        NOW,
        include_build_tags=True,
        protected_tags={"dev-1234567"},
    )
    assert [version.id for version in reports.delete] == [3]
    assert github.deleted == []


def inventory_git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Inventory",
            "-c",
            "user.email=inventory@example.test",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"},
    ).stdout.strip()


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_repository_inventory_keeps_main_and_open_change_pins(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    origin = tmp_path / "source"
    origin.mkdir()
    inventory_git(origin, "init", "--initial-branch=inventory")
    (origin / "values.yaml").write_text(f"image: example@{digest(1)}\ntag: dev-1234567\n")
    inventory_git(origin, "add", ".")
    inventory_git(origin, "commit", "-m", "Main fixture")
    main = inventory_git(origin, "rev-parse", "HEAD")
    (origin / "change.yaml").write_text(f"pin: {digest(2)}\ntag: sha-" + "a" * 40)
    inventory_git(origin, "add", ".")
    inventory_git(origin, "commit", "-m", "Open change fixture")
    change = inventory_git(origin, "rev-parse", "HEAD")
    checkout = tmp_path / "antoncore-source"
    checkout.mkdir()
    inventory_git(checkout, "init", "--initial-branch=inventory")
    inventory_git(checkout, "remote", "add", "origin", str(origin))
    calls: list[str] = []

    def source(path: str) -> bytes:
        calls.append(path)
        if path.endswith("/git/ref/heads/main"):
            return json.dumps({"object": {"sha": main}}).encode()
        if "/pulls?" in path:
            page = int(parse_qs(urlparse(path).query)["page"][0])
            rows = (
                [{"number": number, "head": {"sha": change}, "base": {"sha": main}} for number in range(100)]
                if page == 1
                else []
            )
            return json.dumps(rows).encode()
        if "/tarball/" in path:
            return subprocess.run(
                ["git", "-C", str(origin), "archive", "--prefix=source/", "--format=tar.gz", path.rsplit("/", 1)[1]],
                capture_output=True,
                check=True,
            ).stdout
        if "/git/trees/" in path:
            commit = path.split("/git/trees/")[1].split("?")[0]
            rows = [
                {"type": "blob", "sha": line.split()[2]}
                for line in inventory_git(origin, "ls-tree", "-r", commit).splitlines()
            ]
            return json.dumps({"truncated": False, "tree": rows}).encode()
        raise AssertionError(f"source blobs must use local git, not REST: {path}")

    monkeypatch.setattr(cleanup, "gh", source)
    monkeypatch.setenv("READ_TOKEN", "reader")
    monkeypatch.chdir(tmp_path)
    pins, tags, snapshots = cleanup.repository_pins()
    assert pins == {digest(1), digest(2)}
    assert tags == {"dev-1234567", "sha-" + "a" * 40}
    assert snapshots["main"] == main
    assert len(snapshots) == 201
    assert not any("/git/blobs/" in path for path in calls)
    assert not any("/git/trees/" in path for path in calls)
    assert sum("/tarball/" in path for path in calls) == 2
    assert "5 API requests, 2 archives" in capsys.readouterr().out


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("fault", ["refused", "cut", "compressed", "expanded", "members"])
def test_failed_source_fetch_stops_before_registry(
    github: GitHub,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fault: str,
) -> None:
    origin = tmp_path / "source"
    origin.mkdir()
    inventory_git(origin, "init", "--initial-branch=inventory")
    (origin / "values.yaml").write_text(f"pin: {digest(1)}")
    inventory_git(origin, "add", ".")
    inventory_git(origin, "commit", "-m", "Archive fixture")
    main = inventory_git(origin, "rev-parse", "HEAD")
    checkout = tmp_path / "antoncore-source"
    checkout.mkdir()
    inventory_git(checkout, "init", "--initial-branch=inventory")
    inventory_git(checkout, "remote", "add", "origin", str(origin))
    github.add(1, "dev-1234567")
    github.lists[0][0].update(
        {
            "pods": [],
            "charts": [f"ghcr.io/the-cloud-clockwork/{APP}:dev-1234567"],
            "unread_charts": [],
        }
    )
    refs = tmp_path / "references.json"
    refs.write_text(
        json.dumps(
            {
                "observed_at": NOW.isoformat(),
                "sources": ["pods", "workloads", "runner_sets"],
                "images": [f"ghcr.io/the-cloud-clockwork/{APP}:dev-1234567"],
            }
        )
    )

    def source(path: str) -> bytes:
        if "/actions/artifacts" in path:
            return github.gh(path)
        if path.endswith("/git/ref/heads/main"):
            return json.dumps({"object": {"sha": main}}).encode()
        if "/pulls?" in path:
            return b"[]"
        if "/tarball/" in path:
            if fault == "refused":
                raise subprocess.CalledProcessError(1, ["gh", "api", path])
            packed = subprocess.run(
                ["git", "-C", str(origin), "archive", "--prefix=source/", "--format=tar.gz", main],
                capture_output=True,
                check=True,
            ).stdout
            return packed[:-8] if fault == "cut" else packed
        if "/git/trees/" in path:
            return b'{"truncated": false, "tree": []}'
        raise AssertionError(path)

    monkeypatch.setattr(cleanup, "gh", source)
    monkeypatch.chdir(tmp_path)
    limits = {"compressed": "ARCHIVE_COMPRESSED_BYTES", "expanded": "ARCHIVE_BYTES", "members": "ARCHIVE_MEMBERS"}
    if fault in limits:
        monkeypatch.setattr(cleanup, limits[fault], 1, raising=False)
    assert run(tmp_path, "--include-build-tags", "--image-references", str(refs), apply=False) == 1
    assert github.tokens == []
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("age,sources", [(2, ["pods", "workloads", "runner_sets"]), (0, ["pods"])])
def test_live_inventory_refuses_stale_or_partial_sources(tmp_path: Path, age: int, sources: list[str]) -> None:
    path = tmp_path / "references.json"
    path.write_text(
        json.dumps(
            {
                "observed_at": (NOW - timedelta(hours=age)).isoformat(),
                "sources": sources,
                "images": ["ghcr.io/the-cloud-clockwork/example:dev-1234567"],
            }
        )
    )
    with pytest.raises(RuntimeError):
        cleanup.live_references(path, NOW)


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_live_inventory_preserves_full_image_references(tmp_path: Path) -> None:
    path = tmp_path / "references.json"
    refs = ["ghcr.io/the-cloud-clockwork/example:dev-1234567", f"ghcr.io/the-cloud-clockwork/example@{digest(1)}"]
    path.write_text(
        json.dumps(
            {
                "observed_at": NOW.isoformat(),
                "sources": ["pods", "workloads", "runner_sets"],
                "images": refs,
            }
        )
    )
    assert cleanup.live_references(path, NOW) == set(refs)


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_live_tag_keeps_its_parent_and_sibling_parts(github: GitHub) -> None:
    github.add(1, "dev-1234567", parts=(2, 3))
    github.add(2, "dev-7654321")
    github.add(3)
    report = cleanup.inspect(
        cleanup.Packages("reader", "writer"),
        APP,
        set(),
        NOW,
        include_build_tags=True,
        references={f"ghcr.io/the-cloud-clockwork/{APP}:dev-7654321"},
    )
    assert report.delete == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("unread", [None, ["external-chart"]])
def test_rendered_chart_coverage_is_required(unread: list[str] | None) -> None:
    record = running(999)
    record.update({"pods": [], "charts": ["example:dev-1234567"]})
    if unread is not None:
        record["unread_charts"] = unread
    with pytest.raises(RuntimeError, match="incomplete"):
        cleanup.chart_references([record], NOW)


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("families", [None, "example", [""], [7]])
def test_a_malformed_list_of_package_families_is_refused(families: object) -> None:
    record = running(999)
    record.update({"pods": [], "charts": ["example:dev-1234567"], "unread_charts": [], "families": families})
    with pytest.raises(RuntimeError, match="malformed"):
        cleanup.chart_references([record], NOW)


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_complete_listing_keeps_live_and_rendered_chart_tags(
    github: GitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github.add(1, "dev-1234567", parts=(2,))
    github.add(2)
    github.add(3, "dev-7654321")
    github.add(4, "sha-" + "a" * 40)
    github.lists[0][0].update(
        {
            "pods": [],
            "charts": [f"ghcr.io/the-cloud-clockwork/{APP}:dev-7654321"],
            "unread_charts": [],
        }
    )
    refs = tmp_path / "references.json"
    refs.write_text(
        json.dumps(
            {
                "observed_at": NOW.isoformat(),
                "sources": ["pods", "workloads", "runner_sets"],
                "images": [f"ghcr.io/the-cloud-clockwork/{APP}:dev-1234567"],
            }
        )
    )

    def pins() -> tuple[set[str], set[str], dict[str, str]]:
        return set(), set(), {"main": "main-head"}

    monkeypatch.setattr(cleanup, "repository_pins", pins)
    assert run(tmp_path, "--include-build-tags", "--image-references", str(refs), apply=False) == 0
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["protection"]["complete"] is True
    assert [row["digest"] for row in report["candidates"][APP]] == [digest(4)]
    assert report["candidate_count"] == 1
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
def test_protected_listing_stops_before_registry_when_charts_are_unread(
    github: GitHub,
    tmp_path: Path,
) -> None:
    refs = tmp_path / "references.json"
    refs.write_text(
        json.dumps(
            {
                "observed_at": NOW.isoformat(),
                "sources": ["pods", "workloads", "runner_sets"],
                "images": [f"ghcr.io/the-cloud-clockwork/{APP}:dev-1234567"],
            }
        )
    )
    assert run(tmp_path, "--include-build-tags", "--image-references", str(refs), apply=False) == 1
    assert github.tokens == []
    assert github.deleted == []


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("retagged", [False, True])
def test_build_cleanup_keeps_in_use_tags_and_release_retags(
    github: GitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    retagged: bool,
) -> None:
    github.add(1, "dev-1234567", parts=(2,))
    github.add(2)
    github.add(3, "dev-7654321", parts=(4,))
    github.add(4)
    github.add(5, "v1.2.3")
    if retagged:
        github.retagged.add(3)
    github.lists[0][0].update(
        {
            "pods": [],
            "charts": [f"ghcr.io/the-cloud-clockwork/{APP}:dev-1234567"],
            "unread_charts": [],
        }
    )
    refs = tmp_path / "references.json"
    refs.write_text(
        json.dumps(
            {
                "observed_at": NOW.isoformat(),
                "sources": ["pods", "workloads", "runner_sets"],
                "images": [f"ghcr.io/the-cloud-clockwork/{APP}:dev-1234567"],
            }
        )
    )

    def pins() -> tuple[set[str], set[str], dict[str, str]]:
        return set(), set(), {"main": "main-head"}

    monkeypatch.setattr(cleanup, "repository_pins", pins)

    def heads() -> dict[str, str]:
        return {"main": "main-head"}

    monkeypatch.setattr(cleanup, "repository_heads", heads)
    assert run(tmp_path, "--include-build-tags", "--image-references", str(refs), "--build-listing-reviewed") == 0
    assert github.deleted == ([] if retagged else [3, 4])


@pytest.mark.feature("agentihooks-image-cleanup-keeps-images-in-use")
@pytest.mark.parametrize("qualified,family", [(False, False), (True, False), (False, True)])
def test_repository_only_reference_retains_the_package(
    github: GitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    qualified: bool,
    family: bool,
) -> None:
    prefix = f"ghcr.io/the-cloud-clockwork/{APP}"
    reference = prefix + ":missing" if qualified else prefix
    github.add(1, "dev-1234567", parts=(2,))
    github.add(2)
    github.add(3, "sha-" + "a" * 40)
    github.lists[0][0].update({"pods": [], "charts": [reference], "unread_charts": []})
    if family:
        github.lists[0][0].update({"charts": [prefix + ":dev-1234567"], "families": [prefix]})
    refs = tmp_path / "references.json"
    refs.write_text(
        json.dumps(
            {
                "observed_at": NOW.isoformat(),
                "sources": ["pods", "workloads", "runner_sets"],
                "images": [prefix + ":dev-1234567"],
            }
        )
    )

    def pins() -> tuple[set[str], set[str], dict[str, str]]:
        return set(), set(), {"main": "main-head"}

    monkeypatch.setattr(cleanup, "repository_pins", pins)
    assert run(tmp_path, "--include-build-tags", "--image-references", str(refs), apply=False) == int(qualified)
    assert github.deleted == []
    report = json.loads((tmp_path / "report.json").read_text())
    if not qualified:
        assert report["protection"]["complete"] is True
        assert report["protection"]["retained_packages"] == {APP: [prefix]}
        assert report["candidates"][APP] == []
