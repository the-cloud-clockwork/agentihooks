import json
import os
import re
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_test_plan, dep_manifest
from tests.test_ci_test_plan import LATER, REPOSITORY, _counted, _github, _manifest, _run

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
WAIT = "Wait for the stored test times"


def _git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _changed(repo: Path, path: str) -> tuple[str, str]:
    """A repository with a Tests workflow whose second commit changes the path, with both commits."""
    _git(repo, "init", "-q")
    commits: list[str] = []
    workflow = repo / ".github/workflows/test.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(yaml.safe_dump({"jobs": LIVE}))
    for text in ("a = 1\n", "a = 2\n"):
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", text)
        commits.append(_git(repo, "rev-parse", "HEAD"))
    return commits[0], commits[1]


def _record(commit: str) -> dict[str, Any]:
    return {**_manifest(1), "commit": commit, "version": 2}


def _plan(monkeypatch: pytest.MonkeyPatch, repo: Path, head: str, out: Path) -> tuple[str, list[str]]:
    requests = _counted(monkeypatch)
    monkeypatch.setenv("GITHUB_OUTPUT", str(out / "output"))
    flags = ["--repository", REPOSITORY, "--head", head, "--before", LATER, "--repo", str(repo)]
    assert ci_test_plan.main([*flags, "--out", str(out / "plan.json")]) == 0
    return (out / "output").read_text(), [endpoint for endpoint in requests if endpoint.endswith("/zip")]


UPLOAD = ".github/actions/upload/action.yml"
LIVE: dict[str, Any] = {
    "unit": {"needs": ["select", "admission", "lab-authority"]},
    "unit-rerun": {"needs": "unit-lost"},
    "unit-lost": {"needs": ["unit"]},
    "split": {"needs": ["admission", "queue-order"]},
    "select": {"needs": ["reuse"], "steps": [{"uses": "./.github/actions/upload"}]},
    "collect": {},
    "admission": {},
    "queue-order": {},
    "lab-authority": {},
    "reuse": {},
    "lint": {},
}
GLOBAL = [UPLOAD, ".github/test-requirements.lock", ".github/workflows/test.yml", "pyproject.toml"]
GLOBAL += [".test_durations", "setup.py"]
OTHER_WORKFLOW = ".github/workflows/pages.yml"
EVERY_TEST = ["tests/conftest.py", "tests/deep/conftest.py", "tests/dep_inputs.py", "tests/dep_child.py"]


@pytest.mark.feature("test-plan-asks-global-changes-first")
@pytest.mark.parametrize("path", [*GLOBAL, *EVERY_TEST])
def test_a_changed_global_input_ends_the_plan_before_the_record_is_downloaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], path: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    base, head = _changed(repo, path)
    _github(monkeypatch, [_run(1, head_sha=base)], manifests={1: _record(base)})
    output, downloads = _plan(monkeypatch, repo, head, tmp_path)
    assert downloads == []
    assert output == f"reused=0\nrun=1\ncommit={base}\n"
    assert not (tmp_path / "plan.json").exists()
    assert f"Dev run 1 on {base}: every test invalidated by {path}, 0 reused\n" in capsys.readouterr().out


@pytest.mark.feature("test-plan-asks-global-changes-first")
@pytest.mark.parametrize(
    "path",
    [
        "docs/a.md",
        "scripts/a.py",
        "tests/test_b.py",
        ".semgrep-incidents/a.py",
        ".github/workflows/pages.yml",
        ".github/CODEOWNERS",
        ".github/new-file.json",
        ".github/coverage/combine.sh",
        ".github/actions/protected-job/action.yml",
    ],
)
def test_a_change_that_names_alone_cannot_call_global_still_reads_the_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    base, head = _changed(repo, path)
    _github(monkeypatch, [_run(1, head_sha=base)], manifests={1: _record(base)})
    output, downloads = _plan(monkeypatch, repo, head, tmp_path)
    assert len(downloads) == 1
    assert output == f"reused=1\nrun=1\ncommit={base}\n"


@pytest.mark.feature("test-plan-asks-global-changes-first")
def test_a_run_with_failed_unit_shards_never_ends_the_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    base, head = _changed(repo, "pyproject.toml")
    runs = [_run(2, head_sha=base), _run(1, head_sha=head)]
    manifests = {2: _record(base), 1: _record(head)}
    _github(monkeypatch, runs, manifests=manifests, failed={(2, "unit (3.12, 4)")})
    output, downloads = _plan(monkeypatch, repo, head, tmp_path)
    assert len(downloads) == 1
    assert output == f"reused=1\nrun=1\ncommit={head}\n"


@pytest.mark.feature("test-plan-asks-global-changes-first")
def test_a_commit_the_checkout_lacks_is_no_global_change(tmp_path: Path) -> None:
    _, head = _changed(tmp_path, "pyproject.toml")
    assert dep_manifest.global_change(tmp_path, "0" * 40, head) is None


