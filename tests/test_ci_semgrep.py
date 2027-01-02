import importlib
import inspect
import json
import os
import re
import shlex
import subprocess
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, get_args, get_origin

import pytest
import yaml

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[1]


def _semgrep():
    return yaml.safe_load((_ROOT / ".github/workflows/semgrep.yml").read_text())


def _jobs():
    return _semgrep()["jobs"]


def _workflow(name):
    return yaml.safe_load((_ROOT / ".github/workflows" / name).read_text())


def test_wrapper_runs_the_inline_scan_feature_tests_and_chart_guard():
    assert set(_jobs()) == {"scan", "scan-again", "gates", "gates-again", "feature-tests", "charts"}


def test_scan_runs_inline_without_private_organization_workflow_calls():
    assert "uses" not in _jobs()["scan"]
    for workflow in (_ROOT / ".github/workflows").glob("*.yml"):
        document = yaml.safe_load(workflow.read_text())
        assert all(
            not job.get("uses", "").lower().startswith("the-cloud-clockwork/.github/")
            for job in document["jobs"].values()
        )


def test_scan_keeps_the_reusable_workflow_steps() -> None:
    steps = _jobs()["scan"]["steps"]
    assert steps[0] == {
        "uses": "actions/checkout@v4",
        "env": {"GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "60"},
        "with": {
            "ref": "${{ github.event.inputs.head || github.sha }}",
            "fetch-depth": 2147483647,
            "filter": "blob:none",
        },
    }
    assert _jobs()["gates"]["steps"][0] == _jobs()["charts"]["steps"][0] == steps[0]
    assert steps[2] == {"name": "Set up Python", "uses": "actions/setup-python@v5", "with": {"python-version": "3.12"}}
    assert [step.get("name") for step in steps[3:]] == [
        "Install Semgrep",
        "Install PyYAML",
        "Check out the protected grader",
        "Resolve the merge base of the head and the base",
        "Scan own rules and new findings in parallel",
    ]
    assert steps[3]["env"] == {"SEMGREP_VERSION": "1.177.0"}
    assert steps[4] == {
        "name": "Install PyYAML",
        "run": "python -m pip install --constraint .github/ci-tools/semgrep.lock pyyaml==6.0.2",
    }
    assert _jobs()["scan"]["timeout-minutes"] == 14


SLOWEST_STEPS_BEFORE_THE_SCAN_SECONDS = 261

GATE_STEPS = [
    "Shared Thread and outage scans run concurrently",
    "Retain every shared Thread patch identity",
    "Ledger load CPU budgets grade the executable gate",
    "Ledger load CPU source guard detects faults and accepts separate processes",
    "New test waits keep a bound of ten seconds or more",
    "Rule exceptions only shrink",
]


@pytest.mark.feature("semgrep-scan-timeout-covers-setup")
def test_the_gates_before_the_scan_run_in_their_own_job_beside_the_scan() -> None:
    """Over 45 measured scan jobs from job start to the scan step, the slowest Shared Thread patches step took 161 s,
    the slowest outage rules step 132 s and the slowest rest of that span 45 s, runner setup, checkout, installs and
    the other gates included, so the gates job, which now holds that whole span, must allow their 338 s sum.
    """
    jobs = _jobs()
    scan, gates = jobs["scan"], jobs["gates"]
    assert gates["steps"][:6] == scan["steps"][:6]
    assert [step.get("name") for step in gates["steps"][6:]] == GATE_STEPS
    assert "needs" not in gates and "needs" not in scan
    assert {key: gates[key] for key in ("runs-on", "env")} == {key: scan[key] for key in ("runs-on", "env")}
    assert gates["timeout-minutes"] * 60 >= 161 + 132 + 45


@pytest.mark.feature("lab-semgrep-steps-without-network")
@pytest.mark.parametrize(
    ("missing", "installs"),
    [("0", []), ("1", ["-m pip install --constraint .github/test-requirements.lock pytest==9.1.1"])],
    ids=["present", "missing"],
)
def test_the_source_guard_step_installs_pytest_only_where_it_is_missing(
    tmp_path: Path, missing: str, installs: list[str]
) -> None:
    name = "Ledger load CPU source guard detects faults and accepts separate processes"
    step = next(step for step in _jobs()["gates"]["steps"] if step.get("name") == name)
    stub = tmp_path / "python"
    stub.write_text('#!/usr/bin/env bash\necho "$*" >> "$STUBS/calls"\n[[ "$1" != -c ]] || exit "$MISSING"\n')
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STUBS": str(tmp_path), "MISSING": missing}

    done = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=env, capture_output=True, text=True)

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "calls").read_text().splitlines() == [
        "-c import pytest",
        *installs,
        "-m pytest -q --confcutdir=tests/ledger_load tests/ledger_load/source_guard_probe.py",
    ]


PARALLEL = "Scan own rules and new findings in parallel"
WORKER = _ROOT / ".github/scripts/semgrep-parallel.sh"


def _mode(name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}$", WORKER.read_text(), re.DOTALL | re.MULTILINE)
    assert found is not None, name
    return found.group(1)


def _run_text(step: dict[str, Any]) -> str:
    run = str(step.get("run", ""))
    for worker in (WORKER, _ROOT / ".github/scripts/semgrep-guarded.sh"):
        if worker.relative_to(_ROOT).as_posix() in run:
            return f"{run}\n{worker.read_text()}"
    return run


@pytest.mark.feature("semgrep-strict-workers-concurrent")
def test_the_scan_job_runs_both_strict_scans_through_one_bounded_coordinator_step() -> None:
    scan = _jobs()["scan"]
    coordinator = scan["steps"][-1]
    assert coordinator["name"] == PARALLEL
    assert coordinator["run"] == "exec bash .github/scripts/semgrep-parallel.sh parallel"
    assert coordinator["timeout-minutes"] == 9 < scan["timeout-minutes"]
    assert {name: coordinator["env"][name] for name in ("RULES", "TIMEOUT", "WORKER_SECONDS", "WORKER_GRACE")} == {
        "RULES": ".semgrep",
        "TIMEOUT": "30",
        "WORKER_SECONDS": "480",
        "WORKER_GRACE": "5",
    }
    parallel = _mode("parallel")
    assert parallel.index("start own") < parallel.index("start baseline") < parallel.index("wait -n")


@pytest.mark.feature("semgrep-strict-workers-concurrent")
def test_each_strict_scan_runs_on_a_runner_of_its_own_and_neither_cancels_the_other() -> None:
    """At 11:15 UTC on 25 December both scans shared four CPUs of a slow runner in run 51772223465: the own rules
    took 294.6 s and the scan for new findings reached its 300 s limit without a finding."""
    scan = _jobs()["scan"]
    assert scan["strategy"] == {"fail-fast": False, "matrix": {"scan": ["own", "baseline"]}}
    assert scan["steps"][-1]["env"]["MODES"] == "${{ matrix.scan }}"


