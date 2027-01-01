import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from scripts.ci_lab.expressions import holds, interpolate
from tests.carried_jobs import carried, composite
from tests.contracts.test_lab_check_installs import LOCAL, missing_installs
from tests.mutation_sandbox_input_proof import REPORT_ARTIFACT, SPLIT_ALGORITHM, nested_report
from tests.test_ci_anton_runners import TRUSTED_EVENTS, UNTRUSTED_EVENTS, event, resolve

_ROOT = Path(__file__).resolve().parents[1]
_STATS_SETUP = ("scripts/ci_wiring.py", "tests/test_ci_gate_workflow.py", "scripts/ci_mutation/runner.py")


def _workflow():
    return carried(yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text()))


def test_proofs_dispatch_cannot_satisfy_required_tests() -> None:
    workflow = _workflow()
    assert set(workflow[True]) == {"workflow_dispatch"}
    assert workflow["concurrency"]["group"] == "${{ format('focused-proof-{0}', github.run_id) }}"
    assert (workflow["concurrency"]["queue"], workflow["concurrency"]["cancel-in-progress"]) == ("max", False)
    assert workflow["permissions"] == {"contents": "read", "pull-requests": "read", "actions": "read"}
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert inputs["proof"]["type"] == "choice"
    assert inputs["proof"]["required"] is True
    gate = {key for key in workflow["jobs"] if key.startswith(("gate-mutation", "mutation-"))} - {"mutation-stats"}
    assert set(inputs["proof"]["options"]) - {"type-gate", "mutation-gate", "coverage-loss"} == set(
        workflow["jobs"]
    ) - {
        *gate,
        "branch-type-gate",
        "branch-dead-code",
        "branch-own-rules",
        "lab-plants-plan",
        "outage-patterns",
        "landing-tests",
        "landing-session-tests",
        "gate-wait",
        "tests-one",
        "tests-plan",
        "tests-leg",
        "queue-evidence-verify",
        "coverage-loss-plan",
        "coverage-loss-head",
        "coverage-loss-docker",
        "coverage-loss-report",
    }
    verifier = workflow["jobs"]["queue-evidence-verify"]
    assert verifier["needs"] == "queue-evidence"
    assert verifier["if"] == "always() && inputs.proof == 'queue-evidence'"
    assert "gate plant proofs must use the full Tests dispatch" in inputs["proof"]["description"]
    assert all(job.get("name", key) != "Gate — Required" for key, job in workflow["jobs"].items())
    required = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    assert set(required[True]) == {"merge_group", "workflow_dispatch"}
    from scripts import ci_gate_queue

    required = ci_gate_queue.normalize({"test.yml": required})["test.yml"]
    assert required["jobs"]["gate-required"]["name"] == "Gate — Required"
    assert "proof" not in required[True]["workflow_dispatch"]["inputs"]


@pytest.mark.feature("every-proof-choice-runs-a-job")
def test_every_listed_proof_choice_has_a_job() -> None:
    workflow = _workflow()
    conditions = [job["if"] for job in workflow["jobs"].values()]
    options = workflow[True]["workflow_dispatch"]["inputs"]["proof"]["options"]
    assert [option for option in options if not any(f"inputs.proof == '{option}'" in held for held in conditions)] == []


@pytest.mark.feature("codex-planner-outbox")
def test_the_planner_sandbox_proof_runs_hosted_with_the_pinned_codex_and_refuses_a_skip() -> None:
    job = _workflow()["jobs"]["planner-sandbox"]
    assert (job["if"], job["runs-on"]) == ("inputs.proof == 'planner-sandbox'", "ubuntu-latest")
    install, proof = (step["run"] for step in job["steps"][-2:])
    assert 'load_lock(Path("docker/swarm-node/versions.lock"), "amd64")' in install
    assert 'for name in ("codex", "bwrap")' in install
    assert "tests/swarm/test_codex_planner_sandbox.py" in proof
    assert "if grep -q SKIPPED" in proof


def _lab_plants() -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]["lab-plants"]
    return job


@pytest.mark.feature("lab-plants-proof-job")
def test_the_lab_plants_proof_grades_every_named_plant_in_one_job(tmp_path: Path) -> None:
    job = _lab_plants()
    assert job["if"] == "inputs.proof == 'lab-plants' && github.ref == 'refs/heads/dev'"
    assert job["needs"] == "lab-plants-plan"
    assert "strategy" not in job
    grade = job["steps"][-1]
    assert grade["env"] == {
        "GH_TOKEN": "${{ steps.app-token.outputs.token }}",
        "PLANTS": "${{ needs.lab-plants-plan.outputs.matrix }}",
        "LAB_BASE": "${{ inputs.base }}",
        "LAB_REPOSITORY": "${{ github.server_url }}/${{ github.repository }}",
    }
    (tmp_path / "python").write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n')
    (tmp_path / "python").chmod(0o755)
    environ = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "PLANTS": "lint gate-script lint.lint-check",
        "LAB_BASE": "origin/dev",
        "LAB_REPOSITORY": "https://github.com/acme/widgets",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    ran = subprocess.run(["bash", "-e", "-c", grade["run"]], env=environ, capture_output=True, text=True, check=True)
    assert ran.stdout.split() == [
        *("-m", "scripts.ci_lab", "grade", "--plant", "lint", "gate-script", "lint.lint-check"),
        *("--base", "origin/dev", "--repository", "https://github.com/acme/widgets", "--timeout", "3000"),
    ]
    assert 3600 > job["timeout-minutes"] * 60 >= 3000 + 300


@pytest.mark.feature("lab-plants-proof-job")
def test_the_lab_plants_plan_checks_the_named_plants_before_any_job_holds_a_token() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text())
    named = workflow[True]["workflow_dispatch"]["inputs"]["plants"]
    assert (named["type"], named["required"], named["default"]) == ("string", False, "")
    plan = workflow["jobs"]["lab-plants-plan"]
    grade = _lab_plants()
    assert (plan["if"], plan["runs-on"]) == (grade["if"], grade["runs-on"])
    assert plan["permissions"] == {"contents": "read"}
    assert plan["outputs"] == {"matrix": "${{ steps.plan.outputs.matrix }}"}
    check = plan["steps"][-1]
    assert (check["id"], check["env"]) == ("plan", {"PLANTS": "${{ inputs.plants }}"})
    assert check["run"] == "python -m scripts.ci_lab.plant_names"
    assert "secrets." not in yaml.safe_dump(plan)
    readers = [name for name, job in workflow["jobs"].items() if "inputs.plants" in yaml.safe_dump(job)]
    assert readers == ["lab-plants-plan"]


