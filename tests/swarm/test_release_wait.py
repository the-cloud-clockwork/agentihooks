import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import release_wait
from scripts.swarm.ledger_events import Mail
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick.adapters import github

ORIGIN = "github.com/owner/project"
ENDPOINT = ["api", "repos/owner/project/git/matching-refs/tags"]


def task(task_id, **fields):
    return {
        "id": task_id,
        "title": f"title {task_id}",
        "description": f"spec {task_id}",
        "state": "open",
        "claimed_by": "",
        "lane": "eng",
        "kind": "code",
        "territory": [f"area/{task_id}"],
        **fields,
    }


def config(repo: str = "/gone", origin: str = ORIGIN) -> SwarmConfig:
    return SwarmConfig("sw", repo, max_eng=1, max_ci=0, repo_origin=origin)


class Api:
    """Answer each audited GitHub read with the next tag list, or raise the next error; the last answer repeats."""

    def __init__(self, *answers: list[str] | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, list[str], float]] = []

    def __call__(
        self, caller: str, args: list[str], *, timeout: float, **options: object
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((caller, args, timeout))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        refs = [{"ref": f"refs/tags/{name}", "object": {"sha": f"sha {name}"}} for name in answer]
        return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(refs), "")


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Api]:
    def install(*answers: list[str] | Exception) -> Api:
        fake = Api(*answers)
        monkeypatch.setattr(github.github_reads, "rest", fake)
        return fake

    return install


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    saved = RedisStore(StoreDouble())
    saved.create(config())
    return saved