@pytest.mark.feature("semgrep-scan-timeout-covers-setup")
def test_the_scan_job_timeout_covers_the_measured_setup_and_the_scan_step_bound() -> None:
    """The slowest measured time from job start to the scan step was 261 s, in run 48958376722.

    Runs 48964394963 (259 s), 48963668763 (240 s) and 48961243592 (191 s, job 150600255877) were cancelled by the
    five minute job limit while their scan step was still inside its own bound.
    """
    scan = _jobs()["scan"]
    coordinator = scan["steps"][-1]
    assert scan["timeout-minutes"] * 60 >= SLOWEST_STEPS_BEFORE_THE_SCAN_SECONDS + coordinator["timeout-minutes"] * 60


def test_scan_grades_new_findings_against_the_caller_base():
    document = _semgrep()
    base = document[True]["workflow_call"]["inputs"]["base"]
    assert base["type"] == "string"
    assert base["required"] is True
    baseline = _jobs()["scan"]["steps"][-2]
    assert baseline["id"] == "baseline"
    assert baseline["env"] == {"BASE": "${{ inputs.base }}"}
    assert 'git merge-base "$BASE" HEAD' in baseline["run"]
    scan = _jobs()["scan"]["steps"][-1]
    assert scan["env"]["BASE"] == "${{ steps.baseline.outputs.sha }}"
    assert '--baseline-commit "$BASE"' in _mode("baseline")


def test_scan_runs_the_registry_packs_and_the_outage_rules():
    assert set(_jobs()["scan"]["steps"][-1]["env"]["CONFIGS"].split()) == {
        "p/ci",
        "p/secrets",
        "p/python",
        ".semgrep-incidents",
    }


def test_outage_rules_reach_the_base_graded_scan_and_the_fixture_step() -> None:
    assert ".semgrep-incidents" in _jobs()["scan"]["steps"][-1]["env"]["CONFIGS"].split()
    assert any(_ROOT.glob(".semgrep-incidents/*.yml"))
    runs = [step.get("run") for step in _jobs()["feature-tests"]["steps"]]
    fixture_run = next(run for run in runs if run and "cp -r .semgrep-incidents" in run)
    assert 'copy="$(mktemp -d -p "$RUNNER_TEMP")"' in fixture_run
    assert 'cp -r .semgrep-incidents "$copy/rules"' in fixture_run
    assert ': > "$copy/.semgrepignore"' in fixture_run
    assert 'cd "$copy"' in fixture_run
    assert "semgrep test --json --strict rules > report.json || code=$?" in fixture_run
    assert ".semgrep-incidents/" in (_ROOT / ".semgrepignore").read_text().splitlines()


OUTAGE_RULES = "Outage rules fire on their planted faults and pass their clean cases"
OUTAGE_STUB = '#!/usr/bin/env bash\necho "$*" >> "$STUBS/calls"\ncat "$STUBS/report.json"\nexit "$SEMGREP_EXIT"\n'
OUTAGE_FILES = {
    "alpha.yml": "rules:\n  - id: alpha\n    languages: [python]\n    severity: ERROR\n    message: m\n    pattern: alpha()\n",
    "alpha.py": "# ruleid: alpha\nalpha()\n",
    "beta.yml": "rules:\n  - id: beta\n    languages: [python]\n    severity: ERROR\n    message: m\n    pattern: beta()\n",
    "beta.py": "# ruleid: beta\nbeta()\n",
}


def _outage_report(
    passed: tuple[str, ...] = ("alpha", "beta"),
    failed: tuple[str, ...] = (),
    missing: tuple[str, ...] = (),
    errors: tuple[str, ...] = (),
) -> dict[str, Any]:
    results = {
        f"rules/{rule}.yml": {"checks": {rule: {"passed": rule in passed, "matches": {}, "errors": []}}}
        for rule in (*passed, *failed)
    }
    return {
        "results": results,
        "fixtest_results": {},
        "config_missing_tests": [f"rules/{rule}.yml" for rule in missing],
        "config_missing_fixtests": [],
        "config_with_errors": [{"path": f"rules/{rule}.yml"} for rule in errors],
    }


def _run_outage_rules(
    tmp_path: Path, report: dict[str, Any], semgrep_exit: int = 0, files: dict[str, str] | None = None
) -> tuple[int, str, list[str]]:
    step = next(step for step in _jobs()["feature-tests"]["steps"] if step.get("name") == OUTAGE_RULES)
    incidents = tmp_path / "repo" / ".semgrep-incidents"
    incidents.mkdir(parents=True)
    for name, text in (OUTAGE_FILES if files is None else files).items():
        (incidents / name).parent.mkdir(parents=True, exist_ok=True)
        (incidents / name).write_text(text)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "semgrep").write_text(OUTAGE_STUB)
    (bin_dir / "semgrep").chmod(0o755)
    (tmp_path / "report.json").write_text(json.dumps(report))
    (tmp_path / "runner").mkdir()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "STUBS": str(tmp_path),
        "SEMGREP_EXIT": str(semgrep_exit),
    }
    done = subprocess.run(
        ["bash", "-e", "-c", step["run"]], cwd=tmp_path / "repo", env=env, capture_output=True, text=True
    )
    calls = tmp_path / "calls"
    return done.returncode, done.stdout + done.stderr, calls.read_text().splitlines() if calls.exists() else []


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_fails_when_a_rule_file_gets_no_test_result(tmp_path: Path) -> None:
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(passed=("alpha",), missing=("beta",)))
    assert code != 0, output
    assert "rules/beta.yml" in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_fails_when_a_rule_test_fails_under_a_zero_exit(tmp_path: Path) -> None:
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(passed=("alpha",), failed=("beta",)))
    assert code != 0, output
    assert "beta" in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_fails_when_a_rule_file_errors(tmp_path: Path) -> None:
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(errors=("beta",)))
    assert code != 0, output
    assert 'config_with_errors: {"path": "rules/beta.yml"}' in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_fails_on_a_fixture_that_pairs_with_no_rule(tmp_path: Path) -> None:
    files = {**OUTAGE_FILES, "alpha-clean.py": "# ok: alpha\nbeta()\n", "tests/beta.py": "# ruleid: beta\nbeta()\n"}
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(), files=files)
    assert code != 0, output
    assert "rules/alpha-clean.py" in output
    assert "rules/tests/beta.py" in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_fails_when_semgrep_fails(tmp_path: Path) -> None:
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(), semgrep_exit=1)
    assert code != 0, output
    assert "semgrep exited 1" in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_names_a_rule_file_it_cannot_read(tmp_path: Path) -> None:
    files = {**OUTAGE_FILES, "gamma.yml": "rules: [\n", "gamma.py": "gamma()\n"}
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(), files=files)
    assert code != 0, output
    assert "rules/gamma.yml: declares no readable rule ids" in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_fails_when_the_rule_folder_declares_no_rule(tmp_path: Path) -> None:
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(passed=()), files={})
    assert code != 0, output
    assert "rules: no outage rule ids to grade" in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_fails_on_a_dotted_rule_name_semgrep_cannot_pair(tmp_path: Path) -> None:
    files = {
        **OUTAGE_FILES,
        "gamma.v2.yml": OUTAGE_FILES["alpha.yml"].replace("alpha", "gamma"),
        "gamma.v2.py": "# ruleid: gamma\ngamma()\n",
    }
    code, output, _ = _run_outage_rules(tmp_path, _outage_report(missing=("gamma.v2",)), files=files)
    assert code != 0, output
    assert "rules/gamma.v2.yml: gamma has no test result" in output
    assert "rules/gamma.v2.py: pairs with no rule file" in output


