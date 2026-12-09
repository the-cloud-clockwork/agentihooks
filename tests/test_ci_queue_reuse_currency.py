import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_queue_order as order

ROOT = Path(__file__).resolve().parents[1]
FEATURE = "merge-queue-spares-obsolete-and-requeued-unit-legs"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
@pytest.mark.parametrize(
    "status, expected", [("ahead", True), ("identical", True), ("behind", False), ("diverged", False)]
)
def test_missing_queue_ref_checks_whether_live_dev_contains_the_tested_head(
    monkeypatch: pytest.MonkeyPatch, status: str, expected: bool
) -> None:
    endpoints = []

    def record(endpoint: str) -> dict[str, Any]:
        endpoints.append(endpoint)
        if endpoint == "repos/owner/repo/compare/head...dev":
            return {"status": status}
        raise subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Not Found (HTTP 404)")

    monkeypatch.setattr(order, "record", record)
    assert order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head") is expected
    assert endpoints == [
        "repos/owner/repo/git/ref/heads/gh-readonly-queue/dev/pr-2-base",
        "repos/owner/repo/compare/head...dev",
    ]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_missing_queue_ref_never_turns_a_failed_live_dev_read_into_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    failure = subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Forbidden (HTTP 403)")

    def record(endpoint: str) -> dict[str, Any]:
        if "/compare/" in endpoint:
            raise failure
        raise subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Not Found (HTTP 404)")

    monkeypatch.setattr(order, "record", record)
    with pytest.raises(subprocess.CalledProcessError) as caught:
        order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head")
    assert caught.value is failure


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_missing_queue_ref_reports_unknown_ancestry(monkeypatch: pytest.MonkeyPatch) -> None:
    def record(endpoint: str) -> dict[str, Any]:
        if "/compare/" in endpoint:
            return {"status": "unrecognized"}
        raise subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Not Found (HTTP 404)")

    monkeypatch.setattr(order, "record", record)
    with pytest.raises(ValueError, match="Unknown queue head ancestry: unrecognized"):
        order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head")


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
@pytest.mark.parametrize("currency, cancel_status", [("false", "0"), ("false", "1"), ("unknown", "0"), ("true", "0")])
@pytest.mark.parametrize("event", ["merge_group", "pull_request", "push"])
@pytest.mark.parametrize("fault", ["", "workers", "pytest"])
def test_execution_rechecks_currency_after_setup_and_never_runs_pytest_for_an_obsolete_group(
    tmp_path: Path, currency: str, cancel_status: str, event: str, fault: str
) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["unit"]["steps"]
    early = next(step for step in steps if step.get("id") == "currency")
    run_tests = next(step for step in steps if step.get("name") == "Run tests")
    assert "scripts.ci_queue_order leg" in early["run"]
    assert "scripts.ci_queue_order leg" in run_tests["run"]
    assert 'cd "$RUNNER_TEMP/currency-grader"' in run_tests["run"]
    assert run_tests["env"]["CI_QUEUE_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    cancellation = next(step for step in steps if step.get("id") == "cancel-obsolete-unit")
    assert cancellation["env"] == {"GH_TOKEN": "${{ steps.app-token.outputs.token }}"}
    assert cancellation["if"] == (
        "failure() && github.event_name == 'merge_group' && steps.tests.outputs.current == 'false'"
    )
    assert steps.index(run_tests) + 1 == steps.index(cancellation)
    protected = next(step for step in steps if "CURRENCY_GRADER" in step.get("env", {}))
    assert protected["env"]["CURRENCY_GRADER"] == "${{ github.event.merge_group.base_sha }}"
    assert 'git archive "$CURRENCY_GRADER" scripts' in protected["run"]
    lost_steps = workflow["jobs"]["unit-rerun"]["steps"]
    assert next(step for step in lost_steps if step.get("name") == "Run tests") == run_tests
    assert next(step for step in lost_steps if step.get("id") == "cancel-obsolete-unit") == cancellation
    assert next(step for step in lost_steps if "CURRENCY_GRADER" in step.get("env", {})) == protected
    (tmp_path / "currency-grader").mkdir()
    executable = tmp_path / "python"
    executable.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'if [[ "$*" == *"scripts.ci_queue_order leg"* ]]; then\n'
        '  [[ -n "${GH_TOKEN:-}" ]] || exit 9\n'
        '  echo checked >> "$CHECKS"\n'
        '  [[ "$CURRENCY" != unknown ]] || exit 7\n'
        '  echo "current=$CURRENCY" >> "$GITHUB_OUTPUT"\n'
        "else\n"
        '  [[ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}${CI_QUEUE_TOKEN:-}" ]] || exit 9\n'
        '  if [[ "$*" == *"time.monotonic()"* ]]; then\n'
        "    echo 660\n"
        '  elif [[ "$*" == *"scripts.ci_cpu_quota"* ]]; then\n'
        '    [[ "$CI_LEG_CAPTURE_DEADLINE" == 660 ]] || exit 8\n'
        "    echo 1\n"
        '  elif [[ "$*" == *"pytest"* ]]; then\n'
        '    [[ "$CI_LEG_CAPTURE_DEADLINE" == 660 ]] || exit 8\n'
        '    touch "$PYTEST_RAN"\n'
        "  else\n"
        "    exit 8\n"
        "  fi\n"
        "fi\n"
    )
    executable.chmod(0o755)
    (tmp_path / "python3").symlink_to(executable)
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        '[[ -n "${GH_TOKEN:-}" ]] || exit 9\n'
        'printf "%s\\n" "$*" >> "$CANCELS"\n'
        'exit "$CANCEL_STATUS"\n'
    )
    gh.chmod(0o755)
    environment = {
        **{key: value for key, value in os.environ.items() if key not in {"GH_TOKEN", "GITHUB_TOKEN"}},
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_RUN_ID": "42",
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "GITHUB_WORKSPACE": str(tmp_path),
        "RUNNER_TEMP": str(tmp_path),
        "SHARD": "1/20",
        "CURRENCY": currency,
        "CI_QUEUE_TOKEN": "present",
        "CANCEL_STATUS": cancel_status,
        "CHECKS": str(tmp_path / "checks"),
        "CANCELS": str(tmp_path / "cancels"),
        "PYTEST_RAN": str(tmp_path / "pytest-ran"),
    }
    script = run_tests["run"]
    if fault:
        command = (
            "python -m scripts.ci_cpu_quota" if fault == "workers" else "python -c 'import os, shlex, sys, pytest;"
        )
        target = f"env -u CI_QUEUE_TOKEN {command}"
        assert target in script
        script = script.replace(target, command, 1)
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if event == "merge_group":
        assert (tmp_path / "checks").read_text() == "checked\n"
    else:
        assert not (tmp_path / "checks").exists()
    runs_tests = event != "merge_group" or currency == "true"
    if fault and runs_tests:
        assert result.returncode == 9
    assert (tmp_path / "pytest-ran").exists() is (runs_tests and not fault)
    assert (result.returncode == 0) is (runs_tests and not fault), result.stdout + result.stderr
    if event == "merge_group" and currency == "false":
        cancelled = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", cancellation["run"]],
            cwd=tmp_path,
            env={**environment, "GH_TOKEN": "present"},
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert cancelled.returncode == 0
        assert (tmp_path / "cancels").read_text() == "run cancel 42 -R owner/repo\n"


