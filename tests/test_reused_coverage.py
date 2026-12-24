import json
import os
import shutil
import sqlite3
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any

import pytest
import yaml
from coverage import CoverageData

from scripts import coverage_check, reused_coverage

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "test.yml"
OLD = "def kept():\n    return 1\n\n\ndef changed():\n    return 2\n"
NEW = "import os\n\n\ndef kept():\n    return 1\n\n\ndef changed():\n    return 3\n"


def _record(path: Path, arcs: dict[str, dict[str, list[tuple[int, int]]]]) -> None:
    data = CoverageData(basename=str(path))
    for context, files in arcs.items():
        data.set_context(context)
        data.add_arcs(files)
    data.write()


def _arcs(path: Path) -> dict[str, set[tuple[int, int]]]:
    data = CoverageData(basename=str(path))
    data.read()
    return {name: set(data.arcs(name)) for name in data.measured_files()}


@pytest.mark.feature("small-reuse-compact-coverage")
@pytest.mark.parametrize("arcs", [True, False])
def test_few_reused_tests_keep_compact_exact_coverage(tmp_path: Path, arcs: bool) -> None:
    source = tmp_path / "source.coverage"
    data = CoverageData(basename=str(source))
    for context, values in (("", [1]), ("tests/test_a.py::test_kept|run", [2])):
        data.set_context(context)
        if arcs:
            data.add_arcs({"hooks/kept.py": [(value, value + 1) for value in values]})
        else:
            data.add_lines({"hooks/kept.py": values})
    data.add_file_tracers({"hooks/kept.py": "plugin"})
    data.set_context("tests/test_a.py::test_other|run")
    if arcs:
        data.add_arcs({"hooks/other.py": [(value, value + 1) for value in range(20_000)]})
    else:
        data.add_lines({"hooks/other.py": range(1, 8_000_000, 256)})
    data.write()
    original = source.read_bytes()
    out = tmp_path / "kept.coverage"
    assert reused_coverage.keep(source, out, {"tests/test_a.py::test_kept"}, {}) == 1
    kept = CoverageData(basename=str(out))
    kept.read()
    assert kept.measured_files() == {"hooks/kept.py"}
    assert kept.measured_contexts() == {"", "tests/test_a.py::test_kept|run"}
    assert kept.lines("hooks/kept.py") == ([1, 2, 3] if arcs else [1, 2])
    assert kept.file_tracer("hooks/kept.py") == "plugin"
    if arcs:
        assert set(kept.arcs("hooks/kept.py") or []) == {(1, 2), (2, 3)}
    with sqlite3.connect(source) as before, sqlite3.connect(out) as after:
        for table in ("coverage_schema", "meta", "tracer"):
            assert (
                before.execute(f"select * from {table}").fetchall()
                == after.execute(f"select * from {table}").fetchall()
            )
    assert source.read_bytes() == original
    assert out.stat().st_size < source.stat().st_size / 8


