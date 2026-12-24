import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts import gate_protected

WORKFLOW = ".github/workflows/gate-protected.yml"
CONTENT = "name: Reviewed café\r\non: push\r\n".encode()
REGISTERED = b"ACCEPTED = 1\n"
REFUSED = [
    (".github/workflows/unknown.yml", False),
    ("scripts/unregistered.py", False),
    ("../escape", True),
    ("{outside}", True),
    ("scripts/link", True),
    ("scripts/inside", True),
    (".", True),
]


def git(root, *args, data=None):
    return subprocess.run(["git", "-C", str(root), *args], input=data, check=True, capture_output=True).stdout.strip()


def commit(root):
    git(root, "add", ".")
    git(root, "-c", "user.name=reader", "-c", "user.email=reader@example.org", "commit", "-qm", "record")
    return git(root, "rev-parse", "HEAD").decode()


def frozen_repo(tmp_path):
    root = tmp_path / "predecessor"
    root.mkdir()
    git(root, "init", "-q", "--initial-branch=dev")
    workflow = root / WORKFLOW
    workflow.parent.mkdir(parents=True)
    workflow.write_bytes(b"name: Old\n")
    registry = root / gate_protected.FROZEN
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({WORKFLOW: [git(root, "hash-object", WORKFLOW).decode()]}))
    commit(root)
    return root


def accept(root: Path, path: str, blobs: list[str]) -> None:
    registry = root / gate_protected.FROZEN
    accepted = json.loads(registry.read_bytes())
    accepted[path] = blobs
    registry.write_text(json.dumps(accepted))


def register(root: Path, path: str) -> str:
    frozen = root / path
    frozen.parent.mkdir(parents=True, exist_ok=True)
    frozen.write_bytes(REGISTERED)
    blob = git(root, "hash-object", path).decode()
    accept(root, path, [blob])
    commit(root)
    return blob


def refused_key(root: Path, path: str, registered: bool, blobs: list[str]) -> str:
    scripts = root / "scripts"
    scripts.mkdir(exist_ok=True)
    (scripts / "link").symlink_to(root.parent / "escape")
    (scripts / "inside").symlink_to("unregistered.py")
    key = path.format(outside=root.parent / "escape")
    if registered:
        accept(root, key, blobs)
    return key


def test_successor_lands_stored_candidate_without_another_announcement(tmp_path):
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    candidate = tmp_path / "reviewed.yml"
    candidate.write_bytes(CONTENT)
    blob = ci_frozen.announce(root, WORKFLOW, candidate)
    assert (root / WORKFLOW).read_bytes() == b"name: Old\n"
    announcement = commit(root)
    assert gate_protected._frozen_problems(root, f"{announcement}^", f"{announcement}^", announcement) == []
    candidate.unlink()
    successor = tmp_path / "successor"
    git(tmp_path, "clone", "-q", "--no-local", str(root), str(successor))
    registry = (successor / gate_protected.FROZEN).read_bytes()

    ci_frozen.land(successor, WORKFLOW, blob, "origin/dev")

    assert (successor / WORKFLOW).read_bytes() == CONTENT
    assert (successor / gate_protected.FROZEN).read_bytes() == registry
    assert git(successor, "diff", "--name-only").decode() == WORKFLOW
    assert git(successor, "ls-files", "--others", "--exclude-standard") == b""
    landing = commit(successor)
    assert gate_protected._frozen_problems(successor, announcement, announcement, landing) == []


@pytest.mark.parametrize("fault", ["uncommitted", "unaccepted", "missing", "corrupted"])
def test_landing_refuses_invalid_stored_candidates(tmp_path: Path, fault: str) -> None:
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    candidate = tmp_path / "reviewed.yml"
    candidate.write_bytes(CONTENT)
    blob = ci_frozen.announce(root, WORKFLOW, candidate)
    stored = root / ci_frozen.CANDIDATES / blob
    if fault == "missing":
        stored.unlink()
    elif fault == "corrupted":
        stored.write_bytes(b"name: Unreviewed\n")
    if fault != "uncommitted":
        commit(root)
    if fault == "unaccepted":
        blob = git(root, "hash-object", "--stdin", data=b"unannounced").decode()
    before = (root / WORKFLOW).read_bytes()
    with pytest.raises((ValueError, subprocess.CalledProcessError)) as exc:
        ci_frozen.land(root, WORKFLOW, blob, "dev")
    if fault == "unaccepted":
        assert str(exc.value) == f"Candidate not announced for {WORKFLOW}: {blob}"
    if fault == "corrupted":
        assert str(exc.value) == f"Stored candidate does not match announced blob: {blob}"
    assert (root / WORKFLOW).read_bytes() == before