@pytest.mark.feature("semgrep-outage-rule-tests-guarded")
def test_the_outage_step_passes_and_counts_when_every_rule_test_passes(tmp_path: Path) -> None:
    code, output, calls = _run_outage_rules(tmp_path, _outage_report())
    assert code == 0, output
    assert "2/2 outage rule tests passed in 2 rule files" in output
    assert calls == ["test --json --strict rules"]


SCAN_STUB = '#!/usr/bin/env bash\necho "$*" >> "$STUBS/calls"\nexit "$SCAN_EXIT"\n'


def _test_rules_step() -> dict[str, Any]:
    step = next(
        step
        for step in _jobs()["gates"]["steps"]
        if step.get("name") == "Shared Thread and outage scans run concurrently"
    )
    return {**step, "run": "exec bash .github/scripts/semgrep-guarded.sh outage"}


def _run_test_rules(tmp_path: Path, graded: bool, scan_exit: int = 0) -> tuple[int, list[str]]:
    step = _test_rules_step()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "semgrep").write_text(SCAN_STUB)
    (bin_dir / "semgrep").chmod(0o755)
    if graded:
        for rule in step["env"]["RULES"].split():
            (tmp_path / "grader" / rule).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / "grader" / rule).write_text("rules: []\n")
    env = {
        **os.environ,
        **step["env"],
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "STUBS": str(tmp_path),
        "SCAN_EXIT": str(scan_exit),
    }
    done = subprocess.run(["bash", "-euo", "pipefail", "-c", step["run"]], env=env, capture_output=True, text=True)
    calls = tmp_path / "calls"
    return done.returncode, calls.read_text().splitlines() if calls.exists() else []


@pytest.mark.feature("captured-log-lines-name-their-logger")
def test_outage_rules_for_tests_scan_every_test_file_with_the_head_and_the_grader_copy(tmp_path: Path) -> None:
    rules = _test_rules_step()["env"]["RULES"].split()
    assert rules == [
        ".semgrep-incidents/ledger-client-swapped-for-a-function.yml",
        ".semgrep-incidents/parametrize-id-carries-interpreter-path.yml",
        ".semgrep-incidents/fake-server-close-read-ignores-reset.yml",
        ".semgrep-incidents/chart-grader-copy-keeps-source-modes.yml",
        ".semgrep-incidents/test-clock-read-at-load.yml",
        ".semgrep-incidents/captured-log-lines-name-their-logger.yml",
        ".semgrep-incidents/test-declared-wait-under-a-third-of-a-second.yml",
        ".semgrep-incidents/test-server-close-leaves-request-threads.yml",
        ".semgrep-incidents/package-copy-takes-the-python-cache.yml",
        ".semgrep-incidents/module-constant-assigned-twice.yml",
        ".semgrep-incidents/terminal-size-stub-refuses-fallback.yml",
        ".semgrep-incidents/supervision-clock-replaced-process-wide.yml",
        ".semgrep-incidents/test-port-let-go-before-use.yml",
    ]
    configs = " ".join(f"--config {rule} --config {tmp_path}/grader/{rule}" for rule in rules)
    assert _run_test_rules(tmp_path, graded=True) == (
        0,
        [f"scan --error --strict --timeout 30 --metrics off --x-ignore-semgrepignore-files {configs} tests"],
    )


@pytest.mark.feature("semgrep-guarded-scans-concurrent")
def test_outage_rules_load_an_identical_pair_once_from_the_grader_and_a_changed_pair_twice(tmp_path: Path) -> None:
    """Run 52349110441 scanned 4498 files with 11 rules in 56 s loaded once and in 110 s and 91 s loaded twice."""
    changed, *same = _test_rules_step()["env"]["RULES"].split()
    for rule in same:
        copy = tmp_path / "grader" / rule
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes((_ROOT / rule).read_bytes())
    (tmp_path / "grader" / changed).write_bytes((_ROOT / changed).read_bytes() + b"\n")
    configs = " ".join(f"--config {rule}" for rule in (changed, *(f"{tmp_path}/grader/{r}" for r in (changed, *same))))
    assert _run_test_rules(tmp_path, graded=False) == (
        0,
        [f"scan --error --strict --timeout 30 --metrics off --x-ignore-semgrepignore-files {configs} tests"],
    )


def test_outage_rules_for_tests_grade_with_the_head_copy_on_a_base_without_the_rule(tmp_path: Path) -> None:
    configs = " ".join(f"--config {rule}" for rule in _test_rules_step()["env"]["RULES"].split())
    assert _run_test_rules(tmp_path, graded=False) == (
        0,
        [f"scan --error --strict --timeout 30 --metrics off --x-ignore-semgrepignore-files {configs} tests"],
    )


def test_outage_rules_for_tests_fail_the_step_on_a_finding(tmp_path: Path) -> None:
    assert _run_test_rules(tmp_path, graded=True, scan_exit=1)[0] == 1


def test_every_semgrep_scan_passes_an_explicit_timeout() -> None:
    scans = [
        (shlex.split(line, comments=True), step.get("env", {}))
        for job in _jobs().values()
        for step in job["steps"]
        for line in _run_text(step).splitlines()
        if line.split()[:2] == ["semgrep", "scan"]
    ]
    assert "tests" in [words[-1] for words, _ in scans]
    for words, env in scans:
        assert "--timeout" in words[:-1], words
        value = words[words.index("--timeout") + 1]
        assert str(env.get(value.removeprefix("$"), value)).isdigit(), words


@pytest.mark.feature("captured-log-lines-name-their-logger")
def test_each_outage_rule_for_tests_reaches_the_tests_and_its_fixture() -> None:
    for name in _test_rules_step()["env"]["RULES"].split():
        path = _ROOT / name
        (rule,) = yaml.safe_load(path.read_text())["rules"]
        fixture = path.with_suffix(".py")
        assert rule["id"] == path.stem
        everywhere = rule["id"] == "module-constant-assigned-twice"
        assert rule["paths"]["include"] == (["*.py"] if everywhere else ["/tests/", fixture.name])
        text = fixture.read_text()
        assert f"# ruleid: {rule['id']}" in text
        assert f"# ok: {rule['id']}" in text
    assert "tests/" in (_ROOT / ".semgrepignore").read_text().splitlines()


@pytest.mark.feature("module-constant-assigned-twice-refused")
def test_the_constant_rule_reaches_every_python_file_and_every_test_file() -> None:
    name = ".semgrep-incidents/module-constant-assigned-twice.yml"
    assert name in _test_rules_step()["env"]["RULES"].split()
    (rule,) = yaml.safe_load((_ROOT / name).read_text())["rules"]
    assert rule["paths"] == {"include": ["*.py"]}


