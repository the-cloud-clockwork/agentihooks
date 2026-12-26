import json
import subprocess
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.hive import daemon, repositories
from scripts.instruction_register import operator_rules

HOST = "https://example.invalid/owner/"


@pytest.fixture(autouse=True)
def no_clone_thread() -> None:
    """These tests run the real background clone, which every other test of a hive leaves out."""


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], check=True, capture_output=True, text=True, timeout=30)
    return done.stdout.strip()


def _entry(name: str, **changes: str) -> dict[str, str]:
    return {"name": name, "url": f"{HOST}{name}.git", "branch": "dev", **changes}


def _list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir(exist_ok=True)
    (bundle / "repositories.json").write_text(content)
    monkeypatch.setattr(operator_rules, "linked_bundle", lambda: bundle)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty checkout folder, with one and two served under HOST from local folders."""
    for name in ("one", "two"):
        source = tmp_path / "served" / f"{name}.git"
        _git("init", "--quiet", "--initial-branch=dev", str(source))
        (source / "file").write_text(name)
        _git("-C", str(source), "add", "file")
        _git("-C", str(source), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", name)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.file://{tmp_path}/served/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", HOST)
    root = tmp_path / "dev"
    root.mkdir()
    monkeypatch.setenv("HIVE_REPO_ROOT", str(root))
    return root


@pytest.mark.feature("hive-holds-listed-repositories")
def test_every_listed_repository_is_cloned_at_its_branch(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _list(tmp_path, monkeypatch, json.dumps([_entry("one"), _entry(".two", url=f"{HOST}two.git")]))
    repositories.hold()
    assert (root / "one" / "file").read_text() == "one"
    assert (root / ".two" / "file").read_text() == "two"
    assert _git("-C", str(root / "one"), "branch", "--show-current") == "dev"
    assert daemon.repositories() == [
        str(root / ".two"),
        str(root / "one"),
        "example.invalid/owner/one",
        "example.invalid/owner/two",
    ]
    assert not (root / repositories.STAGING).exists()


@pytest.mark.feature("hive-holds-listed-repositories")
def test_a_failed_clone_is_named_and_the_others_land(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _list(tmp_path, monkeypatch, json.dumps([_entry("gone"), _entry("two", branch="absent"), _entry("one")]))
    repositories.hold()
    said = capsys.readouterr().err
    assert "hive: repository gone is not held: " in said
    assert "hive: repository two is not held: " in said
    assert "repository one" not in said
    assert sorted(path.name for path in root.iterdir()) == ["one"]


@pytest.mark.feature("hive-holds-listed-repositories")
def test_a_repository_the_list_says_is_gone_is_never_cloned(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _list(tmp_path, monkeypatch, json.dumps([{**_entry("two"), "gone": True}, _entry("one")]))
    repositories.hold()
    assert [path.name for path in root.iterdir()] == ["one"]
    assert capsys.readouterr().err == ""


@pytest.mark.feature("hive-holds-listed-repositories")
def test_a_held_checkout_is_recovered_under_any_folder_name_and_never_cloned_over(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = root / "folder" / "other-name"
    _git("clone", "--quiet", f"{HOST}one.git", str(held))
    (held / "file").write_text("unsaved work")
    _list(tmp_path, monkeypatch, json.dumps([_entry("one")]))
    recovered: list[Path] = []
    monkeypatch.setattr(repositories, "recover", recovered.append)
    repositories.hold()
    assert recovered == [held]
    assert (held / "file").read_text() == "unsaved work"
    assert not (root / "one").exists()


@pytest.mark.feature("hive-holds-listed-repositories")
def test_a_folder_that_holds_something_else_is_named_and_kept(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (root / "one").mkdir()
    (root / "one" / "notes").write_text("mine")
    _list(tmp_path, monkeypatch, json.dumps([_entry("one")]))
    repositories.hold()
    assert "hive: repository one is not held: " in capsys.readouterr().err
    assert [path.name for path in (root / "one").iterdir()] == ["notes"]


@pytest.mark.feature("hive-holds-listed-repositories")
def test_a_clone_under_way_is_no_checkout_of_the_hive(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _list(tmp_path, monkeypatch, json.dumps([_entry("one")]))
    seen: list[list[str]] = []
    rename = Path.rename

    def watched(path: Path, target: Path) -> Path:
        assert (path / ".git").is_dir()
        seen.append(daemon.repositories())
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", watched)
    repositories.hold()
    assert seen == [[]]
    assert (root / "one" / ".git").is_dir()


@pytest.mark.feature("hive-holds-listed-repositories")
@pytest.mark.parametrize(
    "bad",
    [
        _entry("one", url="https://user:word@example.invalid/owner/one.git"),
        _entry("one", url="git@example.invalid:owner/one.git"),
        _entry("../one"),
        _entry(".."),
        _entry("one", branch="--upload-pack=x"),
        {"name": "one"},
        "one",
    ],
)
def test_a_line_that_cannot_be_used_is_said_without_its_address_and_the_rest_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bad: object
) -> None:
    _list(tmp_path, monkeypatch, json.dumps([bad, _entry("two")]))
    assert [repository.name for repository in repositories.listed()] == ["two"]
    said = capsys.readouterr().err
    assert "hive: line 1 of repositories.json is left out" in said
    assert "word" not in said


@pytest.mark.feature("hive-holds-listed-repositories")
@pytest.mark.parametrize("again", [_entry("other", url=f"{HOST}one"), _entry("one", url=f"{HOST}other.git")])
def test_a_line_that_repeats_a_name_or_an_address_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], again: dict[str, str]
) -> None:
    _list(tmp_path, monkeypatch, json.dumps([_entry("one"), again, _entry("two")]))
    assert [repository.name for repository in repositories.listed()] == ["one", "two"]
    assert "hive: line 2 of repositories.json is left out" in capsys.readouterr().err


@pytest.mark.feature("hive-holds-listed-repositories")
@pytest.mark.parametrize("content", ["{", "{}", "null"])
def test_an_unreadable_list_is_said_and_reads_as_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    _list(tmp_path, monkeypatch, content)
    assert repositories.listed() == []
    assert "hive: repositories.json cannot be read" in capsys.readouterr().err


@pytest.mark.feature("hive-holds-listed-repositories")
def test_no_bundle_and_no_list_clone_nothing(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(operator_rules, "linked_bundle", lambda: None)
    repositories.hold()
    monkeypatch.setattr(operator_rules, "linked_bundle", lambda: tmp_path)
    repositories.hold()
    assert list(root.iterdir()) == []
    assert capsys.readouterr().err == ""


@pytest.mark.feature("hive-holds-listed-repositories")
@pytest.mark.parametrize(("hive", "expected"), [("root", []), ("member", ["hold", "lab"])])
def test_the_workstation_never_clones_and_every_other_hive_does(
    monkeypatch: pytest.MonkeyPatch, hive: str, expected: list[str]
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(daemon, "hive_id", lambda: hive)
    monkeypatch.setattr(repositories, "hold", lambda: calls.append("hold"))
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: calls.append("lab"))
    daemon.hold_repositories()
    assert calls == expected


@pytest.mark.feature("hive-holds-listed-repositories")
def test_the_hive_beats_while_a_clone_still_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    release, begun = threading.Event(), threading.Event()
    beats: list[str] = []

    def hold() -> None:
        begun.set()
        release.wait(30)

    revisions = iter(["loaded", "moved"])
    monkeypatch.delenv("HIVE_READY_FILE", raising=False)
    monkeypatch.setattr(daemon, "revision", lambda root: next(revisions))
    monkeypatch.setattr(daemon, "hive_id", lambda: "member")
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon, "_persist_deployment", lambda: None)
    monkeypatch.setattr(daemon, "beat", lambda redis, hive: beats.append(hive))
    monkeypatch.setattr(daemon.dispatch, "busy", lambda: False)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted_at: (None, attempted_at))
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", lambda last, now, environ: last)
    monkeypatch.setattr(repositories, "hold", hold)
    connection = object()
    try:
        daemon.run(Mock(return_value=(connection, connection)))
        assert begun.wait(30)
        assert beats == ["member"]
    finally:
        release.set()
