import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from tests.contracts.ci_tiers.test_workflow import enabled
from tests.test_ci_hosted_lanes import _evaluate

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parent.parent


def _workflow() -> dict:
    return yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())


@pytest.mark.parametrize("exit_code", [0, 3], ids=["success", "failure"])
@pytest.mark.feature("lab-static-jobs-hold-lab-steps")
def test_the_collection_step_propagates_its_exit_code(tmp_path: Path, exit_code: int) -> None:
    binary = tmp_path / "bin"
    binary.mkdir()
    python = binary / "python"
    python.write_text(f"#!/usr/bin/env bash\nexit {exit_code}\n")
    python.chmod(0o755)
    step = next(
        step for step in _workflow()["jobs"]["collect"]["steps"] if step.get("name") == "Collect the head's tests"
    )
    outcome = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=dict(
            os.environ,
            PATH=f"{binary}:{os.environ['PATH']}",
            COLLECTED=str(tmp_path / "collected.json"),
        ),
        capture_output=True,
        text=True,
    )
    assert outcome.returncode == exit_code


@pytest.mark.feature("collect-dev-checkout-fetches-graded-history")
def test_the_collection_of_a_dev_gate_fetches_only_the_history_of_the_graded_commit() -> None:
    first, second = _workflow()["jobs"]["collect"]["steps"][:2]
    checkout = first["with"]
    assert second["with"] == checkout
    assert set(checkout) == {"ref", "fetch-depth", "filter"}
    assert checkout["ref"] == "${{ github.event.inputs.head || github.sha }}"
    assert checkout["filter"] == "blob:none"
    depth = str(checkout["fetch-depth"])
    assert depth.endswith("&& 2147483647 || 0 }}")
    assert [event for event in ("merge_group", "workflow_dispatch") if enabled(depth, event, {})] == [
        "workflow_dispatch"
    ]
    assert not enabled(depth, "workflow_dispatch", {}, ref="refs/heads/feature")


def _git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=gate", "-c", "user.email=gate@example.com"]
    done = subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.mark.parametrize("known", [True, False], ids=["held", "missing"])
@pytest.mark.feature("collect-dev-checkout-fetches-graded-history")
def test_the_collection_reads_its_base_from_the_graded_history_alone_and_fails_on_a_missing_base(
    tmp_path: Path, known: bool
) -> None:
    origin, work, runner = tmp_path / "origin", tmp_path / "work", tmp_path / "runner"
    for folder in (origin, work, runner):
        folder.mkdir()
    _git(origin, "init", "-q", "-b", "dev")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "promoted")
    promoted = _git(origin, "rev-parse", "HEAD")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "graded")
    graded = _git(origin, "rev-parse", "HEAD")
    _git(work, "init", "-q")
    _git(work, "fetch", "-q", "--no-tags", "--depth=2147483647", origin.as_uri(), graded)
    _git(work, "checkout", "-q", "--detach", graded)
    step = next(s for s in _workflow()["jobs"]["collect"]["steps"] if s.get("name") == "Check out the base revision")
    outcome = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=work,
        env=dict(os.environ, BASE=promoted if known else "1" * 40, RUNNER_TEMP=str(runner)),
        capture_output=True,
        text=True,
    )
    assert (outcome.returncode == 0) is known
    assert (runner / "base").exists() is known
    if known:
        assert _git(runner / "base", "rev-parse", "HEAD") == promoted


_TAKE = "Take the list the push of this commit made"
_LISTED = ["tests/test_a.py::test_b[x@y]", "tests/test_a.py::test_a", "tests/sub/test_c.py::test_c"]


def _plain_environment() -> dict[str, str]:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    return {**kept, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}


def _record(repo: Path, out: Path, nodeids: list[str]) -> bytes:
    listed = out / "listed.json"
    listed.write_text(json.dumps(nodeids))
    record = out / "record.json"
    command = [sys.executable, "-m", "tests.count_floor", "--head", str(repo), "--tests", "tests/"]
    subprocess.run(
        [*command, "--record", str(record), "--collected", str(listed)],
        cwd=repo,
        env=_plain_environment(),
        check=True,
        capture_output=True,
    )
    return record.read_bytes()