@pytest.mark.feature("short-declared-test-wait-refused")
def test_the_declared_wait_rule_reaches_every_test_file_with_a_bound_of_a_third_of_a_second() -> None:
    name = ".semgrep-incidents/test-declared-wait-under-a-third-of-a-second.yml"
    assert name in _test_rules_step()["env"]["RULES"].split()
    (rule,) = yaml.safe_load((_ROOT / name).read_text())["rules"]
    bounds = [
        entry["metavariable-comparison"]["comparison"]
        for shape in rule["patterns"][0]["pattern-either"]
        for entry in shape["patterns"]
        if "metavariable-comparison" in entry
    ]
    assert bounds == [
        "$UNTIL - $AT > 0 and $UNTIL - $AT < 334",
        "$UNTIL > 0 and $UNTIL < 334",
        "$LIFE > 0 and $LIFE < 334",
    ]


def _product_makers_of_threaded_servers() -> list[str]:
    made = []
    for path in (_ROOT / "scripts").rglob("*.py"):
        if not re.search(r"\) -> .*\bThreadingHTTPServer\b", path.read_text()):
            continue
        module = importlib.import_module(".".join(path.relative_to(_ROOT).with_suffix("").parts))
        for name, function in inspect.getmembers(module, inspect.isfunction):
            returned = function.__annotations__.get("return")
            kinds = get_args(returned) if get_origin(returned) is tuple else (returned,)
            if function.__module__ == module.__name__ and not name.startswith("_") and ThreadingHTTPServer in kinds:
                made.append(f"{module.__name__}.{name}")
    return sorted(made)


@pytest.mark.feature("test-server-close-waits-for-requests")
def test_the_joined_server_rule_reaches_every_test_file_and_names_functions_that_make_such_a_server() -> None:
    name = ".semgrep-incidents/test-server-close-leaves-request-threads.yml"
    assert name in _test_rules_step()["env"]["RULES"].split()
    (rule,) = yaml.safe_load((_ROOT / name).read_text())["rules"]
    makers = [
        entry["pattern"].removesuffix("(...)") for entry in rule["pattern-either"][0]["patterns"][0]["pattern-either"]
    ]
    assert makers == ["http.server.ThreadingHTTPServer", *_product_makers_of_threaded_servers()]


@pytest.mark.feature("test-package-copy-leaves-the-cache")
def test_the_package_copy_rule_reaches_every_test_file_and_names_the_folders_that_hold_python() -> None:
    name = ".semgrep-incidents/package-copy-takes-the-python-cache.yml"
    assert name in _test_rules_step()["env"]["RULES"].split()
    (rule,) = yaml.safe_load((_ROOT / name).read_text())["rules"]
    (named,) = [entry["metavariable-regex"] for entry in rule["patterns"] if "metavariable-regex" in entry]
    source = re.compile(named["regex"])
    held = (
        "PACKAGE",
        "SKILLS_DIR",
        'repo_root / "hooks"',
        "sidecar.PACKAGE",
        "install.PACKAGE_FEATURES_DIR",
        'install.PROFILES_DIR / "_base"',
        'ROLES / "expert"',
        "SKILL",
        'ROOT / ".github/coverage"',
        'root / "scripts"',
        "REPO / folder",
        "root / words[1]",
    )
    left = (
        "FIXTURES",
        'ROOT / ".github/workflows"',
        "ROOT / images.SOURCE",
        'work / "tests"',
        "tree",
        "page_words.PAGE",
    )
    assert [text for text in (*held, *left) if source.match(text)] == [*held]


@pytest.mark.feature("terminal-size-stub-takes-the-fallback")
def test_the_terminal_size_rule_reaches_every_test_file() -> None:
    name = ".semgrep-incidents/terminal-size-stub-refuses-fallback.yml"
    assert name in _test_rules_step()["env"]["RULES"].split()


@pytest.mark.feature("supervision-clock-played-in-its-module")
def test_the_supervision_clock_rule_reaches_every_test_file() -> None:
    name = ".semgrep-incidents/supervision-clock-replaced-process-wide.yml"
    assert name in _test_rules_step()["env"]["RULES"].split()
    workflow = yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text())
    step = next(step for step in workflow["jobs"]["branch-own-rules"]["steps"] if "TEST_RULES" in step.get("env", {}))
    assert name in step["env"]["TEST_RULES"].split()


@pytest.mark.feature("test-port-held-until-its-server-binds")
def test_the_held_port_rule_reaches_every_test_file() -> None:
    name = ".semgrep-incidents/test-port-let-go-before-use.yml"
    assert name in _test_rules_step()["env"]["RULES"].split()
    workflow = yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text())
    step = next(step for step in workflow["jobs"]["branch-own-rules"]["steps"] if "TEST_RULES" in step.get("env", {}))
    assert name in step["env"]["TEST_RULES"].split()


WAIT_BOUNDS = "New test waits keep a bound of ten seconds or more"
WAIT_SCAN = "scan --error --strict --timeout 30 --metrics off --x-ignore-semgrepignore-files"


def _wait_bounds_step() -> dict[str, Any]:
    return next(step for step in _jobs()["gates"]["steps"] if step.get("name") == WAIT_BOUNDS)


def _run_wait_bounds(
    tmp_path: Path, graded: bool, scan_exit: int = 0, base: str | None = None
) -> tuple[int, list[str], str]:
    step = _wait_bounds_step()
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    merge_base = _commit(repo, {"tests/test_kept.py": "def test_kept() -> None:\n    assert True\n"}, "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, {"tests/test_new.py": "def test_new() -> None:\n    assert True\n"}, "head")
    _git(repo, "checkout", "-q", "dev")
    moved = _commit(repo, {"tests/test_later.py": "def test_later() -> None:\n    assert True\n"}, "dev")
    _git(repo, "checkout", "-q", "pr")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "semgrep").write_text(SCAN_STUB)
    (tools / "semgrep").chmod(0o755)
    runner = tmp_path / "runner"
    rule = step["env"]["RULE"]
    if graded:
        (runner / "grader" / rule).parent.mkdir(parents=True)
        (runner / "grader" / rule).write_text("rules: []\n")
    env = {
        **os.environ,
        **step["env"],
        "BASE": base or moved,
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "RUNNER_TEMP": str(runner),
        "STUBS": str(tmp_path),
        "SCAN_EXIT": str(scan_exit),
    }
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    calls = tmp_path / "calls"
    return done.returncode, calls.read_text().splitlines() if calls.exists() else [], merge_base


@pytest.mark.feature("test-wait-bound-ratchet")
def test_new_test_waits_scan_the_tests_against_the_merge_base_with_the_head_and_the_grader_rule(
    tmp_path: Path,
) -> None:
    rule = _wait_bounds_step()["env"]["RULE"]
    code, calls, merge_base = _run_wait_bounds(tmp_path, graded=True)
    configs = f"--config {rule} --config {tmp_path}/runner/grader/{rule}"
    assert (code, calls) == (0, [f"{WAIT_SCAN} {configs} --baseline-commit {merge_base} tests"])


@pytest.mark.feature("test-wait-bound-ratchet")
def test_new_test_waits_grade_with_the_head_rule_on_a_base_without_it(tmp_path: Path) -> None:
    rule = _wait_bounds_step()["env"]["RULE"]
    code, calls, merge_base = _run_wait_bounds(tmp_path, graded=False)
    assert (code, calls) == (0, [f"{WAIT_SCAN} --config {rule} --baseline-commit {merge_base} tests"])


