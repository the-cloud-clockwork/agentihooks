from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import done_gate, fresh_proof, naming, publish, stack
from scripts.swarm.store import AgentRecord, SwarmError
from scripts.swarm_ledger import ledger_tasks
from tests.swarm.test_park_landed import git
from tests.swarm_ledger.test_task_add_regression import added, gate

_fixture = gate

AGENT = AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", "t-own")
SWARM, BUNDLE = "agentihooks", "agentihooks-bundle"
SITE = "https://github.com/o"
ADDED_MS = 1_798_000_000_000
BEFORE, AFTER = ADDED_MS // 1000 - 60, ADDED_MS // 1000 + 60


@pytest.fixture
def checkouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """The swarm repository and the bundle beside it, each with its own origin."""
    found: dict[str, Path] = {}
    for name in (SWARM, BUNDLE):
        origin, root = tmp_path / "origins" / f"{name}.git", tmp_path / name
        git(tmp_path, "init", "-q", "--bare", str(origin))
        git(tmp_path, "init", "-q", "-b", "dev", str(root))
        for key, value in (
            ("user.name", "Test"),
            ("user.email", "test@example.invalid"),
            ("core.hooksPath", "/dev/null"),
        ):
            git(root, "config", key, value)
        git(root, "remote", "add", "origin", str(origin))
        found[name] = root

    def origin_key(root: str) -> str:
        return f"github.com/o/{Path(root).name}"

    def worktrees(*_: Any) -> list[Any]:
        return []

    monkeypatch.setattr(stack, "origin_key", origin_key)
    monkeypatch.setattr(publish, "task_worktrees", worktrees)
    return found


def land(root: Path, message: str, monkeypatch: pytest.MonkeyPatch, at: int = AFTER) -> str:
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{at} +0000")
    git(root, "commit", "-q", "--allow-empty", "-m", message)
    git(root, "push", "-q", "origin", "dev")
    return git(root, "rev-parse", "HEAD")


def task(**fields: Any) -> dict[str, Any]:
    return {
        "id": "t-own",
        "territory": [BUNDLE],
        "issue_url": f"{SITE}/{BUNDLE}/issues/834",
        "added_at": ADDED_MS,
        **fields,
    }


def found(row: dict[str, Any], checkouts: dict[str, Path]) -> str:
    return stack.landing_link(row, AGENT, str(checkouts[SWARM]))


@pytest.mark.feature("landing-of-own-repository")
def test_a_number_two_repositories_share_finds_only_the_landing_of_the_own_one(
    checkouts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    land(checkouts[SWARM], "Proof budget: claim cap (#834)", monkeypatch)
    land(checkouts[BUNDLE], "Other work", monkeypatch)
    assert found(task(), checkouts) == ""
    own = land(checkouts[BUNDLE], "The entries, closes #834", monkeypatch)
    assert found(task(), checkouts) == f"{SITE}/{BUNDLE}/commit/{own}"


@pytest.mark.parametrize("message", ["A reused issue, refs #834", "An earlier task t-own"])
@pytest.mark.feature("landing-of-own-repository")
def test_a_commit_older_than_the_task_is_no_landing_of_it(
    checkouts: dict[str, Path], monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    land(checkouts[SWARM], "Other work", monkeypatch)
    old = land(checkouts[BUNDLE], message, monkeypatch, at=BEFORE)
    assert found(task(), checkouts) == ""
    assert found(task(added_at=(BEFORE - 1) * 1000), checkouts) == f"{SITE}/{BUNDLE}/commit/{old}"


@pytest.mark.feature("landing-of-own-repository")
def test_a_row_without_a_time_takes_the_landing_of_its_repository(
    checkouts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    land(checkouts[SWARM], "Other work", monkeypatch)
    own = land(checkouts[BUNDLE], "The entries, closes #834", monkeypatch, at=BEFORE)
    row = task()
    del row["added_at"]
    assert found(row, checkouts) == f"{SITE}/{BUNDLE}/commit/{own}"


@pytest.mark.feature("landing-of-own-repository")
def test_a_commit_that_names_the_task_counts_in_every_repository(
    checkouts: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    land(checkouts[BUNDLE], "Other work", monkeypatch)
    own = land(checkouts[SWARM], "The render part; task t-own", monkeypatch)
    assert found(task(), checkouts) == f"{SITE}/{SWARM}/commit/{own}"


@pytest.mark.parametrize(
    "fields",
    [
        {"repository_branches": {"/elsewhere/agentihooks-bundle": "b", "/elsewhere/agentihooks": "b"}},
        {"branch_repo": f"{SITE}/{SWARM}.git"},
        {"branch_repo": "git@github.com:o/agentihooks.git"},
    ],
    ids=["several-repositories", "branch", "branch-over-ssh"],
)
@pytest.mark.feature("landing-of-own-repository")
def test_a_number_counts_in_every_repository_of_the_branches(
    checkouts: dict[str, Path], monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any]
) -> None:
    land(checkouts[BUNDLE], "Other work", monkeypatch)
    own = land(checkouts[SWARM], "The other half, refs #834", monkeypatch)
    assert found(task(**fields), checkouts) == f"{SITE}/{SWARM}/commit/{own}"


@pytest.mark.parametrize(
    ("repository", "message", "proves"),
    [
        (SWARM, "Proof budget (#834)", False),
        (BUNDLE, "The entries, closes #834", True),
        (SWARM, "The render part; task t-own", True),
        ("bundle", "Proof budget (#834)", False),
    ],
)
@pytest.mark.feature("landing-of-own-repository")
def test_a_close_takes_a_number_only_from_a_commit_of_the_own_repository(
    repository: str, message: str, proves: bool
) -> None:
    def landed(url: str) -> str:
        return message

    link = f"{SITE}/{repository}/commit/{'a' * 40}"
    assert (done_gate.off_dev(task(), link, landed) == "") is proves


@pytest.mark.feature("landing-of-own-repository")
def test_a_recorded_checkout_counts_only_under_the_owner_of_the_task() -> None:
    row = task(repository_branches={f"/elsewhere/{SWARM}": "b"})
    assert done_gate.numbered_in(row, f"{SITE}/{SWARM}")
    assert not done_gate.numbered_in(row, f"https://github.com/stranger/{SWARM}")


@pytest.mark.feature("landing-of-own-repository")
def test_a_new_task_keeps_the_time_it_was_added() -> None:
    row = added("p2")
    assert type(row["added_at"]) is int and row["added_at"] > ADDED_MS
    assert "added_at" not in ledger_tasks.UPDATABLE


@pytest.mark.feature("landing-of-own-repository")
def test_the_registered_check_fails_once_a_number_alone_or_an_old_commit_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def every(*_: Any) -> bool:
        return True

    check = fresh_proof.CHECKS["landing-keeps-repository"]
    assert check()
    with monkeypatch.context() as patched:
        patched.setattr(done_gate, "numbered_in", every)
        assert not check()

    def refuse(*_: Any) -> str:
        raise SwarmError("no answer")

    monkeypatch.setattr(stack, "_landing", refuse)
    assert not check()