@pytest.mark.feature("small-reuse-compact-coverage")
def test_carried_coverage_preserves_complete_sonar_reports(tmp_path: Path) -> None:
    sources = {
        "hooks/imports.py": "\nvalue = 1\n",
        "hooks/unrelated.py": "value = 2\n",
        "hooks/branchy.py": "def pick(flag):\n    if flag:\n        return 1\n    return 2\n",
        "scripts/fresh.py": "value = 3\n",
        "scripts/client.js": "function showCoverageFixture(value) {\n  return value + 'distinct coverage fixture result';\n}\n",
    }
    for name, text in sources.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    source = tmp_path / "source.coverage"
    _record(
        source,
        {
            "": {"hooks/imports.py": [(-1, 1), (1, -1)], "hooks/branchy.py": [(-1, 1), (1, -1)]},
            "tests/test_a.py::kept|run": {"hooks/branchy.py": [(-1, 2), (2, 3), (3, -1)]},
            "tests/test_a.py::other|run": {"hooks/branchy.py": [(-1, 2), (2, 4), (4, -1)]},
        },
    )
    unrelated = tmp_path / "unrelated.coverage"
    _record(unrelated, {"": {"hooks/unrelated.py": [(-1, 1), (1, -1)]}})
    captures = tmp_path / "captures"
    (captures / "sources").mkdir(parents=True)
    script = sources["scripts/client.js"]
    (captures / "sources/s.js").write_text(script)
    for name, test, count in (
        ("capture-browser-kept.json", "tests/test_a.py::kept (call)", 1),
        ("capture-node-import.json", "", 1),
        ("capture-node-other.json", "tests/test_a.py::other (call)", 100),
    ):
        (captures / name).write_text(
            json.dumps(
                {
                    "test": test,
                    "result": [
                        {
                            "source": "s",
                            "functions": [
                                {
                                    "ranges": [
                                        {
                                            "startOffset": 0,
                                            "endOffset": len(script),
                                            "count": count,
                                        }
                                    ]
                                }
                            ],
                        }
                    ],
                }
            )
        )
    clock = tmp_path / "clock"
    clock.mkdir()
    (clock / "sitecustomize.py").write_text(
        "import coverage.xmlreport\nfrom types import SimpleNamespace\n"
        "coverage.xmlreport.time = SimpleNamespace(time=lambda: 1700000000)\n"
    )
    reports = []
    for mode in ("expected", "actual"):
        shards = tmp_path / ".coverage-shards"
        if shards.exists():
            shutil.rmtree(shards)
        fresh = shards / "coverage-3.12-1/.coverage"
        fresh.parent.mkdir(parents=True)
        _record(fresh, {"": {"scripts/fresh.py": [(-1, 1), (1, -1)]}})
        carried = shards / "branch-fixture/1"
        carried.mkdir(parents=True)
        if mode == "expected":
            _record(
                carried / ".coverage",
                {
                    "": {
                        "hooks/imports.py": [(-2, 2), (2, -2)],
                        "hooks/unrelated.py": [(-1, 1), (1, -1)],
                        "hooks/branchy.py": [(-1, 1), (1, -1), (-1, 2), (2, 3), (3, -1)],
                    }
                },
            )
            js = carried / "js-coverage"
            (js / "sources").mkdir(parents=True)
            shutil.copyfile(captures / "sources/s.js", js / "sources/s.js")
            for name in ("capture-browser-kept.json", "capture-node-import.json"):
                shutil.copyfile(captures / name, js / name)
        else:
            reused_coverage.keep(
                source, carried / ".coverage-one", {"tests/test_a.py::kept"}, {"hooks/imports.py": {1: 2}}
            )
            reused_coverage.keep(unrelated, carried / ".coverage-two", {"tests/test_a.py::kept"}, {})
            assert reused_coverage.keep_captures(captures, carried / "js-coverage", {"tests/test_a.py::kept"}) == 2
        environment = dict(
            os.environ, SCOPE="selected", PYTHONPATH=os.pathsep.join((str(clock), os.environ.get("PYTHONPATH", "")))
        )
        result = subprocess.run(
            ["bash", str(ROOT / ".github/coverage/combine.sh"), "--downloaded", "1"],
            cwd=tmp_path,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        reports.append(((tmp_path / "coverage.xml").read_bytes(), (tmp_path / "lcov.info").read_bytes()))
    assert reports[0] == reports[1]
    assert b'filename="hooks/branchy.py"' in reports[1][0]
    assert b'condition-coverage="50% (1/2)"' in reports[1][0]
    assert b"SF:scripts/client.js" in reports[1][1]
    assert b"DA:2,2" in reports[1][1]


@pytest.mark.feature("small-reuse-compact-coverage")
def test_the_coverage_sqlite_runtime_enables_uri_paths() -> None:
    with sqlite3.connect(":memory:") as db:
        options = {row[0] for row in db.execute("pragma compile_options")}
    assert "USE_URI" in options


@pytest.mark.feature("small-reuse-compact-coverage")
def test_a_missing_coverage_source_is_never_created(tmp_path: Path) -> None:
    source = tmp_path / "missing.coverage"
    with pytest.raises((OSError, sqlite3.Error)):
        reused_coverage.keep(source, tmp_path / "out.coverage", set(), {})
    assert not source.exists()


@pytest.mark.feature("small-reuse-compact-coverage")
def test_the_carried_source_rejects_writes_after_attachment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source.coverage"
    _record(source, {"": {"hooks/source.py": [(-1, 1), (1, -1)]}})
    before = source.read_bytes()
    attached = []
    real_connect = sqlite3.connect

    class ReadOnlyConnection(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = ()) -> sqlite3.Cursor:
            cursor = super().execute(sql, parameters)
            if sql.lower().startswith("attach database"):
                with pytest.raises(sqlite3.OperationalError, match="readonly"):
                    super().execute("insert into original.meta values ('write_probe', 'forbidden')")
                attached.append(True)
            return cursor

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        if args and args[0] == tmp_path / "out.coverage":
            kwargs["factory"] = ReadOnlyConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(reused_coverage.sqlite3, "connect", connect)
    with sqlite3.connect(tmp_path / "other.sqlite", 0.5, check_same_thread=False) as other:
        assert type(other) is sqlite3.Connection
    assert reused_coverage.keep(source, tmp_path / "out.coverage", set(), {}) == 0
    assert attached == [True]
    assert source.read_bytes() == before


@pytest.mark.feature("small-reuse-compact-coverage")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("where type = 'table'", "where type = 'TABLE'"),
        ('"?mode=ro"', '"?mode=invalid"'),
        ('"?mode=ro"', '""'),
        ('"?mode=ro"', '"?mode=rw"'),
    ],
    ids=["table-literal", "invalid-mode", "removed-readonly", "writable-mode"],
)
def test_coverage_attachment_faults_fail_the_readonly_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    import inspect

    function = getattr(reused_coverage, "x_keep__mutmut_orig", reused_coverage.keep)
    original = inspect.getsource(function).replace("def x_keep__mutmut_orig(", "def keep(", 1)
    assert original.count(before) == 1
    namespace = dict(vars(reused_coverage))
    exec(compile(original.replace(before, after), "<coverage-attachment-fault>", "exec"), namespace)
    monkeypatch.setattr(reused_coverage, "keep", namespace["keep"])
    with pytest.raises((sqlite3.Error, pytest.fail.Exception)):
        test_the_carried_source_rejects_writes_after_attachment(tmp_path, monkeypatch)