@pytest.mark.feature("test-wait-bound-ratchet")
def test_a_scan_finding_fails_the_new_test_waits_step(tmp_path: Path) -> None:
    assert _run_wait_bounds(tmp_path, graded=True, scan_exit=1)[0] == 1


@pytest.mark.feature("test-wait-bound-ratchet")
def test_new_test_waits_fail_without_scanning_when_the_base_is_unknown(tmp_path: Path) -> None:
    code, calls, _ = _run_wait_bounds(tmp_path, graded=True, base="0" * 40)
    assert code != 0
    assert calls == []


@pytest.mark.feature("test-wait-bound-ratchet")
def test_the_wait_bound_rule_reaches_the_tests_and_its_fixture_under_ten_seconds() -> None:
    path = _ROOT / _wait_bounds_step()["env"]["RULE"]
    (rule,) = yaml.safe_load(path.read_text())["rules"]
    fixture = path.with_suffix(".py")
    assert rule["id"] == path.stem
    assert rule["paths"]["include"] == ["/tests/", fixture.name]
    comparisons = [entry["metavariable-comparison"] for entry in rule["patterns"] if "metavariable-comparison" in entry]
    assert comparisons == [{"metavariable": "$BOUND", "comparison": "$BOUND > 0 and $BOUND < 10"}]
    text = fixture.read_text()
    assert f"# ruleid: {rule['id']}" in text
    assert f"# ok: {rule['id']}" in text


@pytest.mark.feature("semgrep-feature-tests")
def test_feature_fixture_command_runs_recursively():
    job = _jobs()["feature-tests"]
    commands = [step["run"] for step in job["steps"] if "run" in step]
    assert "semgrep --metrics off --test --strict .semgrep/features" in commands
    assert "if" not in job and "continue-on-error" not in job
    assert all("if" not in step and "continue-on-error" not in step for step in job["steps"])


def test_feature_fixture_pool_stays_at_two_workers_on_a_many_core_node() -> None:
    job = _jobs()["feature-tests"]
    (pool,) = [step for step in job["steps"] if "--test" in step.get("run", "").split()]
    assert job["env"]["CI_LAB_UNIT_SLOTS"] == "2"
    assert pool["env"] == {"BASH_ENV": ".github/scripts/semgrep-concurrency.sh"}


SEMGREP_CALL = re.compile(r"(?<![\w-])semgrep\s+([^;&|()\n]*)")


@pytest.mark.feature("semgrep-test-mode-strict")
def test_every_semgrep_test_mode_command_runs_strict() -> None:
    calls = [
        (workflow.name, job_name, step.get("name"), arguments.split())
        for workflow in sorted((_ROOT / ".github/workflows").glob("*.yml"))
        for job_name, job in yaml.safe_load(workflow.read_text())["jobs"].items()
        for step in job.get("steps", [])
        for arguments in SEMGREP_CALL.findall(_run_text(step).replace("\\\n", " "))
        if "--test" in arguments.split() or arguments.split()[:1] == ["test"]
    ]
    assert {
        ("semgrep.yml", "scan", PARALLEL),
        ("semgrep.yml", "feature-tests", "Operator feature regressions and passing fixtures"),
        ("semgrep.yml", "feature-tests", "Outage rules fire on their planted faults and pass their clean cases"),
    } <= {call[:3] for call in calls}
    assert [call[:3] for call in calls if "--strict" not in call[3]] == []


def test_no_semgrep_job_runs_the_head_feature_map_validator() -> None:
    steps = [step for job in _jobs().values() for step in job.get("steps", [])]
    assert not any("scripts.feature_map" in step.get("run", "") for step in steps)


def test_source_control_rule_covers_swarm_calls_and_uses_explicit_exceptions() -> None:
    import json

    rule = yaml.safe_load((_ROOT / ".semgrep/source-control.yml").read_text())["rules"][0]
    assert rule["id"] == "swarm-source-control-port"
    assert rule["languages"] == ["python"]
    assert rule["severity"] == "ERROR"
    assert rule["pattern-either"] == [
        {"pattern": '["gh", ...]'},
        {"pattern": "scripts.tick.adapters.github.command(...)"},
    ]
    assert rule["paths"]["include"] == ["/scripts/swarm/**", "/scripts/tick/**", "*.test.py"]
    allowed = json.loads((_ROOT / ".semgrep/source-control-allowlist.json").read_text())
    assert rule["paths"]["exclude"] == allowed
    assert "/scripts/tick/adapters/github.py" in allowed
    assert all(path.endswith(".py") and "*" not in path for path in allowed)
    assert "/scripts/swarm/publish.py" not in allowed
    assert "/scripts/swarm/github_sampler.py" not in allowed
    assert "/scripts/swarm/stack.py" not in allowed
    assert "/scripts/swarm/panic.py" not in allowed
    assert "/scripts/swarm/linked_issues.py" not in allowed
    assert "/scripts/swarm/ready.py" not in allowed
    assert "/scripts/swarm/ledger_host.py" not in allowed
    assert "/scripts/swarm/health/checks.py" not in allowed
    assert "/scripts/swarm/cli.py" not in allowed
    assert "/scripts/swarm/ci_speed.py" not in allowed
    assert "/scripts/swarm/run_wait.py" not in allowed
    assert "/scripts/swarm/ledger_events.py" not in allowed
    assert allowed == ["/scripts/swarm/github_reads.py", "/scripts/tick/adapters/github.py"]


@pytest.mark.feature("tick-unbounded-read-rule")
def test_source_control_allowlist_is_graded_against_the_caller_base() -> None:
    steps = _jobs()["gates"]["steps"]
    step = next(step for step in steps if step.get("name") == "Rule exceptions only shrink")
    assert step["env"]["BASE"] == "${{ inputs.base }}"
    assert "for list in .semgrep/*-allowlist.json; do" in step["run"]
    assert 'git show "$baseline:$list"' in step["run"]
    assert "current <= previous" in step["run"]
    lists = sorted(path.name for path in (_ROOT / ".semgrep").glob("*-allowlist.json"))
    assert lists == ["source-control-allowlist.json", "tick-unbounded-read-allowlist.json"]


@pytest.mark.feature("tick-unbounded-read-rule")
def test_unbounded_read_rule_covers_tick_code_and_lists_each_exception_with_a_task() -> None:
    rule = yaml.safe_load((_ROOT / ".semgrep/tick-unbounded-read.yml").read_text())["rules"][0]
    assert rule["id"] == "tick-unbounded-store-read"
    assert rule["languages"] == ["python"]
    assert rule["severity"] == "ERROR"
    assert rule["paths"]["include"] == ["/scripts/swarm/**", "/scripts/tick/**", "*.test.py"]
    allowed = json.loads((_ROOT / ".semgrep/tick-unbounded-read-allowlist.json").read_text())
    assert rule["paths"]["exclude"] == sorted(allowed)
    assert all(path.endswith(".py") and "*" not in path for path in allowed)
    assert all(isinstance(task, str) and task.startswith("t-") for task in allowed.values())
    fixture = (_ROOT / ".semgrep/tick-unbounded-read.test.py").read_text()
    assert fixture.count("# ruleid: tick-unbounded-store-read") == 12
    assert fixture.count("# ok: tick-unbounded-store-read") == 10