@pytest.mark.feature("lab-plants-proof-job")
def test_the_lab_plants_proof_writes_only_through_its_minted_token_and_holds_no_notice_secret() -> None:
    job = _lab_plants()
    assert job["permissions"] == {"contents": "read"}
    checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    mint = next(step for step in job["steps"] if step.get("id") == "app-token")
    assert mint["with"] == {
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
        "owner": "${{ github.repository_owner }}",
        "repositories": "${{ github.event.repository.name }}",
        "permission-contents": "write",
        "permission-workflows": "write",
        "permission-checks": "read",
    }
    text = yaml.safe_dump(job)
    assert text.count("secrets.") == 2
    assert "NOTICE" not in text


@pytest.mark.feature("lab-plants-proof-job")
def test_the_lab_plants_proof_installs_every_distribution_the_grade_command_imports(tmp_path: Path) -> None:
    alone = tmp_path / "proofs.yml"
    job = _lab_plants()
    alone.write_text(yaml.safe_dump({"jobs": {"lab-plants": job}}))
    assert missing_installs(alone, _ROOT, LOCAL) == {}
    job["steps"] = [step for step in job["steps"] if "pip install" not in step.get("run", "")]
    alone.write_text(yaml.safe_dump({"jobs": {"lab-plants": job}}))
    assert set(missing_installs(alone, _ROOT, LOCAL)) == {"jsonschema", "orjson", "yaml"}


@pytest.mark.feature("every-proof-choice-runs-a-job")
@pytest.mark.parametrize(
    ("paths", "arguments"),
    [
        ("hooks.config scripts/ci_mutation", "--base dev --budget 1080 --paths hooks.config scripts/ci_mutation"),
        ("", "--base dev --budget 1080"),
        ("$(touch planted) *", "--base dev --budget 1080 --paths $(touch planted) *"),
    ],
)
def test_the_mutation_proof_mutates_the_named_paths_and_keeps_its_report(
    tmp_path: Path, paths: str, arguments: str
) -> None:
    job = yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]["mutation"]
    assert job["if"] == "inputs.proof == 'mutation'"
    for name, value in (("base", "base"), ("paths", "tests"), ("browser", "browser")):
        assert f'"{name}": ${{{{ toJSON(inputs.{value}) }}}}' in job["with"]["command"]
    steps = composite(job)["runs"]["steps"]
    run = next(step for step in steps if step.get("name") == "Mutate the named paths or the changed lines")
    assert run["env"] == {
        "MUTATION_BASE": "${{ fromJSON(inputs.context).base }}",
        "MUTATION_PATHS": "${{ fromJSON(inputs.context).paths }}",
        "MUTATION_STATS_CACHE": "${{ github.workspace }}/.mutation-stats-cache",
    }, "The mutation command must record its measured clean baseline before mutating."
    (tmp_path / "python").write_text('#!/usr/bin/env bash\necho "$*"\n')
    (tmp_path / "python").chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", run["run"]],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "MUTATION_BASE": "dev", "MUTATION_PATHS": paths},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == f"-m scripts.ci_mutation {arguments}"
    assert not (tmp_path / "planted").exists()
    upload = steps[-1]
    assert upload["if"] == "always()"
    assert upload["with"]["name"] == "mutation-survivors"
    assert ".mutation-gate/report.json" in upload["with"]["path"].splitlines()
    assert upload["with"]["include-hidden-files"] is True
    assert upload["with"]["if-no-files-found"] == "error"


@pytest.mark.feature("every-proof-choice-runs-a-job")
@pytest.mark.parametrize("paths", ["hooks.config\nhooks.secrets", "\nhooks.config"])
def test_the_mutation_proof_refuses_names_on_several_lines(tmp_path: Path, paths: str) -> None:
    job = yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]["mutation"]
    steps = composite(job)["runs"]["steps"]
    run = next(step for step in steps if step.get("name") == "Mutate the named paths or the changed lines")
    (tmp_path / "python").write_text("#!/usr/bin/env bash\necho mutated\n")
    (tmp_path / "python").chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", run["run"]],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "MUTATION_BASE": "dev", "MUTATION_PATHS": paths},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert result.stdout == "::error::Give every name to mutate on one line.\n"


@pytest.mark.feature("focused-tests-proof-keeps-one-verdict-job-named-tests")
def test_the_tests_proof_keeps_one_single_job_named_tests_as_its_verdict() -> None:
    jobs = _workflow()["jobs"]
    assert [key for key, job in jobs.items() if job.get("name", key) == "tests"] == ["tests"]
    verdict = jobs["tests"]
    assert "inputs.proof == 'tests'" in verdict["if"]
    assert {"strategy", "continue-on-error"}.isdisjoint(verdict)


@pytest.mark.feature("focused-tests-proof-keeps-one-verdict-job-named-tests")
@pytest.mark.parametrize(
    ("name", "conclusion", "head", "admitted"),
    [
        ("tests", "success", "a" * 40, True),
        ("tests leg 1", "success", "a" * 40, False),
        ("tests (1)", "success", "a" * 40, False),
        ("tests", "failure", "a" * 40, False),
        ("tests", "success", "b" * 40, False),
    ],
)
def test_staged_compatibility_admits_only_a_successful_job_named_exactly_tests(
    name: str, conclusion: str, head: str, admitted: bool
) -> None:
    from scripts.swarm import staged_compatibility
    from scripts.swarm.store import SwarmError

    verdict = _workflow()["jobs"]["tests"]
    job = {"id": 1, "name": name, "status": "completed", "conclusion": conclusion, "head_sha": head}
    proof = {"contracts": [verdict.get("name", "tests")]}

    def read(path: str) -> dict[str, object]:
        return {"total_count": 1, "jobs": [job]}

    if admitted:
        staged_compatibility.contracts(proof, "repos/o/r/actions/runs/1", "a" * 40, read)
    else:
        with pytest.raises(SwarmError, match="missing successful contract jobs: tests$"):
            staged_compatibility.contracts(proof, "repos/o/r/actions/runs/1", "a" * 40, read)


@pytest.mark.feature("focused-tests-proof-keeps-one-verdict-job-named-tests")
def test_the_docker_proof_stays_a_single_job() -> None:
    job = _workflow()["jobs"]["tests-docker"]
    assert holds(job["if"], {"inputs.proof": "tests-docker", "needs.gate-wait.result": "skipped"})
    assert not holds(job["if"], {"inputs.proof": "tests", "needs.gate-wait.result": "skipped"})
    assert {"strategy", "continue-on-error"}.isdisjoint(job)


