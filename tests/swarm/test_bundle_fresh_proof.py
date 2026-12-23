import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.feature("swarm-fix-fresh-session-proof")


def git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), *args],
        env={**os.environ, "GIT_COMMITTER_DATE": "1700000000 +0000", "GIT_AUTHOR_DATE": "1700000000 +0000"},
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


@pytest.fixture
def checkouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Any]:
    import fakeredis

    source, bundle = tmp_path / "source", tmp_path / "bundle"
    for root in (source, bundle):
        root.mkdir()
        git(root, "init", "-q", "-b", "dev")
        git(root, "config", "user.name", "receipt")
        git(root, "config", "user.email", "receipt@example.com")
        git(root, "remote", "add", "origin", f"https://github.com/o/{root.name}.git")
        git(root, "commit", "-q", "--allow-empty", "-m", "Repair the rule")
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(bundle)}})
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: True)
    return source, bundle, fakeredis.FakeRedis(decode_responses=True)


def pending(store: Any, root: Path) -> dict[str, Any]:
    task = {
        "id": "bundle-fix",
        "change": "fix",
        "repairs": "the rule",
        "fresh_check": "fresh-receipt-rule",
        "pr_url": f"https://github.com/o/{root.name}/commit/{git(root, 'rev-parse', 'HEAD')}",
    }
    assert fresh_proof.require(store, "s", task)
    return task


@pytest.mark.parametrize("slot", ["bundle", "shared_bundle", "user_bundle"])
@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_fresh_session_proves_a_commit_in_the_bundle_it_loads(
    checkouts: tuple[Path, Path, Any], monkeypatch: pytest.MonkeyPatch, slot: str
) -> None:
    source, bundle, store = checkouts
    monkeypatch.setattr(profile_chain, "read_state", lambda: {slot: {"path": str(bundle)}})
    task = pending(store, bundle)
    [receipt] = fresh_proof.record(store, "new-session", "startup", 1_700_000_001_000, source)
    assert receipt["revision"] == git(bundle, "rev-parse", "HEAD")
    assert receipt["published_ms"] == 1_700_000_000_000
    assert receipt["repo"] == "o/bundle"
    assert fresh_proof.passed(store, "s", task)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_reverted_bundle_fix_stays_pending(checkouts: tuple[Path, Path, Any]) -> None:
    source, bundle, store = checkouts
    task = pending(store, bundle)
    sha = git(bundle, "rev-parse", "HEAD")
    git(bundle, "commit", "-q", "--allow-empty", "-m", f"Revert the rule\n\nThis reverts commit {sha}.")
    assert fresh_proof.record(store, "new-session", "startup", 1_700_000_001_000, source) == []
    assert not fresh_proof.passed(store, "s", task)
    assert store.hlen(fresh_proof.PENDING) == 1


@pytest.mark.parametrize("offset", [-1, 0])
@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_session_before_the_bundle_went_live_proves_nothing(
    checkouts: tuple[Path, Path, Any], monkeypatch: pytest.MonkeyPatch, offset: int
) -> None:
    source, bundle, store = checkouts
    task = pending(store, bundle)
    original = fresh_proof.runtime

    def runtime(root: Path, run: fresh_proof.Runner = subprocess.run) -> fresh_proof.Runtime | None:
        found = original(root, run)
        if root == bundle and found is not None:
            return fresh_proof.Runtime(found.repo, found.revision, 1_700_000_060_000)
        return found

    monkeypatch.setattr(fresh_proof, "runtime", runtime)
    assert fresh_proof.record(store, "early-session", "startup", 1_700_000_060_000 + offset, source) == []
    assert not fresh_proof.passed(store, "s", task)


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_a_source_fix_still_passes_without_a_bundle(
    checkouts: tuple[Path, Path, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _, store = checkouts
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    task = pending(store, source)
    [receipt] = fresh_proof.record(store, "new-session", "startup", 1_700_000_001_000, source)
    assert receipt["passed"] is True
    assert json.loads(store.hget(fresh_proof.RECEIPTS, "s/bundle-fix"))["pr_url"] == task["pr_url"]
    assert fresh_proof.passed(store, "s", task)