@pytest.mark.feature("tick-tests-no-live-github")
@pytest.mark.parametrize("job", ["unit", "unit-rerun"])
def test_unit_test_steps_have_no_github_credentials(job: str) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    unit = workflow["jobs"][job]
    run_tests = next(step for step in unit["steps"] if step.get("name") == "Run tests")
    for environment in (workflow.get("env", {}), unit.get("env", {})):
        assert not {"GH_TOKEN", "GITHUB_TOKEN", "CI_QUEUE_TOKEN"} & environment.keys()
    assert not {"GH_TOKEN", "GITHUB_TOKEN"} & run_tests["env"].keys()
    assert run_tests["env"]["CI_QUEUE_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    assert "workers=$(env -u CI_QUEUE_TOKEN python -m scripts.ci_cpu_quota)" in run_tests["run"]
    assert "&& env -u CI_QUEUE_TOKEN python -c" in run_tests["run"]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_currency_extraction_executes_the_protected_base_instead_of_the_tested_head(tmp_path: Path) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    step = next(step for step in workflow["jobs"]["unit"]["steps"] if "CURRENCY_GRADER" in step.get("env", {}))
    repository = tmp_path / "repository"
    repository.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=Proof", "-c", "user.email=proof@example.invalid", *args],
            cwd=repository,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    runtime = subprocess.run(
        ["git", "archive", "HEAD", "scripts", "hooks"], cwd=ROOT, check=True, capture_output=True
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(repository)], input=runtime, check=True)
    git("init", "-q")
    git("add", "scripts", "hooks")
    git("commit", "-qm", "protected base")
    base = git("rev-parse", "HEAD")
    (repository / "scripts/ci_queue_order.py").write_text(
        'raise AssertionError("tested head must not grade currency")\n'
    )
    (repository / "hooks/__init__.py").write_text('raise AssertionError("tested hooks must not grade currency")\n')
    git("add", "scripts", "hooks")
    git("commit", "-qm", "tested head")
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        """printf '%s\\n' '[{"ref":"refs/heads/queue","object":{"sha":"tested-head"}}]'\n"""
    )
    gh.chmod(0o755)
    environment = {
        "PATH": f"{tmp_path}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "AGENTIHOOKS_HOME": str(tmp_path / "state"),
        "RUNNER_TEMP": str(tmp_path),
        "CURRENCY_GRADER": base,
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_REF": "refs/heads/queue",
        "GITHUB_SHA": "tested-head",
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
    }
    subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step["run"]], cwd=repository, env=environment, check=True)
    result = subprocess.run(
        ["python3", "-S", "-m", "scripts.ci_queue_order", "leg"],
        cwd=tmp_path / "currency-grader",
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "outputs").read_text() == "current=true\n"
    audit = (tmp_path / "state/github-reads/charged.jsonl").read_text()
    assert '"endpoint": "repos/owner/repo/git/ref/heads/queue"' in audit