@pytest.mark.feature("proofs-shallow-checkout-without-base")
def test_focused_proofs_check_out_shallow_unless_they_compare_history() -> None:
    workflow = _workflow()
    full_history = workflow[True]["workflow_dispatch"]["inputs"]["full_history"]
    assert full_history["type"] == "boolean"
    assert full_history["required"] is False
    assert full_history["default"] is False
    jobs = workflow["jobs"]
    job = jobs["tests-docker"]
    for given in (job["with"]["command"], jobs["tests-leg"]["steps"][-1]["with"]["context"]):
        assert '"history": ${{ toJSON(inputs.full_history) }}' in given
    checkout = next(step for step in job["steps"] if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["fetch-depth"] == "${{ fromJSON(inputs.context).history && '0' || '1' }}"
    names = [step.get("name") for step in job["steps"]]
    history = job["steps"][names.index("Refuse a named test that does not exist") + 1]
    assert history["name"] == "Fetch the history selected tests read"
    assert history["env"]["FULL_HISTORY"] == "${{ fromJSON(inputs.context).history }}"
    assert not [step for step in job["steps"] if "GH_TOKEN" in step.get("env", {})]
    assert jobs["operations-receipts"]["steps"][0]["with"]["fetch-depth"] == 0
    assert jobs["operations-cpu"]["steps"][0]["with"] == {"path": "head"}


@pytest.mark.feature("proofs-shallow-checkout-without-base")
def test_history_proofs_keep_their_pinned_coverage_and_operations_base_trees() -> None:
    jobs = _workflow()["jobs"]
    for proof in ("operations-receipts", "operations-cpu"):
        checkouts = [step for step in jobs[proof]["steps"] if step.get("uses") == "actions/checkout@v4"]
        assert len(checkouts) == 2
        assert checkouts[0]["with"]["path"] == "head"
        assert '"base": ${{ toJSON(inputs.base) }}' in jobs[proof]["with"]["command"]
        assert checkouts[1]["with"] == {
            "ref": "${{ fromJSON(inputs.context).base == 'origin/dev' && 'dev' || fromJSON(inputs.context).base }}",
            "path": "base",
        }


@pytest.mark.feature("proofs-shallow-checkout-without-base")
@pytest.mark.parametrize(
    ("selected", "shallow", "fetched"),
    [
        ("tests/test_focus.py", "true", True),
        ("tests/history/test_parser.py::test_namespaces_help_and_refusals_equal_recorded_base", "true", True),
        ("tests/test_plain.py tests/history", "true", True),
        ("tests/test_plain.py", "true", False),
        ("tests/test_focus.py tests/history", "false", False),
    ],
)
def test_focused_proofs_fetch_full_history_only_for_selected_tests_that_read_it(
    selected: str, shallow: str, fetched: bool, tmp_path: Path
) -> None:
    step = next(
        s
        for s in _workflow()["jobs"]["tests-docker"]["steps"]
        if s.get("name") == "Fetch the history selected tests read"
    )
    (tmp_path / "tests/history").mkdir(parents=True)
    shutil.copy(_ROOT / "tests/swarm_ledger/test_focus_release_cost.py", tmp_path / "tests/test_focus.py")
    shutil.copy(_ROOT / "tests/swarm/test_parser_equivalence.py", tmp_path / "tests/history/test_parser.py")
    shutil.copy(Path(__file__), tmp_path / "tests/test_plain.py")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "git-calls"
    calls.touch()
    git = bin_dir / "git"
    git.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{calls}"\n'
        f'[[ "$*" != "rev-parse --is-shallow-repository" ]] || echo {shallow}\n'
    )
    git.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "TEST_PATHS": selected,
            "FULL_HISTORY": "false",
            "GITHUB_SHA": "a" * 40,
            "HISTORY_READS": step["env"]["HISTORY_READS"],
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Checkout history: shallow={shallow}, full_history=false" in result.stdout
    branches = "+refs/heads/dev:refs/remotes/origin/dev +refs/heads/main:refs/remotes/origin/main"
    fetch = f"fetch --no-tags --unshallow --filter=blob:none origin {'a' * 40} {branches}"
    assert (fetch in calls.read_text().splitlines()) is fetched
    assert ("-f full_history=true" in result.stdout) is (shallow == "true" and not fetched)


_FETCH_BOUND = "timeout --kill-after=5s 90s"


def _fetch_history(
    tmp_path: Path, failures: int, said: str, code: int, history_complete_after_try: int = 0
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    step = next(
        s
        for s in _workflow()["jobs"]["tests-docker"]["steps"]
        if s.get("name") == "Fetch the history selected tests read"
    )
    (tmp_path / "tests").mkdir()
    shutil.copy(_ROOT / "tests/swarm/test_parser_equivalence.py", tmp_path / "tests/test_reader.py")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    calls.touch()
    stubs = {
        "git": (
            f'tries=$(grep -c "^git fetch" "{calls}" || true)\n'
            'if [[ "$1" == rev-parse ]]; then\n'
            f"  if (( {history_complete_after_try} && tries >= {history_complete_after_try} )); then echo false; else echo true; fi\n"
            "  exit 0\n"
            "fi\n"
            f'echo "git $*" >> "{calls}"\n'
            f"(( tries < {failures} )) || exit 0\n"
            f'[[ -z "{said}" ]] || echo "{said} $((tries + 1))" >&2\n'
            f"exit {code}\n"
        ),
        "sleep": f'echo "sleep $*" >> "{calls}"\n',
        "timeout": f'echo "timeout $1 $2" >> "{calls}"\nshift 2\nexec "$@"\n',
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}")
        (bin_dir / name).chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "TEST_PATHS": "tests/test_reader.py",
            "FULL_HISTORY": "false",
            "GITHUB_SHA": "a" * 40,
            "HISTORY_READS": step["env"]["HISTORY_READS"],
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    return result, calls.read_text().splitlines()


@pytest.mark.feature("focused-tests-history-fetch-retries")
def test_a_history_fetch_that_fails_once_is_tried_again_and_names_the_try_that_worked(tmp_path: Path) -> None:
    result, calls = _fetch_history(tmp_path, failures=1, said="fatal: Could not resolve host", code=128)
    assert result.returncode == 0, result.stdout + result.stderr
    fetches = [call for call in calls if call.startswith("git fetch")]
    assert len(fetches) == 2
    assert fetches[0] == fetches[1]
    assert calls.count(_FETCH_BOUND) == 2
    assert calls.count("sleep 5") == 1
    assert "Try 1 of 3 failed: exit 128, fatal: Could not resolve host 1" in result.stdout
    assert "Try 2 of 3 worked." in result.stdout


@pytest.mark.feature("focused-tests-history-fetch-retries")
@pytest.mark.parametrize(
    ("said", "code", "last"),
    [
        ("fatal: Could not resolve host", 128, "exit 128, fatal: Could not resolve host 3"),
        ("", 124, "exit 124, no output"),
    ],
)
def test_a_history_fetch_that_always_fails_ends_red_with_the_last_error_after_three_tries(
    said: str, code: int, last: str, tmp_path: Path
) -> None:
    result, calls = _fetch_history(tmp_path, failures=9, said=said, code=code)
    assert result.returncode == code, result.stdout + result.stderr
    assert len([call for call in calls if call.startswith("git fetch")]) == 3
    assert calls.count(_FETCH_BOUND) == 3
    assert calls.count("sleep 5") == 2
    errors = [line for line in result.stdout.splitlines() if line.startswith("::error")]
    assert errors == [f"::error title=History fetch failed::No try of 3 worked. Last: {last}"]
    assert not re.search(r"Try \d of 3 worked", result.stdout)


@pytest.mark.feature("focused-tests-history-fetch-retries")
def test_a_history_fetch_retry_leaves_out_unshallow_once_the_history_is_complete(tmp_path: Path) -> None:
    result, calls = _fetch_history(
        tmp_path, failures=1, said="error: cannot lock ref", code=1, history_complete_after_try=1
    )
    assert result.returncode == 0, result.stdout + result.stderr
    fetches = [call for call in calls if call.startswith("git fetch")]
    assert ["--unshallow" in fetch for fetch in fetches] == [True, False]
    assert fetches[0].replace(" --unshallow", "") == fetches[1]


@pytest.mark.parametrize(
    ("paths", "code"),
    [
        ("tests/test_a.py tests/test_b.py::test_c", 0),
        ("", 1),
        ("tests/test_a.py\ntests/test_b.py", 1),
        ("tests/../hooks", 1),
        ("hooks/test_a.py", 1),
    ],
)
def test_a_focused_proof_is_red_unless_every_test_path_is_on_one_line_under_tests(
    paths: str, code: int, tmp_path: Path
) -> None:
    step = next(
        s for s in _workflow()["jobs"]["tests-docker"]["steps"] if s.get("name") == "Require explicit test paths"
    )
    (tmp_path / "tests").mkdir()
    for name in ("test_a.py", "test_b.py"):
        (tmp_path / "tests" / name).touch()
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={**os.environ, "TEST_PATHS": paths},
        cwd=tmp_path,
        capture_output=True,
    )
    assert result.returncode == code, result.stdout + result.stderr