@pytest.mark.feature("test-plan-asks-global-changes-first")
@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("path", [*GLOBAL, OTHER_WORKFLOW, ".github/workflows/a.py", "hooks/a.py"])
def test_the_early_answer_never_calls_global_what_the_record_would_not(tmp_path: Path, path: str, version: int) -> None:
    base, head = _changed(tmp_path, path)
    changed = dep_manifest.changes(tmp_path, base, head)
    _, cause = dep_manifest.invalidated({**_record(base), "version": version}, changed)
    assert dep_manifest.global_change(tmp_path, base, head) == (None if path == OTHER_WORKFLOW else cause)


@pytest.mark.feature("test-plan-asks-global-changes-first")
@pytest.mark.parametrize("path", [*EVERY_TEST, "tests/test_b.py", "tests/conftest.json", "docs/conftest.md"])
def test_the_early_answer_names_a_file_under_tests_only_when_it_reruns_every_test(tmp_path: Path, path: str) -> None:
    base, head = _changed(tmp_path, path)
    record = _record(base)
    hit, _ = dep_manifest.invalidated(record, dep_manifest.changes(tmp_path, base, head))
    assert hit == (set(record["tests"]) if path in EVERY_TEST else set())
    assert dep_manifest.global_change(tmp_path, base, head) == (path if path in EVERY_TEST else None)


@pytest.mark.feature("gate-ignores-unexecuted-github-files")
@pytest.mark.parametrize(
    ("job", "reused"),
    [
        *((job, 1) for job in ("lint", "admission", "queue-order", "lab-authority", "reuse")),
        *((job, 0) for job in ("unit", "unit-rerun", "unit-lost", "split", "select", "collect")),
    ],
)
def test_a_changed_tests_workflow_voids_the_record_only_when_the_unit_jobs_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, job: str, reused: int
) -> None:
    repo = tmp_path / "repo"
    file = repo / ".github/workflows/test.yml"
    file.parent.mkdir(parents=True)
    _git(repo, "init", "-q")
    commits: list[str] = []
    for jobs in (LIVE, {**LIVE, job: {**LIVE[job], "steps": [{"run": "changed"}]}}):
        file.write_text(yaml.safe_dump({"jobs": jobs}))
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "workflow")
        commits.append(_git(repo, "rev-parse", "HEAD"))
    base, head = commits
    _github(monkeypatch, [_run(1, head_sha=base)], manifests={1: _record(base)})
    output, downloads = _plan(monkeypatch, repo, head, tmp_path)
    assert output == f"reused={reused}\nrun=1\ncommit={base}\n"
    assert len(downloads) == reused


def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def _named(steps: list[dict[str, Any]], name: str) -> int:
    return next(at for at, step in enumerate(steps) if step.get("name") == name)


@pytest.mark.feature("split-starts-beside-selection")
def test_the_split_starts_beside_the_selection_and_the_collection() -> None:
    split = _jobs()["split"]
    assert split["needs"] == ["admission", "queue-order"]
    assert not re.search(r"needs\.(select|reuse|collect)\b", json.dumps(split))


@pytest.mark.feature("split-starts-beside-selection")
def test_the_split_waits_for_the_step_after_every_artifact_the_selection_hands_it() -> None:
    jobs = _jobs()
    select, split = jobs["select"]["steps"], jobs["split"]["steps"]
    wait = split[_named(split, WAIT)]
    assert wait["env"]["TIMES_JOB"] == "select"
    marked = _named(select, wait["env"]["TIMES_STEP"])
    handed = {"dev-durations", "requeue-3.12"}
    uploads = {step["with"]["name"]: at for at, step in enumerate(select) if "retry-upload" in step.get("uses", "")}
    assert handed <= uploads.keys()
    assert all(uploads[name] < marked for name in handed)
    times = _named(split, "Download the queued run's dev durations")
    assert split[times]["if"] == f"steps.{wait['id']}.outputs.queued == 'true'"
    assert _named(split, WAIT) < times < _named(split, "Require successful early collection")


@pytest.mark.feature("split-starts-beside-selection")
def test_a_dispatched_gate_waits_for_the_selection_only_when_no_earlier_gate_kept_its_times() -> None:
    jobs = _jobs()
    split = jobs["split"]["steps"]
    kept = _named(split, "Take the times an earlier gate kept")
    step = split[kept]
    assert step["uses"] == "actions/cache/restore@v4"
    assert step["if"] == "github.event_name == 'workflow_dispatch'"
    refresh = jobs["refresh-durations"]["steps"]
    saved = refresh[_named(refresh, "Save merged durations to the cache")]["with"]
    assert step["with"] == {**saved, "restore-keys": "durations-merged-"}
    assert saved["key"].startswith(step["with"]["restore-keys"])
    assert kept < _named(split, WAIT)
    missed = f"github.event_name == 'workflow_dispatch' && steps.{step['id']}.outputs.cache-matched-key == ''"
    assert split[_named(split, WAIT)]["if"] == f"github.event_name == 'merge_group' || ({missed})"


DONE, HELD, RED = "success", None, "failure"