@pytest.mark.feature("frozen-candidate-command-registered-files")
@pytest.mark.parametrize(("path", "registered"), REFUSED)
def test_announcement_refuses_paths_outside_the_registry_or_the_repository(
    tmp_path: Path, path: str, registered: bool
) -> None:
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    key = refused_key(root, path, registered, [])
    registry = root / gate_protected.FROZEN
    before = registry.read_bytes()
    candidate = tmp_path / "reviewed.yml"
    candidate.write_bytes(CONTENT)
    with pytest.raises(ValueError, match=rf"^Not a frozen gate file: {re.escape(key)}$"):
        ci_frozen.announce(root, key, candidate)
    assert registry.read_bytes() == before
    assert not (root / ci_frozen.CANDIDATES).exists()


@pytest.mark.feature("frozen-candidate-command-registered-files")
@pytest.mark.parametrize(("path", "registered"), REFUSED)
def test_landing_refuses_paths_outside_the_registry_or_the_repository(
    tmp_path: Path, path: str, registered: bool
) -> None:
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    candidate = tmp_path / "reviewed.yml"
    candidate.write_bytes(CONTENT)
    blob = ci_frozen.announce(root, WORKFLOW, candidate)
    key = refused_key(root, path, registered, [blob])
    commit(root)
    assert (key in json.loads(git(root, "show", f"dev:{gate_protected.FROZEN}"))) == registered
    with pytest.raises(ValueError, match=rf"^Not a frozen gate file: {re.escape(key)}$"):
        ci_frozen.land(root, key, blob, "dev")
    assert git(root, "status", "--porcelain") == b""
    assert not (tmp_path / "escape").exists()


@pytest.mark.feature("frozen-candidate-command-registered-files")
@pytest.mark.parametrize(
    "path", ["scripts/gate_protected.py", "scripts/ci_reuse.py", ".github/rulesets/dev-history.json"]
)
def test_registered_gate_files_are_announced_and_landed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], path: str
) -> None:
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    accepted = register(root, path)
    candidate = tmp_path / "reviewed"
    candidate.write_bytes(CONTENT)
    monkeypatch.chdir(root)
    assert ci_frozen.main(["announce", path, str(candidate)]) == 0
    blob = capsys.readouterr().out.strip()
    assert blob == git(root, "hash-object", "--stdin", data=CONTENT).decode()
    assert (root / ci_frozen.CANDIDATES / blob).read_bytes() == CONTENT
    assert json.loads((root / gate_protected.FROZEN).read_bytes())[path] == [accepted, blob]
    assert (root / path).read_bytes() == REGISTERED
    announcement = commit(root)
    assert gate_protected._frozen_problems(root, f"{announcement}^", f"{announcement}^", announcement) == []
    assert ci_frozen.main(["land", path, blob, "--base", "dev"]) == 0
    assert (root / path).read_bytes() == CONTENT
    assert git(root, "diff", "--name-only").decode() == path
    landing = commit(root)
    assert gate_protected._frozen_problems(root, announcement, announcement, landing) == []


def test_cli_reuses_an_announcement_and_lands_from_committed_bytes(tmp_path, monkeypatch, capsys):
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    candidate = tmp_path / "reviewed.yml"
    candidate.write_bytes(CONTENT)
    monkeypatch.chdir(root)
    assert ci_frozen.main(["announce", WORKFLOW, str(candidate)]) == 0
    blob = capsys.readouterr().out.strip()
    assert blob == git(root, "hash-object", "--stdin", data=CONTENT).decode()
    assert ci_frozen.main(["announce", WORKFLOW, str(candidate)]) == 0
    assert capsys.readouterr().out.strip() == blob
    assert json.loads((root / gate_protected.FROZEN).read_bytes())[WORKFLOW].count(blob) == 1
    announcement = commit(root)
    (root / ci_frozen.CANDIDATES / blob).write_bytes(b"uncommitted replacement")
    assert ci_frozen.main(["land", WORKFLOW, blob, "--base", "dev"]) == 0
    assert capsys.readouterr().out == ""
    assert (root / WORKFLOW).read_bytes() == CONTENT
    landing = commit(root)
    assert gate_protected._frozen_problems(root, f"{announcement}^", f"{announcement}^", landing)