def test_a_focused_proof_sizes_pytest_workers_from_the_cpu_quota() -> None:
    step = next(s for s in _workflow()["jobs"]["tests-docker"]["steps"] if s.get("name") == "Run selected tests")
    lines = [line.strip() for line in step["run"].splitlines() if "workers" in line]
    assert len(lines) == 2
    assert lines[0] == "workers=$(python -m scripts.ci_cpu_quota)"
    assert lines[1].startswith('"${limit[@]}" python -c ')
    assert lines[1].endswith(
        '"${paths[@]}" -v -n "$workers" --dist loadgroup -p tests.flake_ledger "${plugins[@]}" --tb=short 2>&1 | tee "$log" || status=$?'
    )


@pytest.mark.parametrize(
    ("log", "exit_code", "code"),
    [
        ("INTERNALERROR> Traceback (most recent call last):\n=== no tests ran in 0.50s ===\n", 0, 1),
        ("[gw0] PASSED tests/test_a.py::test_a\nINTERNALERROR> KeyError\n=== 1 passed in 0.50s ===\n", 0, 1),
        ("=== no tests ran in 0.50s ===\n", 0, 1),
        ("=== 3 skipped in 0.10s ===\n", 0, 1),
        ("collecting ...\n", 0, 1),
        ("=== 2 passed in 1.20s ===\n", 0, 0),
        ("[gw0] [ 50%] PASSED tests/test_a.py::test_a[INTERNALERROR> KeyError]\n=== 1 passed in 0.20s ===\n", 0, 0),
        ("=== 2 passed, 1 skipped, 3 warnings in 75.32s (0:01:15) ===\n", 0, 0),
        ("\x1b[32m=== \x1b[32m\x1b[1m2 passed\x1b[0m\x1b[32m in 1.20s\x1b[0m\x1b[32m ===\x1b[0m\n", 0, 0),
        ("=== 1 failed, 2 passed in 1.20s ===\n", 1, 1),
        ("=== 2 passed in 1.20s ===\n", 3, 3),
    ],
)
def test_a_focused_proof_is_red_unless_a_test_completed_without_an_internal_error(
    log: str, exit_code: int, code: int, tmp_path: Path
) -> None:
    step = next(s for s in _workflow()["jobs"]["tests-docker"]["steps"] if s.get("name") == "Run selected tests")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "pytest.log").write_text(log)
    stub = bin_dir / "python"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'[[ "$1" != -c ]] || {{ cat "{tmp_path / "pytest.log"}"; exit {exit_code}; }}\n'
        '[[ "$1 $2" != "-m scripts.ci_cpu_quota" ]] || { echo 2; exit 0; }\n'
        f'exec "{sys.executable}" "$@"\n'
    )
    stub.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "TEST_PATHS": "tests/test_a.py",
            "TEST_LEG": "",
            "RUNNER_TEMP": str(tmp_path),
        },
        cwd=_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert (tmp_path / "focused-proof.log").read_text() == log
    assert ("::error title=Focused proof::" in result.stdout) == (code == 1 and exit_code == 0)


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
@pytest.mark.parametrize(
    ("log", "code"),
    [
        ("2 workers [3 items]\n=== 3 skipped in 0.10s ===\n", 0),
        ("2 workers [3 items]\n=== 2 skipped, 1 passed in 0.10s ===\n", 0),
        ("2 workers [3 items]\nINTERNALERROR> KeyError\n=== 3 skipped in 0.10s ===\n", 1),
        ("2 workers [0 items]\n=== no tests ran in 0.10s ===\n", 1),
    ],
)
def test_a_leg_whose_every_case_skipped_stays_green_and_records_its_cases(log: str, code: int, tmp_path: Path) -> None:
    step = next(s for s in _workflow()["jobs"]["tests-docker"]["steps"] if s.get("name") == "Run selected tests")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "pytest.log").write_text(log)
    stub = bin_dir / "python"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'[[ "$1" != -c ]] || {{ cat "{tmp_path / "pytest.log"}"; exit 0; }}\n'
        '[[ "$1 $2" != "-m scripts.ci_cpu_quota" ]] || { echo 2; exit 0; }\n'
        f'exec "{sys.executable}" "$@"\n'
    )
    stub.chmod(0o755)
    reports = tmp_path / "proof-reports"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "TEST_PATHS": "tests/test_memory_postgres_parity.py",
            "TEST_LEG": "2",
            "GITHUB_RUN_ATTEMPT": "1",
            "PROOF_REPORT_DIR": str(reports),
            "RUNNER_TEMP": str(tmp_path),
        },
        cwd=_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert json.loads((reports / "focused-leg-2.json").read_text())["paths"] == ["tests/test_memory_postgres_parity.py"]


