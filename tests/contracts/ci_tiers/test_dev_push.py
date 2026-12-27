"""A push to dev runs a short set, publishes the dev images and starts the gate; the gate alone runs the full suite and
promotes."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_lanes as lanes
from scripts import ci_runner_trust
from tests import mutation_run
from tests.carried_jobs import is_carried, view
from tests.test_ci_anton_runners import TRUSTED_EVENTS, UNTRUSTED_EVENTS, event, resolve

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
ON_DEV = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
SHORT = {"base", "lint", "tick-pattern-tree", "type-gate-tree", "docs", "private-words", "select", "tests"}
LEG = ".github/jobs/proofs/focused-tests"
PRIVATE_WORDS = "Keep internal addresses, identifiers and private keywords out of the changed public docs"
IMAGES = {
    "swarm-image": "swarm-image/publish",
    "worker-image": "swarm-node-image/image",
    "hive-worker-image": "hive-worker/kind",
}
MOVED = {
    "feature-suite",
    "hierarchy-cpu",
    "power-cut",
    "tick-scale",
    "tick-pattern-tree",
    "sonar-after-unit",
    "refresh-durations",
    "mutation-start",
    "flake-budget",
    "coverage-baseline",
    "promotion-ready",
    "promote",
}


def _workflow(name: str) -> dict[Any, Any]:
    path = WORKFLOWS / name
    assert path.is_file(), f"{name} does not exist"
    return yaml.safe_load(path.read_text())


def _events(workflow: dict[Any, Any]) -> dict[str, Any]:
    return workflow["on"] if "on" in workflow else workflow[True]


def _needs(job: dict[str, Any]) -> set[str]:
    found = job.get("needs", [])
    return {found} if isinstance(found, str) else set(found)


@pytest.mark.feature("dev-push-runs-the-short-set")
def test_a_push_to_dev_starts_the_short_set_and_not_the_full_suite() -> None:
    assert "push" not in _events(_workflow("test.yml"))
    dev = _workflow("dev-push.yml")
    assert _events(dev) == {"push": {"branches": ["dev"]}}
    jobs = dev["jobs"]
    assert jobs["short"]["uses"] == "./.github/workflows/dev-short.yml"
    assert set(_events(_workflow("dev-short.yml"))) == {"workflow_call"}
    assert set(_workflow("dev-short.yml")["jobs"]) == SHORT
    assert _needs(jobs["short-set"]) == {"short"}
    assert jobs["short-set"]["if"] == "${{ always() && needs.short.result != 'cancelled' }}"
    assert set(jobs) == {"short", "short-set", "reserve", "gate", "hive-worker-contracts", *IMAGES}


@pytest.mark.feature("dev-push-runs-the-short-set")
def test_one_short_run_tests_at_a_time_and_only_the_newest_push_waits() -> None:
    dev = _workflow("dev-push.yml")
    assert dev["jobs"]["short"]["concurrency"] == {
        "group": "dev-push-short-${{ github.ref }}",
        "queue": "single",
        "cancel-in-progress": False,
    }
    assert dev["concurrency"]["group"] == "dev-push-${{ github.run_id }}"
    assert [name for name, job in _workflow("dev-short.yml")["jobs"].items() if "concurrency" in job] == []


@pytest.mark.feature("dev-push-runs-the-short-set")
@pytest.mark.parametrize(("trigger", "retries"), [("push", ["--reruns", "2"]), ("workflow_dispatch", [])])
def test_a_short_leg_retries_a_failing_test_as_the_gate_does_and_a_proof_never(
    tmp_path: Path, trigger: str, retries: list[str]
) -> None:
    steps = yaml.safe_load((ROOT / LEG / "action.yml").read_text())["runs"]["steps"]
    [run] = [step["run"] for step in steps if step.get("name") == "Run selected tests"]
    [unit] = [
        step["run"] for step in _workflow("test.yml")["jobs"]["unit"]["steps"] if "--reruns" in step.get("run", "")
    ]
    assert " --reruns 2 " in unit
    stub = tmp_path / "python"
    stub.write_text(f'#!/usr/bin/env bash\n[[ "$2" != pytest ]] || echo "$@" > "{tmp_path}/asked"\necho 2\n')
    stub.chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path), "GITHUB_EVENT_NAME": trigger}
    subprocess.run(["bash", "-e", "-c", run], env={**env, "TEST_PATHS": "tests/test_a.py"}, check=True)
    asked = (tmp_path / "asked").read_text().split()
    assert asked[: 3 + len(retries)] == ["-m", "pytest", "tests/test_a.py", *retries]
    assert ("--reruns" in asked) is bool(retries)


@pytest.mark.feature("dev-push-tests-a-change-that-reaches-every-test")
@pytest.mark.parametrize(
    ("short", "scope", "tests", "green"),
    [
        ("success", "selected", "success", True),
        ("success", "none", "skipped", True),
        ("success", "full", "skipped", False),
        ("success", "", "skipped", False),
        ("success", "selected", "skipped", False),
        ("success", "none", "", False),
        ("failure", "selected", "failure", False),
        ("failure", "selected", "success", False),
        ("failure", "none", "skipped", False),
    ],
)
def test_only_a_documentation_change_passes_the_short_set_without_a_test(
    short: str, scope: str, tests: str, green: bool
) -> None:
    [step] = [
        step
        for step in _workflow("dev-push.yml")["jobs"]["short-set"]["steps"]
        if step.get("name") == "Require every short check"
    ]
    needs = {"short": {"result": short, "outputs": {"scope": scope, "tests": tests}}}
    ran = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={**os.environ, "NEEDS": json.dumps(needs)},
        capture_output=True,
        text=True,
    )
    assert (ran.returncode == 0) is green, ran.stderr
    outputs = _events(_workflow("dev-short.yml"))["workflow_call"]["outputs"]
    assert {name: output["value"] for name, output in outputs.items()} == {
        "scope": "${{ jobs.select.outputs.scope }}",
        "tests": "${{ jobs.tests.result }}",
    }


@pytest.mark.feature("dev-push-tests-a-change-that-reaches-every-test")
def test_the_short_run_asks_the_selector_for_its_short_form() -> None:
    steps = yaml.safe_load((ROOT / ".github/jobs/dev-push/select/action.yml").read_text())["runs"]["steps"]
    [select] = [step for step in steps if step.get("id") == "select"]
    [line] = [line for line in select["run"].splitlines() if "scripts.ci_select" in line]
    assert "--short" in line.split()


@pytest.mark.feature("dev-push-keeps-the-coverage-record")
@pytest.mark.parametrize(
    ("held", "kept", "key"),
    [
        ([], [], ""),
        (["7.zip"], ["7.zip"], "key=dep-records-7\n"),
        (["7.zip", "9.zip", "12.zip"], ["12.zip", "9.zip"], "key=dep-records-12\n"),
    ],
)
def test_the_selector_keeps_its_newest_records_for_the_next_push(
    tmp_path: Path, held: list[str], kept: list[str], key: str
) -> None:
    steps = yaml.safe_load((ROOT / ".github/jobs/dev-push/select/action.yml").read_text())["runs"]["steps"]
    [select] = [step for step in steps if step.get("id") == "select"]
    [trim] = [step for step in steps if step.get("id") == "records"]
    [restore] = [step for step in steps if step.get("id") == "restored"]
    [save] = [step for step in steps if step.get("uses", "").startswith("actions/cache/save@")]
    assert restore["with"]["path"] == save["with"]["path"] == "~/dep-records"
    assert restore["with"]["restore-keys"] == "dep-records-"
    assert save["with"]["key"] == "${{ steps.records.outputs.key }}"
    assert "steps.restored.outputs.cache-matched-key" in save["if"]
    assert 'export DEP_RECORDS="$HOME/dep-records"' in select["run"]
    assert steps.index(restore) < steps.index(select) < steps.index(trim) < steps.index(save)
    folder = tmp_path / "dep-records"
    if held:
        folder.mkdir()
    for name in held:
        (folder / name).touch()
    output = tmp_path / "output"
    output.touch()
    environ = {**os.environ, "HOME": str(tmp_path), "GITHUB_OUTPUT": str(output)}
    subprocess.run(["bash", "-e", "-c", trim["run"]], check=True, env=environ, cwd=tmp_path)
    assert sorted(path.name for path in folder.glob("*")) == sorted(kept)
    assert output.read_text() == key


@pytest.mark.feature("dev-images-follow-the-short-set")
def test_only_a_green_short_set_publishes_the_dev_images() -> None:
    jobs = _workflow("dev-push.yml")["jobs"]
    round_job = jobs["dev-images"]
    assert _needs(round_job) == {"short-set"}
    assert (
        round_job["if"]
        == "${{ !cancelled() && needs.short-set.result == 'success' && needs.short-set.outputs.publish == 'true' }}"
    )
    assert round_job["uses"] == "./.github/workflows/dev-image-round.yml"
    assert round_job["concurrency"] == {
        "group": "dev-image-round",
        "queue": "single",
        "cancel-in-progress": False,
    }
    assert round_job["permissions"] == {"contents": "read", "packages": "write"}
    assert set(round_job["secrets"]) == {"TCC_CI_CLIENT_ID", "TCC_CI_APP_PRIVATE_KEY"}
    round_workflow = _workflow("dev-image-round.yml")
    assert set(_events(round_workflow)) == {"workflow_call"}
    image_jobs = round_workflow["jobs"]
    assert set(image_jobs) == {*IMAGES, "hive-worker-contracts"}
    assert "concurrency" not in round_workflow
    for name, recipe in IMAGES.items():
        image = image_jobs[name]
        assert "concurrency" not in image, name
        assert _needs(image) == ({"hive-worker-contracts"} if name == "hive-worker-image" else set())
        assert image["uses"] == "the-cloud-clockwork/agentihooks/.github/workflows/protected-execution.yml@main"
        assert f'"job": "{recipe}"' in image["with"]["command"], name
        assert image["permissions"] == {"contents": "read", "packages": "write"}
        assert image["secrets"] == round_job["secrets"]
    assert not _needs(image_jobs["hive-worker-contracts"])
    assert "concurrency" not in image_jobs["hive-worker-contracts"]
    [publish] = [step for step in jobs["short-set"]["steps"] if step.get("id") == "publish"]
    assert publish["run"] == 'python3 -m scripts.ci_gate_dispatch publish --head "$GITHUB_SHA"'
    assert jobs["short-set"]["steps"][0]["name"] == "Require every short check"
    for name in ("swarm-image.yml", "swarm-node-image.yml", "hive-worker.yml"):
        assert "push" not in _events(_workflow(name)), name


@pytest.mark.feature("dev-images-follow-the-short-set")
def test_a_push_that_selects_no_test_still_publishes_and_starts_the_gate() -> None:
    jobs = _workflow("dev-push.yml")["jobs"]
    after = {"short"}
    while found := {name for name, job in jobs.items() if name not in after and _needs(job) & after}:
        after |= found
    assert after - {"short"} == {"short-set", "gate", "hive-worker-contracts", *IMAGES}
    for name in after - {"short"}:
        assert jobs[name]["if"].startswith(("${{ always() && ", "${{ !cancelled() && ")), name


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_the_short_run_starts_the_gate_with_the_app_token() -> None:
    gate = _workflow("dev-push.yml")["jobs"]["gate"]
    assert _needs(gate) == {"short-set"}
    assert gate["if"] == "${{ !cancelled() && needs.short-set.result == 'success' }}"
    [mint] = [step for step in gate["steps"] if "create-github-app-token" in step.get("uses", "")]
    assert mint["with"]["permission-actions"] == "write"
    start = gate["steps"][-1]
    assert start["run"] == 'python -m scripts.ci_gate_dispatch start --head "$GITHUB_SHA"'
    assert start["env"] == {"GH_TOKEN": f"${{{{ steps.{mint['id']}.outputs.token }}}}"}


@pytest.mark.feature("gate-reserved-at-the-push")
def test_a_push_reserves_its_gate_at_once_and_a_failure_of_it_never_reddens_the_round() -> None:
    jobs = _workflow("dev-push.yml")["jobs"]
    reserve, gate = jobs["reserve"], jobs["gate"]
    assert not {"needs", "if"} & reserve.keys()
    own = {"group": "dev-push-reserve-${{ github.ref }}", "queue": "max", "cancel-in-progress": False}
    assert [name for name, job in jobs.items() if job.get("concurrency") == own] == ["reserve"]
    assert not any("reserve" in _needs(job) for job in jobs.values())
    assert all(step["continue-on-error"] is True for step in reserve["steps"])
    checkout, mint, send = [{**step, "continue-on-error": None} for step in reserve["steps"]]
    given = [
        {**step, "continue-on-error": None} for step in gate["steps"] if "setup-python" not in step.get("uses", "")
    ]
    assert [checkout, mint] == given[:2]
    assert send["run"] == 'python3 -m scripts.ci_gate_dispatch reserve --head "$GITHUB_SHA"'
    assert send["env"] == given[2]["env"]
    assert send["timeout-minutes"] < reserve["timeout-minutes"]


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_one_gate_runs_at_a_time_and_only_the_newest_waits() -> None:
    concurrency = _workflow("test.yml")["concurrency"]
    assert concurrency == lanes.with_dispatch_lanes(lanes.RESERVED_GATE_CONCURRENCY)
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


@pytest.mark.feature("gate-statistics-leave-runners-to-dev-pushes")
def test_the_gates_statistics_parts_take_at_most_twelve_runners_at_once() -> None:
    strategy = mutation_run.jobs()["mutation-stats"]["strategy"]
    assert strategy["max-parallel"] == 12
    assert strategy["matrix"] == {"part": "${{ fromJSON(needs.mutation-plan.outputs.stats_parts) }}"}


@pytest.mark.feature("gate-runs-on-dev-one-at-a-time")
def test_every_job_the_dev_push_had_runs_on_the_gate() -> None:
    jobs = _workflow("test.yml")["jobs"]
    assert MOVED <= set(jobs)
    for name in MOVED:
        assert ON_DEV in jobs[name]["if"], name
    for name in ("lint", "lint-actions", "semgrep", "test-count", "collect", "type-gate", "docs"):
        assert "github.event_name != 'workflow_dispatch' || needs.admission.result == 'success'" in jobs[name]["if"]
    assert ON_DEV in _workflow("promote.yml")["jobs"]["promote"]["if"]


@pytest.mark.feature("gate-grades-since-the-last-promotion")
def test_the_gate_refuses_a_base_that_compares_nothing() -> None:
    [_, admit] = _workflow("test.yml")["jobs"]["admission"]["steps"]
    assert admit["env"]["GATE_BASE"] == "${{ inputs.base }}"
    assert '"$GATE_BASE" == "${GATE_HEAD:-$GITHUB_SHA}"' in admit["run"]
    assert "^[0-9a-f]{40}$" in admit["run"]
    assert _workflow("test.yml")["jobs"]["hierarchy-cpu"]["with"] == {"base": "${{ inputs.base }}"}


@pytest.mark.feature("gate-reuses-the-short-runs-type-gate")
def test_the_gate_and_the_short_run_key_the_tree_type_gate_alike() -> None:
    short = view(_workflow("dev-short.yml")["jobs"]["type-gate-tree"])
    gate = _workflow("test.yml")["jobs"]["type-gate-tree"]
    steps = [{key: value for key, value in step.items() if key != "shell"} for step in short["steps"]]
    assert steps[0]["with"].pop("ref") == "${{ github.sha }}"
    assert gate["steps"][0]["with"].pop("ref") == "${{ github.event.inputs.head || github.sha }}"
    assert steps == gate["steps"]
    assert any(step.get("uses") == "./.github/actions/input-key" for step in steps)


@pytest.mark.feature("gate-reuses-the-short-runs-docs-and-tick-pattern")
@pytest.mark.parametrize("name", ["docs", "tick-pattern-tree"])
def test_the_gate_reuses_a_docs_build_and_a_tick_pattern_pass_only_of_its_own_commit(name: str) -> None:
    short = view(_workflow("dev-short.yml")["jobs"][name])
    gate = _workflow("test.yml")["jobs"][name]
    given = {}
    for home, job in (("short", short), ("gate", gate)):
        [key] = [step for step in job["steps"] if step.get("uses") == "./.github/actions/input-key"]
        given[home] = key["with"]
    assert given == {
        "short": {"job": name, "environment": "commit=${{ github.sha }}"},
        "gate": {"job": name, "environment": "commit=${{ github.event.inputs.head || github.sha }}"},
    }


@pytest.mark.feature("dev-push-runs-the-short-set")
def test_the_short_checks_run_behind_the_protected_executor_and_the_other_jobs_take_the_home_choice() -> None:
    dev, checks = _workflow("dev-push.yml"), _workflow("dev-short.yml")
    for name in SHORT - {"base", "tests"}:
        assert is_carried(checks["jobs"][name]), name
    direct = {name: job["runs-on"] for name, job in (dev["jobs"] | checks["jobs"]).items() if "runs-on" in job}
    light = dict.fromkeys(("base", "short-set", "reserve", "gate"), ci_runner_trust.home("light"))
    assert direct == {**light, "tests": ci_runner_trust.home("standard")}
    assert lanes.problems(dev) == lanes.problems(checks) == []


@pytest.mark.feature("dev-push-legs-share-one-admission")
@pytest.mark.parametrize(
    ("scope", "answer", "starts"),
    [
        ("selected", "true", True),
        ("selected", "", False),
        ("selected", "false", False),
        ("none", "true", False),
        ("", "", False),
    ],
)
def test_a_leg_starts_only_on_the_good_answer_of_the_one_admission(scope: str, answer: str, starts: bool) -> None:
    leg = _workflow("dev-short.yml")["jobs"]["tests"]
    assert "uses" not in leg
    assert _needs(leg) == {"select"}
    assert not re.search(r"\b(always|cancelled|failure)\s*\(", leg["if"])
    given = {"select.scope": scope, "select.authoritative": answer}
    assert resolve(f"${{{{ {leg['if']} }}}}", given) is starts


@pytest.mark.feature("dev-push-legs-share-one-admission")
@pytest.mark.parametrize(
    ("asked", "runner"),
    [
        *((asked, "anton-oss") for asked in TRUSTED_EVENTS),
        *((asked, "ubuntu-latest") for asked in UNTRUSTED_EVENTS),
        (event("push", triggering="stranger", ref="refs/heads/dev"), "ubuntu-latest"),
        (event("push", actor="stranger", ref="refs/heads/dev"), "ubuntu-latest"),
    ],
)
def test_each_start_of_a_leg_asks_again_who_started_it(asked: dict[str, Any], runner: str) -> None:
    leg = _workflow("dev-short.yml")["jobs"]["tests"]
    assert "needs." not in leg["runs-on"]
    assert resolve(leg["runs-on"], **asked) == runner


@pytest.mark.feature("dev-push-legs-share-one-admission")
@pytest.mark.parametrize(("machine", "answer"), [("self-hosted", "authoritative=true\n"), ("github-hosted", "")])
def test_the_selection_passes_on_the_good_answer_only_from_a_home_machine(
    tmp_path: Path, machine: str, answer: str
) -> None:
    assert is_carried(_workflow("dev-short.yml")["jobs"]["select"])
    action = yaml.safe_load((ROOT / ".github/jobs/dev-push/select/action.yml").read_text())
    assert action["outputs"]["authoritative"]["value"] == "${{ steps.admitted.outputs.authoritative }}"
    [step] = [step for step in action["runs"]["steps"] if step.get("id") == "admitted"]
    assert "if" not in step
    output = tmp_path / "output"
    output.touch()
    environ = {**os.environ, "RUNNER_ENVIRONMENT": machine, "GITHUB_OUTPUT": str(output)}
    subprocess.run(["bash", "-e", "-c", step["run"]], check=True, env=environ)
    assert output.read_text() == answer


@pytest.mark.feature("dev-push-legs-share-one-admission")
def test_a_leg_runs_the_shared_steps_on_the_pushed_commit_with_a_read_only_token() -> None:
    leg = _workflow("dev-short.yml")["jobs"]["tests"]
    assert leg["permissions"] == {"contents": "read"}
    assert "secrets." not in json.dumps(leg)
    checkout, run = leg["steps"]
    assert checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
    assert run["uses"] == f"./{LEG}"
    given = json.loads(re.sub(r"\$\{\{.*?\}\}", "null", run["with"]["context"]))
    read = set(re.findall(r"fromJSON\(inputs\.context\)\.([a-z]+)", (ROOT / LEG / "action.yml").read_text()))
    assert set(given) == read


@pytest.mark.feature("own-jobs-run-at-home")
@pytest.mark.parametrize(
    ("file", "job", "command"),
    [
        ("dev-short.yml", "base", ["ci_gate_dispatch", "--help"]),
        ("dev-push.yml", "short-set", ["ci_gate_dispatch", "--help"]),
        ("dev-push.yml", "gate", ["ci_gate_dispatch", "--help"]),
        ("dev-push.yml", "reserve", ["ci_gate_dispatch", "--help"]),
        ("swarm-dev-images.yml", "batch", ["swarm_dev_images", "release-tags", "2.0.0"]),
    ],
)
def test_a_home_job_beside_the_short_checks_downloads_only_the_files_it_runs(
    tmp_path: Path, file: str, job: str, command: list[str]
) -> None:
    steps = _workflow(file)["jobs"][job]["steps"]
    [checkout] = [step["with"] for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert checkout["sparse-checkout-cone-mode"] is False
    assert checkout.get("filter") == ("tree:0" if "fetch-depth" in checkout else None)
    for listed in checkout["sparse-checkout"].split():
        source, target = ROOT / listed.strip("/"), tmp_path / listed.strip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy(source, target)
    ran = subprocess.run(
        [sys.executable, "-m", f"scripts.{command[0]}", *command[1:]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_ACTIONS": "true"},
        capture_output=True,
        text=True,
    )
    assert ran.returncode == 0, ran.stderr


@pytest.mark.feature("dev-push-selects-from-the-last-green-short-run")
def test_the_selection_starts_at_once_and_finds_the_last_green_short_run_in_every_commit() -> None:
    jobs = _workflow("dev-short.yml")["jobs"]
    assert _needs(jobs["select"]) == set()
    assert set(json.loads(jobs["select"]["with"]["command"])) == {"job", "minutes"}
    assert jobs["select"]["permissions"] == jobs["base"]["permissions"]
    steps = yaml.safe_load((ROOT / ".github/jobs/dev-push/select/action.yml").read_text())["runs"]["steps"]
    checkout, lookup = jobs["base"]["steps"]
    assert steps[1] == {**checkout, "with": {**checkout["with"], "path": "history"}}
    assert steps[2] == {**lookup, "shell": "bash -e {0}", "working-directory": "history"}
    given = {step["name"]: step["env"]["BASE"] for step in steps if "BASE" in step.get("env", {})}
    assert given == dict.fromkeys(
        ("Reach the base", "Select the tests the change reaches"), "${{ steps.base.outputs.base }}"
    )


@pytest.mark.feature("dev-push-runs-the-short-set")
@pytest.mark.parametrize("job", ["docs", "lint", "private-words", "select"])
@pytest.mark.parametrize(("age", "reached"), [(1, 3), (4, 6)])
def test_the_short_jobs_fetch_recent_history_and_all_of_dev_only_for_an_older_base(
    tmp_path: Path, job: str, age: int, reached: int
) -> None:
    steps = yaml.safe_load((ROOT / f".github/jobs/dev-push/{job}/action.yml").read_text())["runs"]["steps"]
    assert steps[0]["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 300, "persist-credentials": False}
    [reach] = [step for step in steps if step.get("name") == "Reach the base"]
    source = "steps.base.outputs.base" if job == "select" else "fromJSON(inputs.context).base"
    assert reach["env"] == {"BASE": f"${{{{ {source} }}}}"}

    def git(folder: Path, *args: str) -> str:
        return subprocess.check_output(["git", "-C", str(folder), *args], text=True).strip()

    remote, clone = tmp_path / "remote", tmp_path / "clone"
    git(tmp_path, "init", "-q", "-b", "dev", str(remote))
    git(remote, "config", "user.email", "test@example.com")
    git(remote, "config", "user.name", "test")
    for number in range(6):
        git(remote, "commit", "-q", "--allow-empty", "-m", str(number))
    git(remote, "branch", "other")
    head, base = git(remote, "rev-parse", "HEAD"), git(remote, "rev-parse", f"HEAD~{age}")
    git(tmp_path, "init", "-q", str(clone))
    git(clone, "remote", "add", "origin", remote.as_uri())
    git(clone, "fetch", "-q", "--no-tags", "--depth=3", "origin", f"+{head}:refs/remotes/origin/dev")
    git(clone, "checkout", "-q", head)
    environment = {**os.environ, "BASE": base, "GITHUB_SHA": head}
    subprocess.run(["bash", "-e", "-c", reach["run"]], cwd=clone, env=environment, check=True)
    assert git(clone, "merge-base", base, "HEAD") == base
    assert git(clone, "rev-list", "--count", "HEAD") == str(reached)
    assert git(clone, "for-each-ref", "--format=%(refname)") == "refs/remotes/origin/dev"


@pytest.mark.feature("dev-push-checks-private-words")
def test_the_private_words_reach_one_job_of_a_dev_push_alone() -> None:
    word = "DOCS_SANITY_KEYWORDS"
    dev, short = _workflow("dev-push.yml"), _workflow("dev-short.yml")
    assert _events(short)["workflow_call"]["secrets"][word] == {"required": False}
    held = "${{ secrets." + word + " }}"
    assert [name for name, job in dev["jobs"].items() if word in json.dumps(job)] == ["short"]
    assert dev["jobs"]["short"]["secrets"][word] == held
    assert [name for name, job in short["jobs"].items() if word in json.dumps(job)] == ["private-words"]
    job = short["jobs"]["private-words"]
    assert job["with"]["recipe"] == "job_docs"
    assert job["secrets"][word] == held
    steps = view(job)["steps"]
    assert [step["name"] for step in steps if word in json.dumps(step)] == [PRIVATE_WORDS]


@pytest.mark.feature("dev-push-checks-private-words")
@pytest.mark.parametrize(
    ("changes", "code", "out"),
    [
        ({"docs/a page.md": "fine\nsee QuokkaHost here\n"}, 1, "docs/a page.md:2: keyword\n"),
        ({"README.md": "quokkahost\n"}, 1, "README.md:1: keyword\n"),
        ({"docs/held.md": "quokkahost\nquokkahost\n"}, 1, "docs/held.md:1: keyword\ndocs/held.md:2: keyword\n"),
        ({"docs/held.md": "quokkahost, reworded\n"}, 0, ""),
        ({"docs/clean.md": "fine\n", "docs/gone.md": None}, 0, ""),
        ({"docs/gone.md": None}, 0, "No public page changed\n"),
        ({"scripts/tool.py": "quokkahost\n"}, 0, "No public page changed\n"),
        (
            {
                "docs/new.md": "quokkahost\n",
                "scripts/docs_sanity.py": "",
                "tests/DOCS_SANITY_BASELINE.json": '{"docs/new.md": {"keyword": 1}}',
            },
            1,
            "docs/new.md:1: keyword\n",
        ),
    ],
)
def test_a_changed_public_page_with_a_private_word_is_red_and_the_word_stays_hidden(
    tmp_path: Path, changes: dict[str, str | None], code: int, out: str
) -> None:
    steps = view(_workflow("dev-short.yml")["jobs"]["private-words"])["steps"]
    [scan] = [step for step in steps if step.get("name") == PRIVATE_WORDS]
    repo, runner = tmp_path / "repo", tmp_path / "runner"
    runner.mkdir()

    def commit(files: dict[str, str | None]) -> str:
        for name, text in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                path.unlink()
            else:
                path.write_text(text)
        identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), *identity, "commit", "-q", "-m", "change"], check=True)
        return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    base = commit(
        {
            "docs/gone.md": "fine\n",
            "docs/held.md": "quokkahost\n",
            "docs/untouched.md": "quokkahost\n",
            "scripts/docs_sanity.py": (ROOT / "scripts/docs_sanity.py").read_text(),
            "tests/DOCS_SANITY_BASELINE.json": '{"docs/held.md": {"keyword": 1}}',
        }
    )
    commit(changes)

    def run(words: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "BASE": base, "RUNNER_TEMP": str(runner), "DOCS_SANITY_KEYWORDS": words}
        command = ["bash", "-e", "-c", scan["run"]]
        return subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True)

    ran = run("quokkahost")
    assert (ran.returncode, ran.stdout) == (code, out), ran.stderr
    assert "quokkahost" not in (ran.stdout + ran.stderr).lower()
    unarmed = run("")
    assert unarmed.returncode == 0, unarmed.stderr
    assert unarmed.stdout.startswith("No public page changed" if out.startswith("No") else "::warning::")