@pytest.mark.feature("small-reuse-compact-coverage")
@pytest.mark.parametrize("equal,before,after", [(False, 2.0, 1.0), (True, 1.0, 2.0), (True, 1.0, 1.0)])
def test_coverage_carry_acceptance_rejects_loss_or_no_improvement(equal: bool, before: float, after: float) -> None:
    from tests.coverage_carry_replay import _accepted

    with pytest.raises(AssertionError):
        _accepted({"equal": equal, "before_seconds": before, "after_seconds": after})


def _steps(job: str) -> dict[str, dict]:
    return {step.get("name"): step for step in yaml.safe_load(WORKFLOW.read_text())["jobs"][job]["steps"]}


def test_unchanged_source_lines_follow_their_text_and_changed_lines_have_no_target():
    lines = reused_coverage.line_map(OLD, NEW)
    assert lines[1] == 4 and lines[2] == 5 and lines[5] == 8
    assert 6 not in lines


def test_only_the_reused_tests_and_import_time_keep_their_arcs_moved_onto_the_head_lines(tmp_path):
    source = tmp_path / "dev.coverage"
    _record(
        source,
        {
            "": {"hooks/a.py": [(-1, 1), (1, -1)], "hooks/gone.py": [(-1, 1)]},
            "tests/test_a.py::test_kept@grp|run": {"hooks/a.py": [(-1, 2), (2, -1)], "hooks/b.py": [(3, 4)]},
            "tests/test_a.py::test_rerun|run": {"hooks/a.py": [(-5, 6), (6, -5)], "hooks/b.py": [(7, 8)]},
        },
    )
    out = tmp_path / "reused" / ".coverage"
    moved = {"hooks/a.py": reused_coverage.line_map(OLD, NEW), "hooks/gone.py": None}
    assert reused_coverage.keep(source, out, {"tests/test_a.py::test_kept"}, moved) == 1
    assert _arcs(out) == {"hooks/a.py": {(-4, 4), (4, -4), (-4, 5), (5, -4)}, "hooks/b.py": {(3, 4)}}


def test_reusing_every_test_with_no_change_keeps_the_dev_arcs_exactly(tmp_path):
    source = tmp_path / "dev.coverage"
    recorded = {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}, "": {"hooks/b.py": [(1, 2)]}}
    _record(source, recorded)
    out = tmp_path / "out.coverage"
    assert reused_coverage.keep(source, out, {"tests/test_a.py::one"}, {}) == 1
    assert _arcs(out) == _arcs(source)


def test_files_only_executed_by_changed_tests_do_not_break_the_carried_coverage_merge(tmp_path):
    from coverage import Coverage

    kept = str(tmp_path / "kept.py")
    missing = str(tmp_path / "sample.py")
    Path(kept).write_text("value = 1\n")
    for arcs in (True, False):
        source = tmp_path / f"source-{arcs}.coverage"
        data = CoverageData(basename=str(source))
        record = data.add_arcs if arcs else data.add_lines
        data.set_context("tests/test_a.py::kept|run")
        record({kept: [(-1, 1), (1, -1)] if arcs else [1]})
        data.set_context("tests/test_a.py::changed|run")
        record({missing: [(-1, 1), (1, -1)] if arcs else [1]})
        data.write()
        out = tmp_path / f"carry-{arcs}" / ".coverage"

        assert reused_coverage.keep(source, out, {"tests/test_a.py::kept"}, {}) == 1
        merged = Coverage(data_file=str(tmp_path / f"merged-{arcs}.coverage"), config_file=False)
        merged.combine(data_paths=[str(out)], keep=True)
        merged.xml_report(outfile=str(tmp_path / f"coverage-{arcs}.xml"))
        assert merged.get_data().measured_files() == {kept}
        assert merged.get_data().measured_contexts() == {"tests/test_a.py::kept|run"}
        data.read()
        assert data.measured_files() == {kept, missing}