def test_the_proof_outcome_names_why_a_run_proved_nothing(tmp_path, capsys):
    from scripts import ci_proof_outcome

    green = tmp_path / "green.log"
    green.write_text("=== 1 xfailed, 1 xpassed in 0.20s ===\n")
    crashed = tmp_path / "crashed.log"
    crashed.write_text("INTERNALERROR> worker gw0 crashed\n=== 1 passed in 0.20s ===\n")
    assert ci_proof_outcome.main([str(green)]) == 0
    assert capsys.readouterr().out == ""
    assert ci_proof_outcome.main([str(crashed)]) == 1
    assert capsys.readouterr().out == "::error title=Focused proof::pytest raised an internal error.\n"
    assert ci_proof_outcome.verdict("=== 4 deselected in 0.10s ===") == "No selected test completed."


@pytest.mark.parametrize(
    ("line", "head"),
    [
        ("=== 2 passed in 1.20s ===", "2 passed"),
        ("  == 3 passed, 1 failed in 75.32s (0:01:15) ==  ", "3 passed, 1 failed"),
        ("=== 2 passed in a in 1.00s ===", "2 passed in a"),
        ("=== XX in 1.00s ===", "XX"),
        ("=== 1 passed in tests/x ===", None),
        ("2 passed in 1.20s ===", None),
        ("=== 2 passed in 1.20s", None),
        ("=== FAILURES ===", None),
    ],
)
def test_the_proof_outcome_reads_only_pytest_summary_lines(line, head):
    from scripts import ci_proof_outcome

    assert ci_proof_outcome.summary(line) == head


@pytest.mark.parametrize(
    ("log", "reason"),
    [
        ("\x1b[32m=== \x1b[1m2 passed\x1b[0m\x1b[32m in 1.20s ===\x1b[0m\n", None),
        ("\x1b[31mINTERNALERROR> boom\x1b[0m\n=== 2 passed in 1.20s ===\n", "pytest raised an internal error."),
        ("[gw3] INTERNALERROR> boom\n=== 2 passed in 1.20s ===\n", "pytest raised an internal error."),
        ("=== 1 passed in 1.00s ===\n=== no tests ran in 1.00s ===\n", "No selected test completed."),
        ("=== 2 skipped, 1 passed in 1.00s ===\n", None),
    ],
)
def test_the_proof_outcome_reads_colored_and_worker_output(log, reason):
    from scripts import ci_proof_outcome

    assert ci_proof_outcome.verdict(log) == reason


def test_the_proof_outcome_reads_a_log_with_undecodable_bytes(tmp_path):
    from scripts import ci_proof_outcome

    log = tmp_path / "proof.log"
    log.write_bytes(b"\xff\xfe output\n=== 1 passed in 0.10s ===\n")
    assert ci_proof_outcome.main([str(log)]) == 0