@pytest.mark.parametrize(
    ("offers", "taken"),
    [
        (["graded"], True),
        (["older-tree", "graded"], True),
        (["broken", "graded"], True),
        (["older-tree"], False),
        (["other-label"], False),
        (["branch"], False),
        (["expired"], False),
        (["broken"], False),
        ([], False),
        (None, False),
    ],
    ids=[
        "record-of-the-commit",
        "after-a-gate-that-graded-an-older-commit",
        "after-a-broken-download",
        "another-tree-under-the-label",
        "another-commit",
        "a-branch-run",
        "an-expired-record",
        "only-a-broken-download",
        "no-record",
        "no-answer-from-github",
    ],
)
@pytest.mark.feature("gate-takes-list-of-graded-commit")
def test_a_gate_takes_only_the_list_dev_kept_for_the_very_commit_it_grades(
    tmp_path: Path, offers: list[str] | None, taken: bool
) -> None:
    repo, runner, store, binary = (tmp_path / name for name in ("repo", "runner", "store", "bin"))
    for folder in (repo / "tests", runner, store, binary):
        folder.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "dev")
    (repo / ".gitignore").write_text("__pycache__/\n")
    (repo / "tests/__init__.py").touch()
    (repo / "tests/count_floor.py").write_text((_ROOT / "tests/count_floor.py").read_text())
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "older")
    older = _record(repo, tmp_path, ["tests/test_a.py::test_gone"])
    (repo / "tests/test_a.py").write_text("def test_a(): pass\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "graded")
    graded, sha = _record(repo, tmp_path, _LISTED), _git(repo, "rev-parse", "HEAD")
    written_by_the_planner_meanwhile = repo / "reused-tests.json"
    written_by_the_planner_meanwhile.write_text("{}")
    kinds = {
        "graded": ("dev", sha, graded),
        "older-tree": ("dev", sha, older),
        "other-label": ("dev", "f" * 40, graded),
        "branch": ("ci-plant", sha, graded),
        "expired": ("dev", sha, graded),
        "broken": ("dev", sha, None),
    }
    artifacts = []
    for number, offer in enumerate(offers or [], start=1):
        branch, label, record = kinds[offer]
        run = {"head_branch": branch, "head_sha": label, "repository_id": 1, "head_repository_id": 1}
        artifacts.append({"id": number, "expired": offer == "expired", "workflow_run": run})
        archive = store / f"{number}.zip"
        if record is None:
            archive.write_text("junk")
            continue
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("record.json", record)
    if offers is not None:
        (store / "listing.json").write_text(json.dumps({"artifacts": artifacts}))
    gh = binary / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'[[ "$2" == */zip ]] || exec cat "{store}/listing.json"\n'
        f'id="${{2%/zip}}"\nexec cat "{store}/${{id##*/}}.zip"\n'
    )
    gh.chmod(0o755)
    collected, output = runner / "collected.json", tmp_path / "output"
    output.touch()
    environment = _plain_environment()
    step = next(step for step in _workflow()["jobs"]["collect"]["steps"] if step.get("name") == _TAKE)
    outcome = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=repo,
        env={
            **environment,
            "PATH": f"{binary}:{environment['PATH']}",
            "RUNNER_TEMP": str(runner),
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_OUTPUT": str(output),
            "RECORD": "count-record-3.12",
            "COLLECTED": str(collected),
        },
        capture_output=True,
        text=True,
    )
    assert outcome.returncode == 0, outcome.stdout + outcome.stderr
    assert output.read_text() == ("taken=true\n" if taken else ""), outcome.stdout + outcome.stderr
    assert collected.exists() is taken
    if taken:
        assert json.loads(collected.read_text()) == _LISTED