def test_the_command_remaps_files_changed_since_the_dev_commit(tmp_path):
    repo = tmp_path / "repo"
    (repo / "hooks").mkdir(parents=True)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    (repo / "hooks" / "a.py").write_text(OLD)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "dev"], check=True)
    commit = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    (repo / "hooks" / "a.py").write_text(NEW)
    subprocess.run([*git, "commit", "-qam", "head"], check=True)
    source = tmp_path / "dev.coverage"
    _record(source, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    reused = tmp_path / "reused.json"
    reused.write_text(json.dumps({"tests": ["tests/test_a.py::one"], "files": []}))
    out = tmp_path / "out" / ".coverage"
    args = ["--coverage", str(source), "--commit", commit, "--reused", str(reused), "--repo", str(repo)]
    args += ["--captures", str(tmp_path / "none"), "--captures-out", str(tmp_path / "js")]
    assert reused_coverage.main([*args, "--out", str(out)]) == 0
    assert _arcs(out) == {"hooks/a.py": {(-4, 5), (5, -4)}}


def test_the_dev_carry_leaves_out_tests_reused_from_pull_request_runs(tmp_path, monkeypatch):
    source = tmp_path / "dev.coverage"
    _record(
        source,
        {
            "tests/test_a.py::dev|run": {"hooks/a.py": [(-1, 2), (2, -1)]},
            "tests/test_a.py::branch@grp|run": {"hooks/a.py": [(-5, 6), (6, -5)]},
        },
    )
    reused = tmp_path / "reused.json"
    tests = ["tests/test_a.py::branch", "tests/test_a.py::dev"]
    reused.write_text(json.dumps({"tests": tests, "files": [], "branch": ["tests/test_a.py::branch"]}))
    monkeypatch.setattr(reused_coverage, "moved_lines", lambda repo, commit, head: {})
    out = tmp_path / "out" / ".coverage"
    args = ["--coverage", str(source), "--commit", "a" * 40, "--reused", str(reused)]
    args += ["--captures", str(tmp_path / "none"), "--captures-out", str(tmp_path / "js")]
    assert reused_coverage.main([*args, "--out", str(out)]) == 0
    assert _arcs(out) == {"hooks/a.py": {(-1, 2), (2, -1)}}


def _truncate(path: Path) -> None:
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])