@pytest.mark.parametrize(
    "paths", ["tests/missing.py", "tests/missing.py::test_case", "tests/existing.py tests/missing.py"]
)
def test_a_focused_proof_refuses_missing_paths_before_setup(paths: str, tmp_path: Path) -> None:
    steps = _workflow()["jobs"]["tests-docker"]["steps"]
    index = next(i for i, step in enumerate(steps) if step.get("name") == "Require explicit test paths")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/existing.py").touch()
    result = subprocess.run(
        ["bash", "-e", "-c", steps[index]["run"]],
        env={**os.environ, "TEST_PATHS": paths},
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "does not exist" in result.stdout
    assert index < next(i for i, step in enumerate(steps) if step.get("uses", "").startswith("actions/setup-python@"))


@pytest.mark.parametrize("paths", ["tests/missing.py tests/other.py", "tests/existing.py::test_case tests/missing.py"])
def test_focused_proof_names_every_missing_path_before_setup(paths: str, tmp_path: Path) -> None:
    steps = _workflow()["jobs"]["tests-docker"]["steps"]
    index = next(i for i, step in enumerate(steps) if step.get("name") == "Require explicit test paths")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/existing.py").touch()
    result = subprocess.run(
        ["bash", "-e", "-c", steps[index]["run"]],
        env={**os.environ, "TEST_PATHS": paths},
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    for path in paths.split():
        if "existing" not in path:
            assert f"Test path {path} does not exist." in result.stdout
    assert index < next(i for i, step in enumerate(steps) if step.get("uses", "").startswith("actions/setup-python@"))
    assert index < next(i for i, step in enumerate(steps) if step.get("name") == "Install dependencies")


@pytest.mark.parametrize(
    ("paths", "existing_only", "code", "selected"),
    [
        ("tests/existing.py::test_case", "false", 0, None),
        ("tests/missing.py tests/existing.py::test_case tests/other.py", "true", 0, "tests/existing.py::test_case"),
        ("tests/missing.py tests/other.py", "true", 1, None),
        ("tests/existing.py tests/missing.py", "false", 1, None),
        ("tests/existing.py hooks/missing.py", "true", 1, None),
    ],
)
def test_focused_proof_runs_only_existing_requests_when_explicitly_asked(
    paths: str, existing_only: str, code: int, selected: str | None, tmp_path: Path
) -> None:
    step = next(
        s for s in _workflow()["jobs"]["tests-docker"]["steps"] if s.get("name") == "Require explicit test paths"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/existing.py").touch()
    output = tmp_path / "github-env"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={**os.environ, "TEST_PATHS": paths, "EXISTING_ONLY": existing_only, "GITHUB_ENV": str(output)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result.stdout + result.stderr
    if selected is None:
        assert not output.exists()
    else:
        assert output.read_text() == f"TEST_PATHS={selected}\n"
        assert "::warning::Test path tests/missing.py does not exist." in result.stdout
        assert "::warning::Test path tests/other.py does not exist." in result.stdout


def test_proofs_reuse_selected_mutation_and_smoke_execution():
    workflow = _workflow()
    jobs = workflow["jobs"]
    for proof, reusable in (
        ("semgrep", "semgrep"),
        ("worker-image", "swarm-node-smoke"),
        ("swarm-image", "swarm-smoke"),
        ("brain-smoke", "brain-smoke"),
        ("helm-kind", "helm-kind"),
    ):
        job = jobs[proof]
        assert job["uses"] == f"./.github/workflows/{reusable}.yml"
        assert job["if"] == f"inputs.proof == '{proof}'"
        assert "steps" not in job
        assert "needs" not in job
        assert not job.get("continue-on-error", False)
        if proof == "semgrep":
            assert job["with"] == {"base": "${{ inputs.base }}"}


def test_a_nested_report_with_workflow_command_text_stays_out_of_the_log(tmp_path):
    planted = "tests/test_plant.py::test_case[##[error]planted]"
    junit = tmp_path / "source-7.xml"
    junit.write_text(
        '<testsuites><testsuite tests="3" failures="1" errors="0" skipped="1">'
        f'<testcase name="{planted}" time="1.5"><failure message="##[error]planted"/></testcase>'
        "</testsuite></testsuites>"
    )
    result = subprocess.CompletedProcess([], 1, stdout=f"FAILED {planted}\n", stderr="::error::nested\n")
    summary = nested_report(result, junit)
    assert summary == (
        "nested pytest exited 1; tests 3 failures 1 errors 0 skipped 1; "
        f"read source-7.xml and source-7.log in the {REPORT_ARTIFACT} artifact"
    )
    kept = (tmp_path / "source-7.log").read_text() == f"FAILED {planted}\n::error::nested\n"
    assert kept, "the report log lost the nested output"
    assert nested_report(subprocess.CompletedProcess([], 2, stdout="", stderr=""), tmp_path / "missing.xml") == (
        f"nested pytest exited 2; no junit report; read missing.xml and missing.log in the {REPORT_ARTIFACT} artifact"
    )


def test_focused_proofs_upload_every_nested_report() -> None:
    steps = _workflow()["jobs"]["tests-docker"]["steps"]
    run = next(s for s in steps if s.get("name") == "Run selected tests")
    upload = next(s for s in steps if s.get("name") == "Retain nested proof reports")
    assert steps.index(upload) == steps.index(run) + 1
    assert run["env"]["PROOF_REPORT_DIR"] == "${{ runner.temp }}/proof-reports"
    assert upload["if"] == "always()"
    assert upload["uses"] == "./.github/actions/retry-upload"
    assert upload["with"]["name"].endswith(f" || '{REPORT_ARTIFACT}' }}}}")
    assert upload["with"]["path"] == run["env"]["PROOF_REPORT_DIR"]


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_the_tests_plan_checks_the_paths_before_it_splits_them_into_legs() -> None:
    jobs = _workflow()["jobs"]
    plan = jobs["tests-plan"]
    assert (plan["if"], plan["timeout-minutes"]) == ("inputs.proof == 'tests' && contains(inputs.tests, ' ')", 15)
    assert "needs" not in plan
    assert plan["env"] == {
        "TEST_PATHS": "${{ fromJSON(inputs.context).paths }}",
        "EXISTING_ONLY": "${{ fromJSON(inputs.context).existing }}",
    }
    assert '"paths": ${{ toJSON(inputs.tests) }}' in plan["with"]["command"]
    assert '"existing": ${{ toJSON(inputs.existing_only) }}' in plan["with"]["command"]
    assert [step.get("name", step.get("uses")) for step in plan["steps"]] == [
        "actions/checkout@v4",
        "Require explicit test paths",
        "actions/setup-python@v5",
        "Refuse a named test that does not exist",
        "Split the requested tests into legs by recorded durations",
        "Pass on that the admission put this job on a home machine",
    ]
    assert plan["steps"][1] == next(
        s for s in jobs["tests-docker"]["steps"] if s.get("name") == plan["steps"][1]["name"]
    )
    assert plan["steps"][-2] == {
        "name": "Split the requested tests into legs by recorded durations",
        "id": "plan",
        "shell": "bash -e {0}",
        "env": {"PROOF_KIND": "${{ github.event.inputs.proof }}"},
        "run": "python -m scripts.ci_proof_legs plan",
    }
    assert composite(plan)["outputs"] == {
        "authoritative": {"value": "${{ steps.admitted.outputs.authoritative }}"},
        "matrix": {"value": "${{ steps.plan.outputs.matrix }}"},
        "paths": {"value": "${{ steps.plan.outputs.paths }}"},
    }


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_each_leg_runs_its_planned_paths_with_the_focused_steps_and_its_own_artifacts() -> None:
    jobs = _workflow()["jobs"]
    leg, shared = jobs["tests-leg"], jobs["tests-docker"]
    assert leg["name"] == "tests leg ${{ matrix.leg }}"
    assert (leg["needs"], leg["timeout-minutes"]) == ("tests-plan", 15)
    assert leg["strategy"] == {"fail-fast": False, "matrix": "${{ fromJSON(needs.tests-plan.outputs.matrix) }}"}
    assert (shared["env"]["TEST_PATHS"], shared["env"]["TEST_LEG"]) == (
        "${{ fromJSON(inputs.context).paths }}",
        "${{ fromJSON(inputs.context).leg }}",
    )
    assert (
        '"paths": ${{ toJSON(matrix.paths || inputs.tests) }}, "leg": ${{ toJSON(matrix.leg) }}'
        in (leg["steps"][-1]["with"]["context"])
    )
    uploads = {
        step["name"]: step["with"]["name"]
        for step in shared["steps"]
        if step.get("uses", "").startswith(("./.github/actions/retry-upload", "actions/upload-artifact"))
    }
    held = "fromJSON(inputs.context).leg"
    assert uploads == {
        "Retain the optional proof's head measurement": f"coverage-loss-head-${{{{ {held} }}}}",
        "Retain nested proof reports": (
            f"${{{{ {held} && format('proof-reports-leg-{{0}}-attempt-{{1}}', {held}, github.run_attempt) "
            "|| 'proof-reports' }}"
        ),
        "Retain focused browser screenshots": (
            f"${{{{ {held} && format('focused-browser-screenshots-leg-{{0}}', {held}) "
            "|| 'focused-browser-screenshots' }}"
        ),
    }


@pytest.mark.feature("proof-legs-share-one-admission")
@pytest.mark.parametrize(
    ("proof", "answer", "starts"),
    [
        ("tests", "true", True),
        ("tests", "", False),
        ("tests", "false", False),
        ("mutation", "true", False),
    ],
)
def test_a_proof_leg_starts_only_on_the_good_answer_of_the_one_admission(proof: str, answer: str, starts: bool) -> None:
    leg = _workflow()["jobs"]["tests-leg"]
    assert "uses" not in leg
    assert leg["needs"] == "tests-plan"
    assert not re.search(r"\b(always|cancelled|failure)\s*\(", leg["if"])
    condition = leg["if"].replace("inputs.proof", repr(proof))
    assert resolve(f"${{{{ {condition} }}}}", {"tests-plan.authoritative": answer}) is starts


@pytest.mark.feature("proof-legs-share-one-admission")
@pytest.mark.parametrize(("job", "home"), [("tests-leg", "anton-oss-batch"), ("tests", "anton-oss-light")])
@pytest.mark.parametrize(
    ("asked", "trusted"),
    [
        *((asked, True) for asked in TRUSTED_EVENTS),
        *((asked, False) for asked in UNTRUSTED_EVENTS),
        (event("workflow_dispatch", actor="stranger"), False),
    ],
)
def test_each_start_after_the_plan_asks_again_who_started_it(
    job: str, home: str, asked: dict[str, Any], trusted: bool
) -> None:
    runner = _workflow()["jobs"][job]["runs-on"]
    assert "needs." not in runner
    assert resolve(runner, **asked) == (home if trusted else "ubuntu-latest")


@pytest.mark.feature("proof-legs-share-one-admission")
@pytest.mark.parametrize(
    ("machine", "answer", "code"), [("self-hosted", "authoritative=true\n", 0), ("github-hosted", "", 1)]
)
def test_the_tests_plan_passes_on_the_good_answer_from_a_home_machine_and_is_red_on_any_other(
    tmp_path: Path, machine: str, answer: str, code: int
) -> None:
    [step] = [step for step in _workflow()["jobs"]["tests-plan"]["steps"] if step.get("id") == "admitted"]
    assert "if" not in step
    output = tmp_path / "output"
    output.touch()
    environ = {**os.environ, "RUNNER_ENVIRONMENT": machine, "GITHUB_OUTPUT": str(output)}
    ran = subprocess.run(["bash", "-e", "-c", step["run"]], env=environ, capture_output=True, text=True)
    assert (ran.returncode, output.read_text()) == (code, answer)
    assert ("::error" in ran.stdout) is bool(code)


@pytest.mark.feature("proof-legs-share-one-admission")
def test_a_proof_leg_runs_the_shared_steps_on_the_dispatched_commit_with_a_read_only_token() -> None:
    leg = _workflow()["jobs"]["tests-leg"]
    assert leg["permissions"] == {"contents": "read"}
    assert "secrets." not in json.dumps(leg)
    checkout, run = leg["steps"]
    assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
    shared = ".github/jobs/proofs/focused-tests"
    assert run["uses"] == f"./{shared}"
    given = json.loads(re.sub(r"\$\{\{.*?\}\}", "null", run["with"]["context"]))
    read = set(re.findall(r"fromJSON\(inputs\.context\)\.([a-z]+)", (_ROOT / shared / "action.yml").read_text()))
    assert set(given) == read


@pytest.mark.feature("focused-tests-proof-runs-parallel-legs")
def test_the_tests_verdict_grades_every_leg_record_and_republishes_their_reports() -> None:
    verdict = _workflow()["jobs"]["tests"]
    assert (verdict["needs"], verdict["timeout-minutes"]) == (["tests-one", "tests-plan", "tests-leg"], 15)
    download, grade, publish = verdict["steps"][2:]
    assert download["uses"] == "actions/download-artifact@v8.0.2"
    assert download["with"] == {"pattern": "proof-reports-leg-*", "path": "${{ runner.temp }}/proof-reports"}
    assert grade["run"] == 'python -m scripts.ci_proof_legs verdict "$RUNNER_TEMP/proof-reports"'
    assert grade["env"] == {
        "PLAN_RESULT": "${{ needs.tests-one.result == 'skipped' && needs.tests-plan.result || 'success' }}",
        "LEGS_RESULT": "${{ needs.tests-one.result == 'skipped' && needs.tests-leg.result || needs.tests-one.result }}",
        "MATRIX": (
            "${{ needs.tests-plan.outputs.matrix || "
            """format('{{"include":[{{"leg":1,"paths":{0}}}]}}', toJSON(inputs.tests)) }}"""
        ),
        "REQUESTED": "${{ needs.tests-plan.outputs.paths || inputs.tests }}",
    }
    assert (publish["if"], publish["uses"]) == ("always()", "actions/upload-artifact@v4")
    assert (publish["with"]["name"], publish["with"]["path"]) == (REPORT_ARTIFACT, download["with"]["path"])


@pytest.mark.feature("proof-legs-share-one-admission")
@pytest.mark.parametrize("admitted", ["tests-plan", "tests-one"])
@pytest.mark.parametrize(
    ("proof", "answer", "cancelled", "starts"),
    [
        ("tests", "true", False, True),
        ("tests", "true", True, False),
        ("tests", "", False, False),
        ("tests", "false", False, False),
        ("mutation", "true", False, False),
    ],
)
def test_the_verdict_starts_after_any_leg_result_but_only_on_the_good_answer_of_the_one_admission(
    admitted: str, proof: str, answer: str, cancelled: bool, starts: bool
) -> None:
    verdict = _workflow()["jobs"]["tests"]
    assert "uses" not in verdict
    condition = verdict["if"].replace("inputs.proof", repr(proof)).replace("cancelled()", str(cancelled))
    assert "needs.tests-leg" not in condition
    assert resolve(condition, {f"{admitted}.authoritative": answer}) is starts


@pytest.mark.feature("proof-legs-share-one-admission")
@pytest.mark.parametrize(
    ("paths", "admitted"),
    [
        ("tests/test_a.py", ["tests-one"]),
        ("", ["tests-one"]),
        ("tests/test_a.py tests/test_b.py", ["tests-plan"]),
    ],
)
def test_a_tests_proof_asks_for_one_admission_and_one_path_needs_no_plan(paths: str, admitted: list[str]) -> None:
    jobs = yaml.safe_load((_ROOT / ".github/workflows/proofs.yml").read_text())["jobs"]
    names = [name for name in ("tests-one", "tests-plan", "tests-leg", "tests") if "uses" in jobs[name]]
    several = "contains(inputs.tests, ' ')"
    asks = [
        name
        for name in names
        if holds(
            jobs[name]["if"].replace(several, str(" " in paths).lower()),
            {"inputs.proof": "tests", "needs.gate-wait.result": "skipped"},
        )
    ]
    assert asks == admitted


@pytest.mark.feature("proof-legs-share-one-admission")
def test_a_proof_of_one_path_runs_it_as_its_only_leg_in_the_admitted_job() -> None:
    one, docker = _workflow()["jobs"]["tests-one"], _workflow()["jobs"]["tests-docker"]
    assert one["needs"] == "gate-wait"
    assert one["with"]["pool"] == "batch"
    assert one["with"]["command"] == docker["with"]["command"].replace('"leg": null', '"leg": 1')


@pytest.mark.feature("proof-legs-share-one-admission")
@pytest.mark.parametrize(
    ("one", "legs", "told"),
    [("success", "skipped", ("success", "success")), ("failure", "skipped", ("success", "failure"))]
    + [("skipped", result, ("success", result)) for result in ("success", "failure", "cancelled")],
)
def test_the_verdict_grades_the_one_leg_or_the_planned_legs(one: str, legs: str, told: tuple[str, str]) -> None:
    [grade] = [step for step in _workflow()["jobs"]["tests"]["steps"] if "ci_proof_legs" in step.get("run", "")]
    results = {
        "needs.tests-one.result": one,
        "needs.tests-plan.result": "success" if one == "skipped" else "skipped",
        "needs.tests-leg.result": legs,
    }
    assert (
        interpolate(grade["env"]["PLAN_RESULT"], results),
        interpolate(grade["env"]["LEGS_RESULT"], results),
    ) == told
    alone = re.search(r"format\('(.*)', toJSON\(inputs\.tests\)\)", grade["env"]["MATRIX"])
    assert alone
    path = 'tests/test_a.py::test_b["x"]'
    assert json.loads(alone[1].format(json.dumps(path))) == {"include": [{"leg": 1, "paths": path}]}


@pytest.mark.feature("proof-legs-share-one-admission")
@pytest.mark.parametrize(
    ("machine", "answer", "code"), [("self-hosted", "authoritative=true\n", 0), ("github-hosted", "", 1)]
)
def test_the_focused_steps_of_a_tests_proof_refuse_a_machine_the_admission_did_not_give(
    tmp_path: Path, machine: str, answer: str, code: int
) -> None:
    steps = _workflow()["jobs"]["tests-docker"]["steps"]
    [step] = [step for step in steps if step.get("id") == "admitted"]
    assert step["if"] == "github.event.inputs.proof == 'tests' || github.event.inputs.proof == 'landing'"
    assert not [found for found in steps[: steps.index(step)] if "uses" in found]
    output = tmp_path / "output"
    output.touch()
    environ = {**os.environ, "RUNNER_ENVIRONMENT": machine, "GITHUB_OUTPUT": str(output)}
    ran = subprocess.run(["bash", "-e", "-c", step["run"]], env=environ, capture_output=True, text=True)
    assert (ran.returncode, output.read_text()) == (code, answer)


@pytest.mark.feature("proof-legs-share-one-admission")
def test_the_verdict_grades_the_dispatched_commit_with_a_read_only_token_and_no_secret() -> None:
    verdict = _workflow()["jobs"]["tests"]
    assert verdict["permissions"] == {"contents": "read"}
    assert "secrets." not in json.dumps(verdict)
    assert verdict["steps"][0]["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}


def test_the_sandbox_proof_groups_share_the_suite_evenly():
    from pytest_split.algorithms import Algorithms

    durations = json.loads((_ROOT / ".test_durations").read_text())
    untimed = [f"tests/test_untimed.py::test_{index}" for index in range(len(durations) // 20)]
    items = [SimpleNamespace(nodeid=nodeid) for nodeid in [*durations, *untimed]]
    groups = Algorithms[SPLIT_ALGORITHM].value(8, items, durations)
    counts = [len(group.selected) for group in groups]
    seconds = [group.duration for group in groups]
    assert max(counts) <= 1.5 * min(counts), counts
    assert max(seconds) <= 1.1 * sum(seconds) / len(seconds), seconds


def test_an_untimed_test_counts_as_its_own_file_mean():
    from tests.split_fallback import file_mean_durations

    durations = {
        "tests/test_slow.py::test_a": 30.0,
        "tests/test_slow.py::test_b": 50.0,
        "tests/test_fast.py::test_a": 0.1,
    }
    nodeids = [*durations, "tests/test_slow.py::test_new", "tests/test_other.py::test_new"]
    filled = file_mean_durations(nodeids, durations)
    assert filled["tests/test_slow.py::test_new"] == 40.0
    assert "tests/test_other.py::test_new" not in filled
    assert {nodeid: filled[nodeid] for nodeid in durations} == durations


def test_the_sandbox_proof_loads_the_file_mean_fallback():
    import ast

    tree = ast.parse((_ROOT / "tests/mutation_sandbox_input_proof.py").read_text())
    pairs = {
        (first.value, second.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.List)
        for first, second in zip(node.elts, node.elts[1:])
        if isinstance(first, ast.Constant) and isinstance(second, ast.Constant)
    }
    assert ("-p", "tests.split_fallback") in pairs


def _setup_history(workspace: Path, *versions: str) -> list[str]:
    git = ["git", "-C", str(workspace), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    revisions: list[str] = []
    for version in versions:
        for path in _STATS_SETUP:
            (workspace / path).parent.mkdir(parents=True, exist_ok=True)
            (workspace / path).write_text(version)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", version], check=True)
        head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
        revisions.append(head.stdout.strip())
    return revisions


def _select_setup(workspace: Path, variant: str, base: str) -> subprocess.CompletedProcess[str]:
    step = next(
        step
        for step in _workflow()["jobs"]["mutation-stats"]["steps"]
        if step.get("name") == "Select the measured workflow setup implementation"
    )
    assert f"setup=({' '.join(_STATS_SETUP)})" in step["run"]
    env = {
        **os.environ,
        "MUTATION_STATS_VARIANT": variant,
        "MUTATION_STATS_BASE": base,
        "GITHUB_ENV": str(workspace.parent / "github.env"),
    }
    return subprocess.run(["bash", "-e", "-c", step["run"]], cwd=workspace, env=env, capture_output=True, text=True)


@pytest.mark.feature("mutation-stats-proof-before-leg")
@pytest.mark.parametrize(("variant", "code"), [("before", 1), ("after", 0)])
def test_the_before_leg_refuses_setup_files_equal_to_head(tmp_path: Path, variant: str, code: int) -> None:
    workspace = tmp_path / "repository"
    workspace.mkdir()
    (head,) = _setup_history(workspace, "merged")
    result = _select_setup(workspace, variant, head)
    assert result.returncode == code, result.stdout + result.stderr
    assert ("match HEAD" in result.stdout) is (variant == "before")


@pytest.mark.feature("mutation-stats-proof-before-leg")
def test_the_before_leg_selects_merge_base_setup_files_that_differ(tmp_path: Path) -> None:
    workspace = tmp_path / "repository"
    workspace.mkdir()
    base, _ = _setup_history(workspace, "before", "after")
    result = _select_setup(workspace, "before", base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert [(workspace / path).read_text() for path in _STATS_SETUP] == ["before"] * len(_STATS_SETUP)
    assert (tmp_path / "github.env").read_text() == f"MUTATION_STATS_SETUP_REF={base}\n"


@pytest.mark.feature("mutation-stats-proof-current-tests")
def test_the_statistics_proof_lists_the_tests_that_reach_its_source_now(tmp_path: Path) -> None:
    from tests.mutation_stats_probe import SOURCE, current_selection

    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_other.py").write_text("import json\n")
    first = tests / "test_first.py"
    first.write_text("from scripts import ci_gate_queue\n")
    assert current_selection(tmp_path) == {SOURCE: ["tests/test_first.py"]}
    first.rename(tests / "test_renamed.py")
    assert current_selection(tmp_path) == {SOURCE: ["tests/test_renamed.py"]}