@pytest.mark.feature("check-https-address")
def test_no_fresh_session_check_holds_an_invented_plain_http_address() -> None:
    path = _ROOT / ".semgrep/features/check-https-address.yml"
    (rule,) = yaml.safe_load(path.read_text())["rules"]
    fixture = path.with_suffix(".test.py")
    assert rule["id"] == "feature-check-https-address"
    assert rule["severity"] == "ERROR"
    assert rule["paths"] == {"include": ["/scripts/feature_checks/**", fixture.name]}
    refused = re.compile(rule["pattern-regex"])
    folder = _ROOT / "scripts/feature_checks"
    checks = sorted(path for path in folder.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    assert checks
    assert [check.name for check in checks if refused.search(check.read_text())] == []


def test_ledger_write_rules_carry_no_exceptions() -> None:
    source = (_ROOT / ".semgrep/ledger-server-writes.yml").read_text()
    rules = {rule["id"]: rule for rule in yaml.safe_load(source)["rules"]}
    assert sorted(rules) == ["ledger-client-in-process", "ledger-server-reads-only"]
    assert all(rule["languages"] == ["python"] and rule["severity"] == "ERROR" for rule in rules.values())
    assert "paths" not in rules["ledger-client-in-process"]
    assert rules["ledger-server-reads-only"]["paths"] == {
        "include": ["/scripts/swarm_ledger/ledger_server.py", "*.test.py"]
    }
    assert source.count("pattern-not") == 3
    assert not (_ROOT / ".semgrep/ledger-server-writes-allowlist.json").exists()
    fixture = (_ROOT / ".semgrep/ledger-server-writes.test.py").read_text()
    assert fixture.count("# ruleid: ledger-server-reads-only") == 10
    assert fixture.count("# ok: ledger-server-reads-only") == 3
    assert fixture.count("# ruleid: ledger-client-in-process") == 8
    assert fixture.count("# ok: ledger-client-in-process") == 4
    incidents = yaml.safe_load((_ROOT / ".semgrep-incidents/ledger-server-write.yml").read_text())
    assert [rule["id"] for rule in incidents["rules"]] == ["ledger-write-switch"]


EXCEPTION_RULE = """rules:
  - id: planted-rule
    languages: [python]
    severity: ERROR
    message: planted
    patterns:
      - pattern: planted(...)
      - pattern-not: planted(1)
    paths:
      exclude: [/kept.py]
"""
GROWN_NOT = EXCEPTION_RULE.replace("planted(1)\n", "planted(1)\n      - pattern-not-inside: kept(...)\n")
SHRUNK = EXCEPTION_RULE.replace("      - pattern-not: planted(1)\n", "").replace("[/kept.py]", "[]")
SAME_COUNTS = (
    "Own rule exceptions: 1 pattern-not entries and 1 path excludes in 1 rules; the merge base holds 1 and 1 in 1 rules"
)
EXCEPTION_BASE: dict[str, str | None] = {
    ".semgrep/planted-allowlist.json": '["/kept.py"]\n',
    ".semgrep/features/planted.yml": EXCEPTION_RULE,
    ".semgrep/features/planted.test.yaml": "rules:\n  - id: planted-rule\n    pattern-not: one\n",
}
EXCEPTION_CASES: dict[str, tuple[dict[str, str | None], dict[str, str | None], int, str]] = {
    "unchanged": ({}, {}, 0, SAME_COUNTS),
    "pattern-not-grows": (
        {},
        {".semgrep/features/planted.yml": GROWN_NOT},
        1,
        "planted-rule pattern-not entries grew from 1 to 2",
    ),
    "path-exclude-grows": (
        {},
        {".semgrep/features/planted.yml": EXCEPTION_RULE.replace("[/kept.py]", "[/kept.py, /new.py]")},
        1,
        "planted-rule path excludes grew from 1 to 2",
    ),
    "exceptions-shrink": (
        {},
        {".semgrep/features/planted.yml": SHRUNK},
        0,
        "Own rule exceptions: 0 pattern-not entries and 0 path excludes in 1 rules; the merge base holds 1 and 1 in 1 rules",
    ),
    "dev-shrinks-after-the-branch": ({".semgrep/features/planted.yml": SHRUNK}, {}, 0, SAME_COUNTS),
    "rule-moves-between-folders": (
        {},
        {".semgrep/features/planted.yml": None, ".semgrep-incidents/planted.yml": EXCEPTION_RULE},
        0,
        SAME_COUNTS,
    ),
    "new-rule-starts-its-counts": (
        {},
        {".semgrep-incidents/new.yml": GROWN_NOT.replace("planted-rule", "new-rule")},
        0,
        "Own rule exceptions: 3 pattern-not entries and 2 path excludes in 2 rules; the merge base holds 1 and 1 in 1 rules",
    ),
    "fixture-is-not-a-rule": (
        {},
        {
            ".semgrep/features/planted.test.yaml": "rules:\n  - id: planted-rule\n    pattern-not: one\n    pattern-not-inside: two\n"
        },
        0,
        SAME_COUNTS,
    ),
    "no-rule-file": (
        {},
        {".semgrep/features/planted.yml": None},
        1,
        "No own Semgrep rule under a .semgrep folder; the check graded nothing",
    ),
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str | None], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _run_exceptions_step(
    tmp_path: Path, dev: dict[str, str | None], head: dict[str, str | None]
) -> subprocess.CompletedProcess[str]:
    step = next(step for step in _jobs()["gates"]["steps"] if step.get("name") == "Rule exceptions only shrink")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _commit(repo, EXCEPTION_BASE, "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, head, "head")
    _git(repo, "checkout", "-q", "dev")
    base = _commit(repo, dev, "dev")
    _git(repo, "checkout", "-q", "pr")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "python").write_text(f'#!/usr/bin/env bash\nexec "{sys.executable}" "$@"\n')
    (tools / "python").chmod(0o755)
    env = {**os.environ, "BASE": base, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.feature("semgrep-rule-exceptions-shrink")
@pytest.mark.parametrize("dev,head,code,line", list(EXCEPTION_CASES.values()), ids=list(EXCEPTION_CASES))
def test_the_exceptions_step_counts_each_own_rule_pattern_not_entry_and_path_exclude(
    tmp_path: Path, dev: dict[str, str | None], head: dict[str, str | None], code: int, line: str
) -> None:
    done = _run_exceptions_step(tmp_path, dev, head)
    assert done.returncode == code, done.stdout + done.stderr
    assert line in done.stdout + done.stderr
    assert ".semgrep/planted-allowlist.json exceptions: 1 of 1" in done.stdout


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
def test_the_exceptions_step_compares_each_allowlist_with_the_merge_base_not_a_newer_dev(tmp_path: Path) -> None:
    done = _run_exceptions_step(tmp_path, {".semgrep/planted-allowlist.json": "[]\n"}, {})
    assert done.returncode == 0, done.stdout + done.stderr
    assert ".semgrep/planted-allowlist.json exceptions: 1 of 1" in done.stdout


@pytest.mark.feature("graders-follow-the-merge-base-of-the-graded-tree")
def test_the_exceptions_step_refuses_a_head_that_grows_an_allowlist(tmp_path: Path) -> None:
    done = _run_exceptions_step(tmp_path, {}, {".semgrep/planted-allowlist.json": '["/kept.py", "/new.py"]\n'})
    assert done.returncode == 1
    assert ".semgrep/planted-allowlist.json exceptions grew: ['/new.py']" in done.stdout + done.stderr


def test_scan_excludes_only_the_mutable_action_tag_rule():
    assert _jobs()["scan"]["steps"][-1]["env"]["EXCLUDE_RULES"].split() == [
        "yaml.github-actions.security.github-actions-mutable-action-tag.github-actions-mutable-action-tag",
        "hive-thread-mock-alive-leaks",
    ]


FINDINGS_STUB = r"""#!/usr/bin/env bash
echo "$*" >> "$STUBS/calls"
for arg in "$@"; do
  case "$arg" in --json-output=*) report="${arg#--json-output=}" ;; esac
done
if [[ "$(wc -l < "$STUBS/calls")" == 1 ]]; then
  printf '%s' "$FIRST_REPORT" > "$report"
  exit "$FIRST_EXIT"
fi
printf '%s' '{"results": [], "errors": [], "paths": {"scanned": ["a.py"]}}' > "$report"
"""
TIMEOUTS_ONLY = json.dumps({"results": [], "errors": [{"type": "Timeout", "rule_id": "slow", "path": "a.py"}]})


def _findings(tmp_path: Path, report: str, first_exit: int) -> tuple[int, int]:
    step = next(step for step in _jobs()["scan"]["steps"] if step.get("name") == PARALLEL)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "semgrep").write_text(FINDINGS_STUB)
    (bin_dir / "semgrep").chmod(0o755)
    env = {
        **os.environ,
        **step["env"],
        "BASE": "HEAD",
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "STUBS": str(tmp_path),
        "FIRST_REPORT": report,
        "FIRST_EXIT": str(first_exit),
    }
    done = subprocess.run(["bash", str(WORKER), "baseline"], env=env, cwd=tmp_path, capture_output=True, text=True)
    return done.returncode, len((tmp_path / "calls").read_text().splitlines())


@pytest.mark.feature("semgrep-strict-worker-failure")
@pytest.mark.parametrize(
    ("report", "first_exit", "code", "scans"),
    [
        (TIMEOUTS_ONLY, 1, 0, 2),
        (TIMEOUTS_ONLY, 0, 0, 1),
        ("not json", 1, 1, 1),
        (json.dumps({"results": [], "errors": []}), 1, 1, 1),
        (json.dumps({"results": [], "errors": [{"type": "Timeout"}, {"type": "SemgrepError"}]}), 1, 1, 1),
        (json.dumps({"results": [{"check_id": "found"}], "errors": [{"type": "Timeout"}]}), 1, 1, 1),
    ],
)
def test_findings_against_the_base_scan_once_more_only_when_the_report_holds_nothing_but_timeouts(
    tmp_path: Path, report: str, first_exit: int, code: int, scans: int
) -> None:
    assert _findings(tmp_path, report, first_exit) == (code, scans)


def test_scan_reads_the_domain_rules_folder_that_holds_rule_files() -> None:
    step = next(step for step in _jobs()["scan"]["steps"] if step.get("name") == PARALLEL)
    rules_dir = _ROOT / step["env"]["RULES"]
    assert rules_dir == _ROOT / ".semgrep"
    assert any(_ROOT.glob(".semgrep/*.yml"))
    assert "semgrep --metrics off --test --strict --config rules rules" in _mode("own")
    assert '--config "$RUNNER_TEMP/grader/$RULES" --config "$RULES" .' in _mode("own")


def test_own_rules_scan_gives_each_rule_thirty_seconds_on_a_file() -> None:
    assert "semgrep scan --error --strict --timeout 30 --metrics off" in _mode("own")


def test_scan_runs_on_the_lint_runner_expression_and_charts_on_the_select_expression() -> None:
    jobs = _jobs()
    caller = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert jobs["scan"]["runs-on"] == caller["lint"]["runs-on"]
    assert jobs["charts"]["runs-on"] == caller["select"]["runs-on"]


def test_charts_run_the_chart_timer_guard() -> None:
    steps = _jobs()["charts"]["steps"]
    assert steps[-1]["run"].splitlines()[0] == "script=tests/ci_charts/chart_timers.py"
    assert 'python "$RUNNER_TEMP/grader/$script" --root "$GITHUB_WORKSPACE"' in steps[-1]["run"]
    assert (_ROOT / "tests/ci_charts/chart_timers.py").is_file()


def test_charts_render_every_pod_template_at_two_chart_versions() -> None:
    step = next(
        step
        for step in _jobs()["charts"]["steps"]
        if step.get("name") == "A chart version bump leaves every pod template unchanged"
    )
    assert step["run"].splitlines()[0] == "script=tests/ci_charts/chart_pod_templates.py"
    assert 'python "$RUNNER_TEMP/grader/$script" --root "$GITHUB_WORKSPACE"' in step["run"]
    assert (_ROOT / "tests/ci_charts/chart_pod_templates.py").is_file()


def test_charts_grade_the_guard_rules_against_the_base_floors():
    steps = _jobs()["charts"]["steps"]
    install = next(step for step in steps if step.get("name") == "Install PyYAML and Semgrep")
    guard = next(
        step for step in steps if step.get("name") == "Guard rules hold on their fixtures and at their computed floors"
    )
    assert install["env"] == {"SEMGREP_VERSION": "1.177.0"}
    assert guard["env"] == {"BASE": "${{ inputs.base }}"}
    assert guard["run"].splitlines() == [
        'base="$(git merge-base "$BASE" HEAD)"',
        "grader=scripts/ci_semgrep_floors.py",
        'if git cat-file -e "$base:scripts/ci_semgrep_floors.py"; then',
        '  grader="$RUNNER_TEMP/ci_semgrep_floors.py"',
        '  git show "$base:scripts/ci_semgrep_floors.py" > "$grader"',
        "fi",
        'python "$grader" check --base "$base"',
    ]
    assert steps.index(install) < steps.index(guard) < len(steps) - 1


SEMGREP_STUB = '#!/usr/bin/env bash\n[[ -f "$STUBS/version" ]] || exit 127\ncat "$STUBS/version"\n'
PYTHON_STUB = (
    '#!/usr/bin/env bash\necho "$*" >> "$STUBS/calls"\n'
    'if [[ "$*" == *semgrep==* ]]; then echo "$PIP_GIVES" > "$STUBS/version"; fi\n'
)


def _run_install(
    tmp_path: Path,
    installed: str,
    pip_gives: str = "1.177.0",
    job: str = "charts",
    name: str = "Install PyYAML and Semgrep",
) -> tuple[int, list[str]]:
    install = next(step for step in _jobs()[job]["steps"] if step.get("name") == name)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python").write_text(PYTHON_STUB)
    (bin_dir / "semgrep").write_text(SEMGREP_STUB)
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    if installed:
        (tmp_path / "version").write_text(installed + "\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STUBS": str(tmp_path), "PIP_GIVES": pip_gives}
    env.update(install["env"])
    done = subprocess.run(["bash", "-euo", "pipefail", "-c", install["run"]], env=env, capture_output=True, text=True)
    calls = tmp_path / "calls"
    return done.returncode, calls.read_text().splitlines() if calls.exists() else []


def test_charts_use_the_runner_semgrep_when_it_matches_the_pin(tmp_path: Path) -> None:
    assert _run_install(tmp_path, "1.177.0") == (
        0,
        ["-m pip install --constraint .github/ci-tools/semgrep.lock pyyaml==6.0.2"],
    )


@pytest.mark.parametrize("installed", ["", "1.176.0"])
def test_charts_install_the_pinned_semgrep_without_a_matching_runner_copy(tmp_path: Path, installed: str) -> None:
    assert _run_install(tmp_path, installed) == (
        0,
        ["-m pip install --constraint .github/ci-tools/semgrep.lock pyyaml==6.0.2 semgrep==1.177.0"],
    )


def test_charts_fail_when_the_install_leaves_another_semgrep(tmp_path: Path) -> None:
    assert _run_install(tmp_path, "", pip_gives="1.176.0") == (
        1,
        ["-m pip install --constraint .github/ci-tools/semgrep.lock pyyaml==6.0.2 semgrep==1.177.0"],
    )


def test_feature_tests_use_the_runner_semgrep_when_it_matches_the_pin(tmp_path: Path) -> None:
    assert _run_install(tmp_path, "1.177.0", job="feature-tests", name="Install Semgrep") == (0, [])


@pytest.mark.parametrize("installed", ["", "1.176.0"])
def test_feature_tests_install_the_pinned_semgrep_without_a_matching_runner_copy(
    tmp_path: Path, installed: str
) -> None:
    install = _run_install(tmp_path, installed, job="feature-tests", name="Install Semgrep")
    assert install == (0, ["-m pip install --constraint .github/ci-tools/semgrep.lock semgrep==1.177.0"])


def test_feature_tests_fail_when_the_install_leaves_another_semgrep(tmp_path: Path) -> None:
    install = _run_install(tmp_path, "", pip_gives="1.176.0", job="feature-tests", name="Install Semgrep")
    assert install == (1, ["-m pip install --constraint .github/ci-tools/semgrep.lock semgrep==1.177.0"])


def test_feature_tests_bound_the_semgrep_install_below_the_job_timeout() -> None:
    job = _jobs()["feature-tests"]
    install = next(step for step in job["steps"] if step.get("name") == "Install Semgrep")
    assert 0 < install.get("timeout-minutes", job["timeout-minutes"]) < job["timeout-minutes"]


def test_feature_tests_install_semgrep_with_the_scan_check_and_pin() -> None:
    steps = {(job, step.get("name")): step for job, spec in _jobs().items() for step in spec["steps"]}
    feature, scan = steps["feature-tests", "Install Semgrep"], steps["scan", "Install Semgrep"]
    assert (feature["run"], feature["env"]) == (scan["run"], scan["env"])


def test_no_semgrep_job_or_step_can_pass_on_a_skip_or_an_error() -> None:
    jobs = _jobs()
    assert not {"if", "continue-on-error"} & (set(jobs["scan"]) | set(jobs["gates"]) | set(jobs["charts"]))
    for job in jobs.values():
        for step in job["steps"]:
            assert "continue-on-error" not in step
            if "if" in step:
                assert step["name"] == "Retain every shared Thread patch identity"
                assert step["uses"] == "./.github/actions/retry-upload"
                assert step["if"] == "${{ always() && steps.guarded.outputs.late != 'true' }}"
                assert step["with"]["if-no-files-found"] == "error"


def test_wrapper_holds_only_read_permission():
    assert _semgrep()["permissions"] == {"contents": "read"}


@pytest.mark.feature("semgrep-engine-posix-backend")
def test_every_semgrep_job_inherits_the_posix_backend_without_override() -> None:
    workflow = _semgrep()
    assert workflow.get("env", {}).get("EIO_BACKEND") == "posix"
    blocks = [(f"job {job_name}", job) for job_name, job in workflow["jobs"].items()] + [
        (f"job {job_name} step {step.get('name')}", step)
        for job_name, job in workflow["jobs"].items()
        for step in job.get("steps", [])
    ]
    assert [
        where
        for where, block in blocks
        if "EIO_BACKEND" in (block.get("env") or {}) or "EIO_BACKEND" in _run_text(block)
    ] == []


def test_feature_tests_and_charts_have_runner_classes():
    classes = json.loads((_ROOT / ".github/runner-classes.json").read_text())
    assert {key for key in classes if key.startswith("semgrep.yml/")} == {
        "semgrep.yml/charts",
        "semgrep.yml/feature-tests",
        "semgrep.yml/gates",
        "semgrep.yml/gates-again",
        "semgrep.yml/scan",
        "semgrep.yml/scan-again",
    }


def test_exactly_one_step_per_ratchet_grades_against_the_base():
    ratchets = [
        (job, step)
        for job, body in _jobs().items()
        for step in body.get("steps", [])
        if 'check --base "$base"' in step.get("run", "") or "--baseline-commit" in _run_text(step)
    ]
    assert [(job, step["name"]) for job, step in ratchets] == [
        ("scan", PARALLEL),
        ("scan-again", PARALLEL),
        ("gates", "New test waits keep a bound of ten seconds or more"),
        ("gates-again", "New test waits keep a bound of ten seconds or more"),
        ("charts", "Guard rules hold on their fixtures and at their computed floors"),
    ]
    assert all(not {"if", "continue-on-error"} & set(step) for _, step in ratchets)


def test_wrapper_is_triggered_only_by_workflow_call():
    assert set(_semgrep()[True]) == {"workflow_call"}


def test_tests_workflow_scans_admitted_dispatches_only() -> None:
    tests = _workflow("test.yml")
    assert "pull_request" not in tests[True]
    job = tests["jobs"]["semgrep"]
    assert job["uses"] == "./.github/workflows/semgrep.yml"
    for clause in (
        "(github.event_name != 'workflow_dispatch' || needs.admission.result == 'success')",
        "github.event_name != 'merge_group'",
    ):
        assert clause in job["if"]
    assert "push" not in tests[True]


def test_proofs_workflow_scans_only_on_the_semgrep_proof_against_its_base():
    job = _workflow("proofs.yml")["jobs"]["semgrep"]
    assert job["uses"] == "./.github/workflows/semgrep.yml"
    assert job["if"] == "inputs.proof == 'semgrep'"
    assert job["with"] == {"base": "${{ inputs.base }}"}


def test_scan_holds_the_gate_status() -> None:
    gate = _workflow("test.yml")["jobs"]["gate-required"]
    assert gate["name"] == "${{ github.event_name == 'merge_group' && 'Queue gate summary' || 'Gate — Required' }}"
    assert "semgrep" in gate["needs"]
    grader = next(step for step in gate["steps"] if step.get("name") == "Require every gate to succeed")
    assert (
        '["select", "collect", "test-count", "lint", "lint-actions", "type-gate", "docs", "semgrep", "sonar", "writer-lock"]'
        in grader["run"]
    )


def test_caller_and_wrapper_jobs_keep_their_job_id_check_names():
    assert "name" not in _workflow("test.yml")["jobs"]["semgrep"]
    assert all("name" not in job for job in _jobs().values())