@pytest.mark.feature("frozen-candidate-announces-a-rollback")
def test_announcing_an_earlier_revision_again_lists_it_last(tmp_path: Path) -> None:
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    earlier = tmp_path / "earlier.yml"
    earlier.write_bytes((root / WORKFLOW).read_bytes())
    candidate = tmp_path / "reviewed.yml"
    candidate.write_bytes(CONTENT)
    newer = ci_frozen.announce(root, WORKFLOW, candidate)
    older = ci_frozen.announce(root, WORKFLOW, earlier)
    assert json.loads((root / gate_protected.FROZEN).read_bytes())[WORKFLOW] == [older, newer, older]


def test_yaml_candidate_lands_with_default_integration_base_from_nested_directory(tmp_path, monkeypatch):
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    workflow = ".github/workflows/alternate.yaml"
    (root / WORKFLOW).rename(root / workflow)
    registry = root / gate_protected.FROZEN
    accepted = json.loads(registry.read_bytes())
    registry.write_text(json.dumps({workflow: accepted[WORKFLOW]}))
    candidate = tmp_path / "reviewed.yaml"
    candidate.write_bytes(CONTENT)
    blob = ci_frozen.announce(root, workflow, candidate)
    commit(root)
    git(root, "update-ref", "refs/remotes/origin/dev", "HEAD")

    ci_frozen.land(root, workflow, blob)
    assert (root / workflow).read_bytes() == CONTENT
    git(root, "checkout", "--", workflow)
    monkeypatch.chdir(root / ".github" / "workflows")
    assert ci_frozen.main(["land", workflow, blob]) == 0
    assert (root / workflow).read_bytes() == CONTENT


def test_cli_requires_an_action(capsys):
    from scripts import ci_frozen

    with pytest.raises(SystemExit) as exc:
        ci_frozen.main([])
    assert exc.value.code == 2
    assert "required" in capsys.readouterr().err


def test_missing_committed_candidate_reports_git_failure(tmp_path):
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    candidate = tmp_path / "reviewed.yml"
    candidate.write_bytes(CONTENT)
    blob = ci_frozen.announce(root, WORKFLOW, candidate)
    (root / ci_frozen.CANDIDATES / blob).unlink()
    commit(root)
    with pytest.raises(subprocess.CalledProcessError) as exc:
        ci_frozen.land(root, WORKFLOW, blob, "dev")
    assert exc.value.returncode == 128
    assert b"does not exist" in exc.value.stderr
    assert (root / WORKFLOW).read_bytes() == b"name: Old\n"


@pytest.mark.feature("frozen-candidate-command-gate-file-names")
@pytest.mark.parametrize("action", [None, "announce", "land"])
def test_cli_help_names_gate_files(capsys: pytest.CaptureFixture[str], action: str | None) -> None:
    from scripts import ci_frozen

    argv = [action] if action else []
    with pytest.raises(SystemExit) as exc:
        ci_frozen.main([*argv, "--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "workflow" not in help_text
    if action:
        assert "gate_file" in help_text.split()
    else:
        assert " ".join(help_text.split("\n\n")[1].split()) == (
            "Announce exact frozen gate file bytes, then land them after the announcement merges."
        )
        listing = " ".join(help_text.split())
        assert "announce Commit the registry and stored candidate in an announcement PR." in listing
        assert "land Restore an accepted candidate from the integration branch." in listing


@pytest.mark.feature("frozen-candidate-command-gate-file-names")
def test_helpers_accept_gate_file_keyword(tmp_path: Path) -> None:
    from scripts import ci_frozen

    root = frozen_repo(tmp_path)
    path = "scripts/gate_protected.py"
    register(root, path)
    candidate = tmp_path / "reviewed"
    candidate.write_bytes(CONTENT)
    blob = ci_frozen.announce(root=root, gate_file=path, candidate=candidate)
    assert (root / path).read_bytes() == REGISTERED
    commit(root)
    ci_frozen.land(root=root, gate_file=path, blob=blob, base="dev")
    assert (root / path).read_bytes() == CONTENT