@pytest.mark.feature("gate-takes-list-of-graded-commit")
def test_a_gate_lists_the_tests_itself_unless_it_took_a_list() -> None:
    steps = _workflow()["jobs"]["collect"]["steps"]
    names = [step.get("name") for step in steps]
    plan, take, listing, upload = (
        steps[names.index(name)]
        for name in (
            "Plan the tests whose inputs did not change",
            _TAKE,
            "Collect the head's tests",
            "Upload the head count for later bases",
        )
    )
    assert names.index(plan["name"]) < names.index(take["name"]) == names.index(listing["name"]) - 1
    assert take["continue-on-error"] is True
    assert take["timeout-minutes"] <= 2
    assert listing["if"] == f"steps.{take['id']}.outputs.taken != 'true'"
    assert take["env"]["COLLECTED"] == listing["env"]["COLLECTED"]
    assert take["env"]["RECORD"] == upload["with"]["name"]
    events = ("workflow_dispatch", "merge_group", "pull_request", "push")
    condition = "${{ " + take["if"] + " }}"
    assert [event for event in events if _evaluate(condition, event_name=event)] == ["workflow_dispatch"]


@pytest.mark.feature("gate-takes-list-of-graded-commit")
def test_the_list_dev_keeps_names_the_same_tests_as_the_list_a_gate_makes(tmp_path: Path) -> None:
    from tests.count_floor import collect_all
    from tests.duration_coverage import collected_tests

    suites = {
        "a/test_plain.py": "def test_plain(): pass\n",
        "a-b/test_group.py": "import pytest\n@pytest.mark.xdist_group('one')\ndef test_group(): pass\n",
        "test_at.py": "import pytest\n@pytest.mark.parametrize('value', ['x@y', 'z'])\ndef test_at(value): pass\n",
    }
    for name, source in suites.items():
        path = tmp_path / "tests" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    kept = collect_all({"head": tmp_path}, "tests/")["head"]
    assert kept is not None
    assert len(kept) == 4
    assert sorted(kept) == sorted(collected_tests(tmp_path))


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_planner_of_a_dev_gate_starts_before_the_restore_and_reads_nothing_it_still_unpacks() -> None:
    steps = _workflow()["jobs"]["collect"]["steps"]
    [restore] = [step for step in steps if step.get("with", {}).get("restore-keys") == "dep-records-"]
    [plan] = [step for step in steps if step.get("name") == "Plan the tests whose inputs did not change"]
    names = [step.get("name") for step in steps]
    before = steps[: steps.index(plan)]
    assert [step["name"] for step in before[-2:]] == [
        "Use the test environment",
        "Mint the token that reads the dev count record",
    ]
    assert steps.index(plan) < names.index("Check out the base revision")
    [waiting] = [step for step in _workflow()["jobs"]["split"]["steps"] if "COLLECTION_STEP" in step.get("env", {})]
    assert steps.index(restore) == names.index(waiting["env"]["COLLECTION_STEP"]) + 1
    assert restore["uses"].startswith("actions/cache/restore@")
    assert restore["with"]["path"] == "~/dep-records"
    assert restore["continue-on-error"] is True
    [folder] = [line.strip() for line in plan["run"].splitlines() if "DEP_RECORDS" in line]
    assert folder == 'export DEP_RECORDS="$RUNNER_TEMP/dep-records"'
    events = ("merge_group", "workflow_dispatch", "pull_request")
    assert [event for event in events if enabled(restore["if"], event, {})] == ["workflow_dispatch"]
    assert not enabled(restore["if"], "workflow_dispatch", {}, ref="refs/heads/feature")


@pytest.mark.feature("test-count-mints-no-unread-token")
def test_only_the_collect_job_mints_the_token_of_the_dev_count_record() -> None:
    jobs = _workflow()["jobs"]
    minted = {
        name: [step for step in jobs[name]["steps"] if "create-github-app-token" in step.get("uses", "")]
        for name in ("test-count", "collect")
    }
    assert minted["test-count"] == []
    [token] = minted["collect"]
    readers = [step for step in jobs["collect"]["steps"] if f"steps.{token['id']}.outputs.token" in str(step)]
    assert [step["name"] for step in readers] == ["Plan the tests whose inputs did not change", _TAKE]
    assert token["if"] == readers[0]["if"]
    assert {key: value for key, value in token["with"].items() if key.startswith("permission-")} == {
        "permission-actions": "read",
        "permission-pull-requests": "read",
    }