@pytest.mark.feature("split-starts-beside-selection")
@pytest.mark.parametrize(
    ("polls", "queued", "asked"),
    [
        ([("queued", None, "absent"), ("in_progress", None, HELD), ("in_progress", None, DONE)], True, 3),
        ([("completed", "success", DONE)], True, 1),
        ([("in_progress", None, RED), ("completed", "failure", RED)], False, 2),
        ([("completed", "cancelled", "skipped")], False, 1),
        ([("completed", "success", "absent")], False, 1),
        ([("queued", None, "absent")], False, 4),
    ],
)
def test_the_wait_ends_on_the_restored_times_or_on_a_selection_that_ended_without_them(
    tmp_path: Path, polls: list[tuple[str, str | None, str | None]], queued: bool, asked: int
) -> None:
    steps = _jobs()["split"]["steps"]
    wait = steps[_named(steps, WAIT)]
    for at, (status, conclusion, step) in enumerate(polls, start=1):
        listed = [] if step == "absent" else [{"name": wait["env"]["TIMES_STEP"], "conclusion": step}]
        job = {"name": "select", "status": status, "conclusion": conclusion, "steps": listed}
        marked = [{"name": wait["env"]["TIMES_STEP"], "conclusion": "success"}]
        decoy = {"name": "collect (3.12)", "status": "completed", "conclusion": "success", "steps": marked}
        (tmp_path / f"{at}.json").write_text(json.dumps({"jobs": [decoy, job]}))
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "gh").write_text(
        '#!/usr/bin/env bash\nprintf x >> "$CALLS"\nwhile [[ "$1" != --jq ]]; do shift; done\n'
        'page="$(wc -c < "$CALLS")"\n[[ -f "$PAGES/$page.json" ]] || page="$LAST"\njq -r "$2" "$PAGES/$page.json"\n'
    )
    (binary / "sleep").write_text("#!/usr/bin/env bash\n")
    for stub in binary.iterdir():
        stub.chmod(0o755)
    (binary / "python").symlink_to(sys.executable)
    literal = {name: value for name, value in wait["env"].items() if "${{" not in value}
    assert int(literal["TIMES_POLLS"]) * 15 < (_jobs()["split"]["timeout-minutes"] - 10) * 60
    stubbed = {"CALLS": str(tmp_path / "calls"), "PAGES": str(tmp_path), "GITHUB_OUTPUT": str(tmp_path / "out")}
    stubbed |= {"TIMES_POLLS": "4", "LAST": str(len(polls)), "GH_TOKEN": "app"}
    environ = {**os.environ, **literal, **stubbed, "PATH": f"{binary}:{os.environ['PATH']}"}
    ran = subprocess.run(["bash", "-e", "-c", wait["run"]], env=environ, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    assert (tmp_path / "out").read_text() == f"queued={str(queued).lower()}\n"
    assert (tmp_path / "calls").read_text() == "x" * asked
    assert ("::warning" in ran.stdout) is not queued


def _held(path: str, patterns: list[str]) -> bool:
    return any(
        path.startswith(listed[1:]) if listed.endswith("/") else fnmatch(path, listed[1:]) for listed in patterns
    )


@pytest.mark.feature("split-checks-out-what-it-reads")
def test_the_split_fetches_one_commit_and_every_file_its_steps_read() -> None:
    steps = _jobs()["split"]["steps"]
    checkout = steps[0]["with"]
    assert checkout["fetch-depth"] == 1
    assert checkout["sparse-checkout-cone-mode"] is False
    patterns = checkout["sparse-checkout"].split()
    assert all(listed.startswith("/") for listed in patterns)
    modules = {module for step in steps for module in re.findall(r"\bpython3? -m ([\w.]+)", step.get("run", ""))}
    assert {"tests.dev_durations", "tests.queue_shards", "scripts.ci_requeue_reuse"} <= modules
    loaded = (
        "import importlib, json, sys\nfor name in sys.argv[1:]: importlib.import_module(name)\n"
        "print(json.dumps([str(m.__file__) for m in list(sys.modules.values()) if getattr(m, '__file__', None)]))"
    )
    lazy = "scripts.swarm.github_reads"
    ran = subprocess.run(
        [sys.executable, "-c", loaded, *sorted(modules - {"zipfile"}), lazy], cwd=ROOT, capture_output=True, text=True
    )
    assert ran.returncode == 0, ran.stderr
    files = [Path(name).resolve() for name in json.loads(ran.stdout)]
    read = {file.relative_to(ROOT).as_posix() for file in files if file.is_relative_to(ROOT)}
    read = {file for file in read if "site-packages" not in file}
    read |= {f"{step['uses'][2:]}/action.yml" for step in steps if step.get("uses", "").startswith("./")}
    read |= {".test_durations", ".test_durations-3.12", "pyproject.toml", ".github/test-excludes.txt"}
    read |= {".github/test-constraints.txt", ".github/test-requirements.lock"}
    assert sorted(file for file in read if not _held(file, patterns)) == []


@pytest.mark.feature("split-checks-out-what-it-reads")
def test_no_step_of_the_split_reads_history() -> None:
    commands = "\n".join(step.get("run", "") for step in _jobs()["split"]["steps"])
    assert not re.search(r"\bgit (?!hub)", commands)
