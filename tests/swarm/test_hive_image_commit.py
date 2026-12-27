"""A hive runs agentihooks from the installed package of its image, with no checkout beside it: the commit the image
was built from, read with the history of the hive's own clone, lets its fresh sessions prove a landed fix."""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import hive_image_claude
from scripts.swarm import fresh_proof, lab_start_check
from scripts.swarm_v2.runtime import process

ROOT = Path(__file__).resolve().parents[2]
POD_MS = 1_700_000_000_000
PACKAGES = "lib/python3.12/site-packages"
RECORD = "agentihooks-2.1.7.dist-info"


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def commit(root: Path, message: str) -> str:
    git(root, "commit", "-q", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "dev" / "agentihooks"
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "dev")
    git(root, "config", "user.name", "hive")
    git(root, "config", "user.email", "hive@example.com")
    git(root, "remote", "add", "origin", f"https://github.com/{fresh_proof.PACKAGE}.git")
    commit(root, "Earlier work")
    monkeypatch.setenv("HIVE_REPO_ROOT", str(root.parent))
    monkeypatch.setattr(process, "started_ms", lambda: POD_MS)
    monkeypatch.setattr(profile_chain, "read_state", dict)
    monkeypatch.setitem(fresh_proof.CHECKS, "fresh-receipt-rule", lambda: True)
    return root


@pytest.fixture
def package(tmp_path: Path) -> Path:
    source = tmp_path / "venv" / PACKAGES
    (source / RECORD).mkdir(parents=True)
    return source


def waiting(sha: str) -> tuple[Any, dict[str, Any]]:
    from tests.store_double import StoreDouble

    store: Any = StoreDouble()
    link = f"https://github.com/{fresh_proof.PACKAGE}/commit/{sha}"
    task = {"id": "t1", "change": "fix", "repairs": "x", "fresh_check": "fresh-receipt-rule", "pr_url": link}
    assert fresh_proof.require(store, "s", task)
    return store, task


@pytest.mark.feature("hive-image-names-commit")
def test_a_fresh_session_on_a_hive_proves_a_fix_its_image_was_built_with(clone: Path, package: Path) -> None:
    store, task = waiting(commit(clone, "Repair the rule"))
    built = commit(clone, "Later work")
    commit(clone, "Work the image does not hold")
    (package / RECORD / "commit").write_text(f"{built}\n")
    [receipt] = fresh_proof.record(store, "sess", "startup", POD_MS + 1, package)
    assert (receipt["repo"], receipt["revision"]) == (fresh_proof.PACKAGE, built)
    assert (receipt["passed"], receipt["published_ms"]) == (True, POD_MS)
    assert fresh_proof.passed(store, "s", task)
    assert fresh_proof.require(store, "s", task) == ""


@pytest.mark.feature("hive-image-names-commit")
@pytest.mark.parametrize(
    "fault",
    ["no commit", "a branch", "a short commit", "two records", "not in the clone", "no clone", "older", "reverted"],
)
def test_an_image_whose_commit_does_not_show_the_landing_records_nothing(
    clone: Path, package: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    before = git(clone, "rev-parse", "HEAD")
    landed = commit(clone, "Repair the rule")
    store, task = waiting(landed)
    named = {"a branch": "dev", "a short commit": landed[:12], "not in the clone": "0" * 40, "older": before}
    if fault == "reverted":
        named[fault] = commit(clone, f"Revert the repair\n\nThis reverts commit {landed}.")
    if fault != "no commit":
        (package / RECORD / "commit").write_text(named.get(fault, landed))
    if fault == "two records":
        (package / "agentihooks-0.0.0.dist-info").mkdir()
        (package / "agentihooks-0.0.0.dist-info" / "commit").write_text(landed)
    if fault == "no clone":
        monkeypatch.setenv("HIVE_REPO_ROOT", str(package))
    assert fresh_proof.record(store, "sess", "startup", POD_MS + 1, package) == []
    assert store.hlen(fresh_proof.PENDING) == 1
    assert not fresh_proof.passed(store, "s", task)


@pytest.mark.feature("hive-image-names-commit")
@pytest.mark.parametrize(("pod_ms", "started_ms"), [(POD_MS, POD_MS - 1), (POD_MS, POD_MS), (0, POD_MS)])
def test_a_session_older_than_the_pod_or_a_pod_with_no_readable_start_records_nothing(
    clone: Path, package: Path, monkeypatch: pytest.MonkeyPatch, pod_ms: int, started_ms: int
) -> None:
    landed = commit(clone, "Repair the rule")
    store, _ = waiting(landed)
    (package / RECORD / "commit").write_text(landed)
    monkeypatch.setattr(process, "started_ms", lambda: pod_ms)
    assert fresh_proof.record(store, "sess", "startup", started_ms, package) == []


@pytest.mark.feature("hive-image-names-commit")
def test_a_checkout_answers_from_git_whatever_an_installed_package_beside_it_names(clone: Path) -> None:
    (clone / RECORD).mkdir()
    (clone / RECORD / "commit").write_text("0" * 40)
    found = fresh_proof.runtime(clone)
    assert found is not None
    assert found.revision == git(clone, "rev-parse", "HEAD")
    assert found.published_ms != POD_MS


@pytest.mark.feature("hive-image-names-commit")
def test_the_image_build_writes_its_commit_where_the_session_start_reads_it(clone: Path, package: Path) -> None:
    dockerfile = (ROOT / "deploy/worker/Dockerfile").read_text()
    overlay = dockerfile.split(" AS overlay\n")[1].split("\nFROM ")[0]
    assert "\nARG AGENTIHOOKS_REF=" in overlay
    [step] = re.findall(r"^RUN (.*AGENTIHOOKS_REF.*)$", overlay, re.M)
    built = git(clone, "rev-parse", "HEAD")
    venv = package.parents[2]
    subprocess.run(["sh", "-c", step], cwd=venv, env={**os.environ, "AGENTIHOOKS_REF": built}, check=True)
    found = fresh_proof.runtime(package)
    assert found is not None and found.revision == built


@pytest.mark.feature("hive-image-names-commit")
def test_the_live_check_passes_only_on_a_hive_whose_image_names_a_commit_of_its_clone(
    clone: Path, package: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    check = fresh_proof.CHECKS["hive-image-names-commit"]
    monkeypatch.setattr(fresh_proof, "SOURCE", package)
    monkeypatch.setattr(hive_image_claude, "LOCK", tmp_path / "versions.lock")
    with pytest.raises(lab_start_check.CannotTell, match="does not run the worker image"):
        check()
    (tmp_path / "versions.lock").write_text("{}")
    assert check() is False
    (package / RECORD / "commit").write_text("0" * 40)
    assert check() is False
    (package / RECORD / "commit").write_text(git(clone, "rev-parse", "HEAD"))
    assert check() is True