def test_the_lookup_reads_tags_from_the_github_api_with_git_absent(
    api: Callable[..., Api], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    fake = api(["v1.0.0", "v1.0.2", "v1.0.1"])
    assert release_wait.lookup(config()) == (["v1.0.0", "v1.0.2", "v1.0.1"], "")
    [(caller, args, timeout)] = fake.calls
    assert (caller, args) == (github.CALLER, ENDPOINT)
    assert 14 < timeout <= release_wait.SECONDS


def test_the_repository_falls_back_to_the_origin_in_the_checkout_git_config(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text('[remote "origin"]\n\turl = git@github.com:Owner/Project.git\n')
    assert release_wait.repository(config(str(tmp_path), "")) == "owner/project"
    assert release_wait.repository(config(str(tmp_path))) == "owner/project"
    assert release_wait.repository(config(str(tmp_path), "gitlab.com/owner/project")) == ""


@pytest.mark.feature("repository-name-one-place")
@pytest.mark.parametrize(
    "stored",
    [
        "github.com/owner/project",
        "ssh.github.com/owner/project",
        "ssh.github.com/443/owner/project",
    ],
)
def test_a_stored_github_origin_names_the_repository_with_no_checkout(stored: str) -> None:
    assert release_wait.named_repository(config("/gone", stored)) == "owner/project"


@pytest.mark.feature("repository-name-one-place")
@pytest.mark.parametrize("stored", ["", "gh/owner/project"])
@pytest.mark.parametrize("folder", ["", "docs"])
def test_git_names_the_repository_of_a_short_form_remote_or_a_subfolder(
    tmp_path: Path, stored: str, folder: str
) -> None:
    for command in (
        ["init", "-q"],
        ["remote", "add", "origin", "gh:Owner/Project.git"],
        ["config", "url.https://github.com/.insteadOf", "gh:"],
    ):
        subprocess.run(["git", "-C", str(tmp_path), *command], check=True, capture_output=True)
    (tmp_path / "docs").mkdir()
    assert release_wait.named_repository(config(str(tmp_path / folder), stored)) == "owner/project"


@pytest.mark.feature("repository-name-one-place")
@pytest.mark.parametrize("origin", ["", "gitlab.com/owner/project"])
def test_a_swarm_no_place_names_is_said_so_and_not_named_after_its_folder(tmp_path: Path, origin: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(str(tmp_path))} names no GitHub repository$"):
        release_wait.named_repository(config(str(tmp_path), origin))


def test_a_swarm_without_a_github_repository_fails_the_lookup_without_a_read(
    api: Callable[..., Api], tmp_path: Path
) -> None:
    fake = api([])
    assert release_wait.lookup(config(str(tmp_path), "")) == ([], f"{tmp_path} names no GitHub repository")
    assert fake.calls == []


def test_one_failed_lookup_is_retried_before_it_counts(api: Callable[..., Api]) -> None:
    fake = api(subprocess.CalledProcessError(1, ["gh"]), ["v1.0.1"])
    assert release_wait.lookup(config()) == (["v1.0.1"], "")
    assert len(fake.calls) == 2


def test_a_lookup_that_fails_twice_names_the_second_failure(api: Callable[..., Api]) -> None:
    fake = api(OSError("first"), OSError("second"))
    assert release_wait.lookup(config()) == ([], "second")
    assert len(fake.calls) == 2


def test_a_working_lookup_reads_once(api: Callable[..., Api]) -> None:
    fake = api([])
    assert release_wait.lookup(config()) == ([], "")
    assert len(fake.calls) == 1


def test_an_attempt_reads_the_named_repository_from_the_current_folder_on_dev(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[tuple[str, Path, str]] = []

    class Recorder:
        def __init__(self, repository: str, root: Path, base: str) -> None:
            built.append((repository, root, base))

        def tags(self, *, deadline: object) -> tuple[github.Tag, ...]:
            return (github.Tag("v1.0.0", "sha"),)

    monkeypatch.setattr(github, "GitHubSourceControl", Recorder)
    assert release_wait._attempt("owner/project") == (["v1.0.0"], "")
    assert built == [("owner/project", Path.cwd(), "dev")]


def test_the_retry_reads_the_same_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    names: list[str] = []

    def attempt(name: str) -> tuple[list[str], str]:
        names.append(name)
        return ([], "down") if len(names) == 1 else (["v1.0.0"], "")

    monkeypatch.setattr(release_wait, "_attempt", attempt)
    assert release_wait.lookup(config()) == (["v1.0.0"], "")
    assert names == ["owner/project", "owner/project"]


def test_each_attempt_gets_its_own_bounded_wait(api: Callable[..., Api]) -> None:
    fake = api(TimeoutError("tool deadline expired"))
    assert release_wait.lookup(config()) == ([], "tool deadline expired")
    assert [14 < timeout <= release_wait.SECONDS for _, _, timeout in fake.calls] == [True, True]


@pytest.mark.parametrize(
    ("error", "why"),
    [(OSError(), "OSError"), (OSError("no gh"), "no gh"), (ValueError("bad json"), "bad json")],
)
def test_lookup_names_why_it_failed(api: Callable[..., Api], error: Exception, why: str) -> None:
    api(error)
    assert release_wait.lookup(config()) == ([], why)


def test_version_parses_three_numbers():
    assert release_wait.version("v10.2.33") == (10, 2, 33)
    assert release_wait.version("v1.2") is None
    assert release_wait.version("v1.2.3\n") is None


RUN_URL = "https://github.com/owner/project/actions/runs/901"


def released_item(tag: str, run_id: int) -> str:
    return (
        f"Release {tag} is out from dev gate run {run_id} of Tests: {RUN_URL}. "
        f"Check that the hub, controller and hive images rolled out to {tag}."
    )


def master_items(store: RedisStore) -> list[str]:
    inbox = InboxStore(store.redis)
    return [item.text for item in inbox.inbox(Mail(inbox, store, "sw").master)]


@pytest.mark.feature("master-release-item")
def test_a_published_release_tells_the_master_once_to_check_its_rollout(
    store: RedisStore, api: Callable[..., Api]
) -> None:
    api(["v1.2.3", "v1.2.10", "v1.3.0-rc1", "nightly"])
    mail = Mail(InboxStore(store.redis), store, "sw")
    assert release_wait.announce(mail, config(), 901, RUN_URL) == ["told the master to check the rollout of v1.2.10"]
    assert release_wait.announce(mail, config(), 902, RUN_URL) == []
    api(["v1.2.10", "v1.2.11"])
    assert release_wait.announce(mail, config(), 903, RUN_URL) == ["told the master to check the rollout of v1.2.11"]
    assert master_items(store) == [released_item("v1.2.10", 901), released_item("v1.2.11", 903)]


@pytest.mark.feature("master-release-item")
def test_a_failed_tag_lookup_tells_the_master_once_per_promotion_run(
    store: RedisStore, api: Callable[..., Api]
) -> None:
    api(OSError("down"))
    mail = Mail(InboxStore(store.redis), store, "sw")
    told = ["told the master to check the rollout of dev gate run 901"]
    assert release_wait.announce(mail, config(), 901, RUN_URL) == told
    assert release_wait.announce(mail, config(), 901, RUN_URL) == []
    assert master_items(store) == [
        f"Dev gate run 901 of Tests promoted dev, but the release tag lookup failed: {RUN_URL}. "
        "Check the newest release and that the hub, controller and hive images rolled out to it."
    ]


@pytest.mark.feature("master-release-item")
def test_a_repository_not_on_github_has_no_release_to_announce(
    store: RedisStore, api: Callable[..., Api], tmp_path: Path
) -> None:
    fake = api(["v1.0.0"])
    mail = Mail(InboxStore(store.redis), store, "sw")
    assert release_wait.announce(mail, config(str(tmp_path), ""), 901, RUN_URL) == []
    assert fake.calls == [] and master_items(store) == []


@pytest.mark.feature("master-release-item")
def test_a_repository_with_no_stable_tag_tells_the_master_nothing(store: RedisStore, api: Callable[..., Api]) -> None:
    api(["nightly", "v2.0.0-rc1"])
    mail = Mail(InboxStore(store.redis), store, "sw")
    assert release_wait.announce(mail, config(), 901, RUN_URL) == []
    assert master_items(store) == []