def test_a_malformed_dev_coverage_fails_without_changing_the_shared_reuse_plan(tmp_path, monkeypatch, capsys):
    source = tmp_path / "dev.coverage"
    _record(source, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    _truncate(source)
    reused = tmp_path / "reused.json"
    plan = json.dumps({"tests": ["tests/test_a.py::one"], "files": []})
    reused.write_text(plan)
    monkeypatch.setenv("ARTIFACT", "coverage-3.12-9")
    args = ["--coverage", str(source), "--commit", "HEAD", "--reused", str(reused), "--repo", str(ROOT)]
    args += ["--captures", str(tmp_path / "none"), "--captures-out", str(tmp_path / "js")]
    status = reused_coverage.main([*args, "--out", str(tmp_path / "out" / ".coverage")])
    output = capsys.readouterr().out
    assert status == 1
    assert reused.read_text() == plan
    assert not (tmp_path / "out" / ".coverage").exists()
    errors = [line for line in output.splitlines() if line.startswith("::error::")]
    assert len(errors) == 1
    assert "coverage-3.12-9 from HEAD is unusable (" in errors[0]
    assert "database" in errors[0]


def test_the_check_names_a_truncated_or_tableless_database_and_passes_a_recorded_one(tmp_path):
    good = tmp_path / "good.coverage"
    _record(good, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    assert coverage_check.problem(good) is None
    bad = tmp_path / "bad.coverage"
    _record(bad, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    _truncate(bad)
    assert coverage_check.problem(bad)
    empty = tmp_path / "empty.coverage"
    empty.write_bytes(b"")
    assert "arc" in coverage_check.problem(empty)
    assert coverage_check.problem(tmp_path / "absent.coverage") == "missing"
    assert coverage_check.main([str(good)]) == 0
    assert coverage_check.main([str(good), str(bad)]) == 1


def _read_so_far() -> int:
    lines = Path("/proc/self/io").read_text().splitlines()
    return int(next(line.split(": ", 1)[1] for line in lines if line.startswith("rchar: ")))


@pytest.mark.feature("coverage-check-reads-each-database-in-order")
def test_the_check_reads_each_database_through_before_sqlite_opens_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "shard.coverage"
    _record(database, {f"tests/test_a.py::case_{n}|run": {"hooks/a.py": [(-1, n), (n, -1)]} for n in range(1, 1000)})
    connect = sqlite3.connect
    start = _read_so_far()
    read_before_open: list[int] = []

    def opened(path: str, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if path.startswith(database.resolve().as_uri()):
            read_before_open.append(_read_so_far() - start)
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(coverage_check.sqlite3, "connect", opened)
    assert coverage_check.problem(database) is None
    assert len(read_before_open) == 1
    assert read_before_open[0] >= database.stat().st_size


def test_the_check_names_an_unreadable_database_instead_of_raising(tmp_path: Path) -> None:
    database = tmp_path / "locked.coverage"
    _record(database, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    database.chmod(0)
    if os.access(database, os.R_OK):
        pytest.skip("this user reads a file that has no read permission")
    assert coverage_check.problem(database)
    assert coverage_check.main([str(database)]) == 1


def test_the_unit_job_checks_its_coverage_database_before_uploading_it():
    steps = _steps("unit")
    names = list(steps)
    check = steps["Check the coverage database"]
    assert check["if"] == steps["Upload coverage"]["if"]
    assert "databases=(.coverage)" in check["run"]
    assert "databases+=(reused-coverage/.coverage)" in check["run"]
    assert 'python -m scripts.coverage_check "${databases[@]}"' in check["run"]
    assert names.index("Run tests") < names.index("Check the coverage database") < names.index("Upload coverage")
    kept = steps["Keep the reused tests' dev coverage"]
    assert kept["env"]["ARTIFACT"] == "coverage-${{ matrix.python-version }}-${{ matrix.shard }}"


def test_a_partial_clone_fetches_every_changed_file_old_text_in_one_batch(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    git = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "-C", str(origin), *git, "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(origin), "config", "uploadpack.allowFilter", "true"], check=True)
    subprocess.run(["git", "-C", str(origin), "config", "uploadpack.allowAnySHA1InWant", "true"], check=True)
    names = [f"hooks/m{index}.py" for index in range(3)]
    (origin / "hooks").mkdir()
    for index, name in enumerate(names):
        (origin / name).write_text(f"{OLD}# {index}\n")
    subprocess.run(["git", "-C", str(origin), *git, "add", "."], check=True)
    subprocess.run(["git", "-C", str(origin), *git, "commit", "-qm", "dev"], check=True)
    commit = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    for index, name in enumerate(names):
        (origin / name).write_text(f"{NEW}# {index}\n")
    subprocess.run(["git", "-C", str(origin), *git, "commit", "-qam", "head"], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--filter=blob:none", origin.as_uri(), str(clone)], check=True)
    trace = tmp_path / "trace.json"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))
    moved = reused_coverage.moved_lines(clone, commit, "HEAD")
    assert moved == {name: reused_coverage.line_map(f"{OLD}# 0\n", f"{NEW}# 0\n") for name in names}
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    fetches = [e for e in events if e.get("event") == "child_start" and "fetch" in e.get("argv", [])]
    assert len(fetches) == 1


def test_pull_requests_into_dev_plan_reuse_from_the_protected_dev_grader():
    plan = _steps("collect")["Plan the tests whose inputs did not change"]
    assert "github.event.pull_request.head.repo.full_name == github.repository" in plan["if"]
    assert "'origin/dev'" in plan["env"]["GRADER"]
    outputs = yaml.safe_load(WORKFLOW.read_text())["jobs"]["split"]["outputs"]
    assert outputs["run"] == "${{ steps.plan.outputs.run }}"
    assert outputs["commit"] == "${{ steps.plan.outputs.commit }}"


def test_coverage_shards_ship_the_reused_tests_dev_coverage_to_sonar_and_the_ratchet():
    steps = _steps("unit")
    names = list(steps)
    kept = steps["Keep the reused tests' dev coverage"]
    assert kept["run"].startswith(
        'git worktree add --detach "$RUNNER_TEMP/grader" "$GRADER"\n'
        'cd "$RUNNER_TEMP/grader"\npython -m scripts.reused_coverage --repo'
    )
    assert (
        kept["env"]["GRADER"]
        == "${{ github.event_name == 'pull_request' && 'origin/dev' || github.event.inputs.head || github.sha }}"
    )
    assert '--out "$GITHUB_WORKSPACE/reused-coverage/.coverage"' in kept["run"]
    assert '--captures-out "$GITHUB_WORKSPACE/js-coverage"' in kept["run"]
    assert "github.event_name != 'merge_group'" in kept["if"]
    assert names.index("Download the tests this run reuses") < names.index("Keep the reused tests' dev coverage")
    assert names.index("Keep the reused tests' dev coverage") < names.index("Run tests")
    assert "reused-coverage/" in steps["Upload coverage"]["with"]["path"]
    combine = (ROOT / ".github" / "coverage" / "combine.sh").read_text()
    assert "coverage-3.12-$shard/reused-coverage/.coverage" in combine


def _keep_in_unit(root: Path, grader: dict[str, bytes]) -> subprocess.CompletedProcess[str]:
    """Run the unit job's dev coverage step with a grader whose dev commit also holds these files."""
    workspace, runner = root / "workspace", root / "runner"
    commit = _history(workspace, {"hooks/a.py": OLD.encode(), **grader}, {"hooks/a.py": NEW.encode()})
    (runner / "dev-coverage").mkdir(parents=True)
    _record(runner / "dev-coverage" / ".coverage", {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    (workspace / "reused.json").write_text(json.dumps({"tests": ["tests/test_a.py::one"], "files": []}))
    env = {
        **os.environ,
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(runner),
        "GITHUB_WORKSPACE": str(workspace),
        "GRADER": commit,
        "COMMIT": commit,
    }
    run = _steps("unit")["Keep the reused tests' dev coverage"]["run"]
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", run], cwd=workspace, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.feature("reused-coverage-scripts-module")
def test_the_unit_shards_keep_reused_coverage_with_the_scripts_filter_alone_and_never_the_tests_package(
    tmp_path: Path,
) -> None:
    graded = (ROOT / "scripts" / "reused_coverage.py").read_text().replace("Kept the dev", "The grader kept the dev")
    shipped = {
        f"scripts/{name}": (ROOT / "scripts" / name).read_bytes() for name in ("coverage_check.py", "dep_manifest.py")
    }
    shipped["scripts/__init__.py"] = b""
    shipped["scripts/reused_coverage.py"] = graded.encode()
    shipped["tests.py"] = b"raise ModuleNotFoundError(\"No module named 'tests'\", name='tests')\n"
    kept = _keep_in_unit(tmp_path / "shipped", shipped)
    assert kept.returncode == 0, kept.stderr
    assert "The grader kept the dev coverage of 1 reused tests" in kept.stdout
    carried = tmp_path / "shipped" / "workspace" / "reused-coverage" / ".coverage"
    assert _arcs(carried) == {"hooks/a.py": {(-4, 5), (5, -4)}}
    legacy = {
        "scripts/__init__.py": b"",
        "tests/__init__.py": b"",
        "tests/reused_coverage.py": b"raise SystemExit('the tests package filter ran')\n",
    }
    stderr = _keep_in_unit(tmp_path / "legacy", legacy).stderr
    assert (tmp_path / "legacy" / "runner" / "grader" / "tests" / "reused_coverage.py").is_file()
    assert "the tests package filter ran" not in stderr


def test_a_function_with_repeated_short_lines_keeps_its_own_lines_after_an_earlier_function_changes():
    body = "    if x:\n        return None\n    else:\n        return None\n"
    old = "def a(x):\n" + body + "\n\ndef b(x):\n" + body
    new = "def a(x):\n    y = x\n" + body + "\n\ndef b(x):\n" + body
    lines = reused_coverage.line_map(old, new)
    assert [lines[number] for number in range(8, 13)] == list(range(9, 14))


def test_only_page_captures_of_reused_tests_or_of_no_test_are_kept(tmp_path):
    source, out = tmp_path / "dev", tmp_path / "head"
    (source / "sources").mkdir(parents=True)
    for name in ("kept", "rerun", "outside", "legacy"):
        (source / "sources" / f"{name}.js").write_text(name)
    captures = {
        "capture-browser-1.json": {"result": [{"source": "kept"}], "test": "tests/test_a.py::kept@grp (teardown)"},
        "capture-node-2.json": {"result": [{"source": "rerun"}], "test": "tests/test_a.py::rerun (call)"},
        "capture-browser-3.json": {"result": [{"source": "outside"}], "test": ""},
        "capture-browser-4.json": {"result": [{"source": "legacy"}]},
    }
    for name, recorded in captures.items():
        (source / name).write_text(json.dumps(recorded))
    assert reused_coverage.keep_captures(source, out, {"tests/test_a.py::kept"}) == 3
    assert sorted(path.name for path in out.glob("capture-*.json")) == [
        "capture-browser-1.json",
        "capture-browser-3.json",
        "capture-browser-4.json",
    ]
    assert sorted(path.name for path in (out / "sources").iterdir()) == ["kept.js", "legacy.js", "outside.js"]


def _history(repo: Path, old: dict[str, bytes], new: dict[str, bytes]) -> str:
    """Commit the old files, then the new ones, in a fresh repository and return the first commit."""
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    repo.mkdir(parents=True)
    subprocess.run([*git, "init", "-q"], check=True)
    for files, message in ((old, "dev"), (new, "head")):
        for name, data in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_bytes(data)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", message], check=True)
    first = subprocess.run([*git, "rev-parse", "HEAD~1"], check=True, capture_output=True, text=True)
    return first.stdout.strip()


def _command(tmp_path: Path, coverage: Path, commit: str) -> list[str]:
    """Return the reuse command's arguments for one reused test, every required option given once."""
    reused = tmp_path / "reused.json"
    reused.write_text(json.dumps({"tests": ["tests/test_a.py::one"], "files": []}))
    args = ["--coverage", str(coverage), "--commit", commit, "--reused", str(reused)]
    args += ["--out", str(tmp_path / "out" / ".coverage")]
    return [*args, "--captures", str(tmp_path / "captures"), "--captures-out", str(tmp_path / "js")]


def test_the_check_names_every_table_an_empty_database_lacks(tmp_path: Path) -> None:
    empty = tmp_path / "empty.coverage"
    empty.write_bytes(b"")
    assert coverage_check.problem(empty) == "missing tables arc, context, file, line_bits"


def test_the_check_opens_the_database_read_only_through_its_file_uri(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "shard.coverage"
    _record(database, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    connect = sqlite3.connect
    opened: list[tuple[str, object]] = []

    def recorded(path: str, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        opened.append((path, kwargs.get("uri")))
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(coverage_check.sqlite3, "connect", recorded)
    assert coverage_check.problem(database) is None
    assert opened == [(f"{database.resolve().as_uri()}?mode=ro", True)]


def test_the_check_reads_a_database_without_a_buffering_warning(tmp_path: Path) -> None:
    database = tmp_path / "shard.coverage"
    _record(database, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert coverage_check.problem(database) is None


class _RecordedRead:
    """Wrap an opened file so each read records the size it asked for."""

    def __init__(self, handle: Any, sizes: list[object]) -> None:
        self.handle = handle
        self.sizes = sizes

    def __enter__(self) -> "_RecordedRead":
        return self

    def __exit__(self, *raised: object) -> None:
        self.handle.close()

    def read(self, size: object) -> bytes:
        self.sizes.append(size)
        return self.handle.read(size)


def test_the_check_reads_through_unbuffered_in_one_mebibyte_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "shard.coverage"
    _record(database, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    opened = Path.open
    modes: list[tuple[tuple[object, ...], dict[str, object]]] = []
    sizes: list[object] = []

    def recording(self: Path, *args: Any, **kwargs: Any) -> _RecordedRead:
        modes.append((args, kwargs))
        return _RecordedRead(opened(self, *args, **kwargs), sizes)

    monkeypatch.setattr(Path, "open", recording)
    assert coverage_check.problem(database) is None
    assert modes == [(("rb",), {"buffering": 0})]
    assert sizes and set(sizes) == {1 << 20}


def test_the_check_command_reads_its_databases_from_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    absent = tmp_path / "absent.coverage"
    monkeypatch.setattr(sys, "argv", ["coverage_check", str(absent)])
    assert coverage_check.main() == 1
    assert capsys.readouterr().out == f"::error::The coverage database {absent} is unusable: missing\n"


@pytest.mark.parametrize("option", ["--coverage", "--commit", "--reused", "--out", "--captures", "--captures-out"])
def test_the_command_refuses_a_run_without_a_required_option(tmp_path: Path, option: str) -> None:
    args = _command(tmp_path, tmp_path / "dev.coverage", "HEAD")
    at = args.index(option)
    with pytest.raises(SystemExit) as refused:
        reused_coverage.main(args[:at] + args[at + 2 :])
    assert refused.value.code == 2


def test_the_command_help_describes_each_input(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        reused_coverage.main(["--help"])
    shown = f" {' '.join(capsys.readouterr().out.split())} "
    for described in (
        "the dev shard's coverage data file",
        "the dev commit the coverage was measured on",
        "the tests this run deselected",
        "the dev shard's page capture folder",
    ):
        assert f" {described} " in shown


def test_the_command_keeps_reused_page_captures_and_reports_what_it_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    coverage = tmp_path / "dev.coverage"
    _record(coverage, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    (tmp_path / "captures" / "sources").mkdir(parents=True)
    (tmp_path / "captures" / "sources" / "page.js").write_text("page")
    capture = {"result": [{"source": "page"}], "test": "tests/test_a.py::one (call)"}
    (tmp_path / "captures" / "capture-browser-1.json").write_text(json.dumps(capture))
    repos: list[object] = []

    def moved_lines(repo: object, commit: str, head: str) -> dict[str, dict[int, int] | None]:
        repos.append(repo)
        return {}

    monkeypatch.setattr(reused_coverage, "moved_lines", moved_lines)
    commit = "a" * 40
    assert reused_coverage.main([*_command(tmp_path, coverage, commit), "--repo", str(tmp_path)]) == 0
    assert repos == [tmp_path]
    assert sorted(path.name for path in (tmp_path / "js").iterdir()) == ["capture-browser-1.json", "sources"]
    assert capsys.readouterr().out == (
        f"Kept the dev coverage of 1 reused tests and 1 page captures from {commit}; 0 changed files remapped\n"
    )


def test_the_command_reads_the_working_directory_when_no_repository_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    commit = _history(repo, {"hooks/a.py": OLD.encode()}, {"hooks/a.py": NEW.encode()})
    coverage = tmp_path / "dev.coverage"
    _record(coverage, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    monkeypatch.chdir(repo)
    assert reused_coverage.main(_command(tmp_path, coverage, commit)) == 0
    assert _arcs(tmp_path / "out" / ".coverage") == {"hooks/a.py": {(-4, 5), (5, -4)}}


def test_an_unusable_dev_coverage_without_an_artifact_name_is_named_by_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ARTIFACT", raising=False)
    coverage = tmp_path / "dev.coverage"
    assert reused_coverage.main(_command(tmp_path, coverage, "HEAD")) == 1
    assert capsys.readouterr().out == f"::error::The dev coverage {coverage} from HEAD is unusable (missing)\n"


def test_kept_coverage_lands_in_a_folder_created_with_its_parents(tmp_path: Path) -> None:
    source = tmp_path / "dev.coverage"
    _record(source, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    out = tmp_path / "carry" / "shard" / ".coverage"
    assert reused_coverage.keep(source, out, {"tests/test_a.py::one"}, {}) == 1
    assert _arcs(out) == {"hooks/a.py": {(-1, 2), (2, -1)}}


def test_a_test_id_holding_the_context_separator_keeps_its_arcs(tmp_path: Path) -> None:
    source = tmp_path / "dev.coverage"
    _record(source, {"tests/test_a.py::test_p[a|b]|run": {"hooks/a.py": [(-1, 2), (2, -1)]}})
    out = tmp_path / "out.coverage"
    assert reused_coverage.keep(source, out, {"tests/test_a.py::test_p[a|b]"}, {}) == 1
    assert _arcs(out) == {"hooks/a.py": {(-1, 2), (2, -1)}}


def test_every_changed_file_is_remapped_after_one_the_coverage_lacks_and_one_deleted(tmp_path: Path) -> None:
    source = tmp_path / "dev.coverage"
    _record(source, {"tests/test_a.py::one|run": {"hooks/gone.py": [(-1, 1)], "hooks/a.py": [(-1, 2), (2, -1)]}})
    out = tmp_path / "out.coverage"
    moved: dict[str, dict[int, int] | None] = {
        "hooks/absent.py": {},
        "hooks/gone.py": None,
        "hooks/a.py": reused_coverage.line_map(OLD, NEW),
    }
    assert reused_coverage.keep(source, out, {"tests/test_a.py::one"}, moved) == 1
    assert _arcs(out) == {"hooks/a.py": {(-4, 5), (5, -4)}}


def test_an_arc_with_one_end_on_a_changed_line_is_dropped(tmp_path: Path) -> None:
    source = tmp_path / "dev.coverage"
    _record(source, {"tests/test_a.py::one|run": {"hooks/a.py": [(-1, 1), (5, 6)]}})
    out = tmp_path / "out.coverage"
    moved: dict[str, dict[int, int] | None] = {"hooks/a.py": reused_coverage.line_map(OLD, NEW)}
    assert reused_coverage.keep(source, out, {"tests/test_a.py::one"}, moved) == 1
    assert _arcs(out) == {"hooks/a.py": {(-4, 4)}}


def test_a_capture_names_its_test_before_the_last_parenthesised_phase(tmp_path: Path) -> None:
    source, out = tmp_path / "dev", tmp_path / "head"
    (source / "sources").mkdir(parents=True)
    captures = {
        "capture-0.json": ("rerun", "tests/test_a.py::rerun (call)"),
        "capture-1.json": ("nested", "tests/test_a.py::kept[x (y] (call)"),
        "capture-2.json": ("spaced", "tests/test_a.py::spaced (set up)"),
    }
    for name, (page, test) in captures.items():
        (source / "sources" / f"{page}.js").write_text(page)
        (source / name).write_text(json.dumps({"result": [{"source": page}], "test": test}))
    kept = {"tests/test_a.py::kept[x (y]", "tests/test_a.py::spaced"}
    assert reused_coverage.keep_captures(source, out, kept) == 2
    assert sorted(path.name for path in out.glob("capture-*.json")) == ["capture-1.json", "capture-2.json"]


def test_captures_are_decoded_as_utf8_whatever_the_locale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, out = tmp_path / "dev", tmp_path / "head"
    (source / "sources").mkdir(parents=True)
    (source / "sources" / "page.js").write_text("page")
    capture = {"result": [{"source": "page"}], "test": "tests/test_a.py::kept (call)"}
    (source / "capture-1.json").write_text(json.dumps(capture))
    read = Path.read_text
    encodings: list[object] = []

    def recorded(self: Path, *args: Any, **kwargs: Any) -> str:
        encodings.append(kwargs.get("encoding", args[0] if args else None))
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", recorded)
    assert reused_coverage.keep_captures(source, out, {"tests/test_a.py::kept"}) == 1
    assert encodings == ["utf-8"]


def test_a_run_of_one_repeated_line_past_the_autojunk_size_still_maps_line_for_line() -> None:
    run = "\n".join(["pass"] * 250)
    lines = reused_coverage.line_map(f"old = 1\n{run}\nend = 1\n", f"new = 1\n{run}\nstop = 1\n")
    assert [lines.get(number) for number in range(2, 252)] == list(range(2, 252))


def test_changed_files_are_read_with_the_exact_path_and_bytes_git_records(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    raw = b"value = '\xff'\n"
    old = {" lead.py": OLD.encode(), "bytes.py": raw}
    commit = _history(repo, old, {" lead.py": NEW.encode(), "bytes.py": raw + b"other = 1\n"})
    text = raw.decode("utf-8", "replace")
    assert reused_coverage.moved_lines(repo, commit, "HEAD") == {
        " lead.py": reused_coverage.line_map(OLD, NEW),
        "bytes.py": reused_coverage.line_map(text, f"{text}other = 1\n"),
    }


def test_changed_files_fail_loudly_when_git_cannot_diff_the_commits(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _history(repo, {"a.py": b"a = 1\n"}, {"a.py": b"a = 2\n"})
    with pytest.raises(subprocess.CalledProcessError):
        reused_coverage.moved_lines(repo, "0" * 40, "HEAD")
