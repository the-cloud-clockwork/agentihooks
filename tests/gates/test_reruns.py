import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.gates import Call, Gate, Who, denied, entry
from scripts.gates.budget import Budget
from scripts.gates.log import swarm_home
from scripts.gates.reruns import RerunBudget, Target, exempt, gh_jobs, refusal, targets
from scripts.gates.verdicts import Verdicts

ME = Who(name="engineer@1-1", swarm="demo", lane="eng", task="t1")
HEAD = "a" * 40
FAILED = [{"head_sha": HEAD, "conclusion": "failure", "runner_name": "GitHub Actions 3"}]
NO_RUNNER = [
    {"head_sha": HEAD, "conclusion": "success", "runner_name": "GitHub Actions 1"},
    {"head_sha": HEAD, "conclusion": "cancelled", "runner_name": ""},
    {"head_sha": HEAD, "conclusion": "cancelled", "runner_name": None},
]


def bash(command):
    return Call("Bash", {"command": command})


def state(tmp_path):
    return Verdicts("demo", "reruns", tmp_path)


def rows(tmp_path):
    path = tmp_path / "demo" / "gates" / "log.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def gate_over(found, seen=None):
    def jobs(target):
        if seen is not None:
            seen.append(target)
        return found[target.run or target.job]

    return RerunBudget(jobs=jobs)


def payload(command: str, tool_use_id: str) -> dict[str, Any]:
    return {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_use_id": tool_use_id,
        "session_id": "engineer-session",
    }


def test_it_is_a_gate_that_ships_enforcing_with_two_reruns():
    gate = RerunBudget()
    assert isinstance(gate, Gate)
    assert (gate.name, gate.default_mode, gate.cap) == ("reruns", "enforce", 2)


def test_it_matches_bash_calls_naming_gh_and_rerun():
    gate = RerunBudget()
    assert gate.matches(bash("gh run rerun 1 --failed"))
    assert not gate.matches(bash("gh run view 1"))
    assert not gate.matches(bash("echo rerun"))
    assert not gate.matches(Call("Read", {"command": "gh run rerun 1"}))


def test_targets_read_the_run_the_job_and_the_repo_of_every_rerun():
    assert list(targets("cd x && gh run rerun 11 --failed; /usr/bin/gh run rerun --job=22 -R o/r")) == [
        Target(run="11"),
        Target(job="22", repo="o/r"),
    ]
    assert list(targets("gh run rerun -j 33 --repo o/r --debug")) == [Target(job="33", repo="o/r")]
    assert list(targets("gh run rerun --job")) == [Target()]
    assert list(targets("gh run view 1; gh pr checks 2; echo gh run rerun")) == []


def test_targets_read_rest_rerun_requests_sent_through_gh_api():
    assert list(
        targets(
            "gh api -X POST repos/o/r/actions/runs/11/rerun-failed-jobs && "
            "gh api --method POST /repos/{owner}/{repo}/actions/runs/12/rerun; "
            "/usr/bin/gh api --method=POST repos/o/r/actions/jobs/22/rerun"
        )
    ) == [Target(run="11", repo="o/r"), Target(run="12", repo="{owner}/{repo}"), Target(job="22", repo="o/r")]
    assert list(targets("gh api repos/o/r/actions/runs/11/jobs; gh api repos/o/r/actions/runs/11")) == []
    assert list(targets("gh api -X POST repos/o/r/actions/jobs/22/rerun-failed-jobs")) == []
    assert list(targets("gh api repos/o/r/actions/runs/13/rerun --method POST")) == [Target(run="13", repo="o/r")]
    assert list(targets("hub api repos/o/r/actions/runs/14/rerun; hub run rerun 15")) == []


def test_rest_reruns_spend_the_same_head_budget_and_are_refused_at_the_cap(tmp_path):
    gate = gate_over({"1": FAILED, "2": FAILED, "3": FAILED})
    commands = [
        "gh run rerun 1 --failed",
        "gh api -X POST repos/o/r/actions/runs/2/rerun-failed-jobs",
        "gh api -X POST repos/o/r/actions/runs/3/rerun",
    ]
    decisions = [gate.decide(bash(command), ME, state(tmp_path)) for command in commands]
    assert [d.allowed for d in decisions] == [True, True, False]
    assert decisions[2].reason == refusal("demo", HEAD, 2)
    assert Budget("demo", "reruns", tmp_path).spent(HEAD, "reruns") == 2


def test_a_third_rerun_on_one_head_is_refused_and_the_second_allowed(tmp_path):
    gate = gate_over({"1": FAILED, "2": FAILED, "3": FAILED})
    decisions = [gate.decide(bash(f"gh run rerun {run} --failed"), ME, state(tmp_path)) for run in "123"]
    assert [d.allowed for d in decisions] == [True, True, False]
    assert decisions[2].reason == refusal("demo", HEAD, 2)


def test_a_rerun_of_jobs_cancelled_without_a_runner_is_allowed_and_not_counted(tmp_path):
    gate = gate_over({"1": FAILED, "2": FAILED, "9": NO_RUNNER})
    for run in "129":
        assert gate.decide(bash(f"gh run rerun {run}"), ME, state(tmp_path)).allowed
    assert len(rows(tmp_path)) == 2


def test_every_counted_rerun_writes_a_count_row(tmp_path):
    gate = gate_over({"1": FAILED})
    gate.decide(bash("gh run rerun 1"), ME, state(tmp_path))
    assert [(r["gate"], r["kind"], r["agent"], r["task"], r["tool"], r["reason"]) for r in rows(tmp_path)] == [
        ("reruns", "count", ME.name, "t1", "Bash", f"CI reruns 1 of 2 on head {HEAD[:12]}")
    ]
    assert Budget("demo", "reruns", tmp_path).spent(HEAD, "reruns") == 1


def test_an_exempt_rerun_does_not_stop_the_next_one_in_the_command_from_counting(tmp_path):
    gate = gate_over({"1": FAILED, "9": NO_RUNNER})
    assert gate.decide(bash("gh run rerun 9 && gh run rerun 1"), ME, state(tmp_path)).allowed
    assert len(rows(tmp_path)) == 1


def test_each_head_has_its_own_budget(tmp_path):
    other = [{**FAILED[0], "head_sha": "b" * 40}]
    gate = gate_over({"1": FAILED, "2": FAILED, "3": other})
    for run in "12":
        gate.decide(bash(f"gh run rerun {run}"), ME, state(tmp_path))
    assert gate.decide(bash("gh run rerun 3"), ME, state(tmp_path)).allowed


def test_two_reruns_in_one_command_both_count(tmp_path):
    gate = gate_over({"1": FAILED, "2": FAILED, "3": FAILED})
    assert gate.decide(bash("gh run rerun 1 && gh run rerun 2"), ME, state(tmp_path)).allowed
    assert not gate.decide(bash("gh run rerun 3"), ME, state(tmp_path)).allowed


@pytest.mark.feature("rerun-budget-counts-admitted-reruns")
def test_released_gives_back_the_rerun_its_call_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    gate = gate_over({"1": FAILED, "2": FAILED})
    for run, call in (("1", "toolu_1"), ("2", "toolu_2")):
        assert gate.decide(Call.from_payload(payload(f"gh run rerun {run}", call)), ME, state(tmp_path)).allowed
    denied.released(payload("gh run rerun 1", "toolu_1"), tmp_path)
    assert Budget("demo", "reruns", tmp_path).spent(HEAD, "reruns") == 1


@pytest.mark.feature("rerun-budget-counts-admitted-reruns")
def test_a_command_the_gate_refuses_at_the_cap_gives_back_its_earlier_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    gate = gate_over({"1": FAILED, "2": FAILED, "3": FAILED})
    assert gate.decide(Call.from_payload(payload("gh run rerun 1", "toolu_1")), ME, state(tmp_path)).allowed
    both = payload("gh run rerun 2 && gh run rerun 3", "toolu_2")
    assert not gate.decide(Call.from_payload(both), ME, state(tmp_path)).allowed
    denied.released(both, tmp_path)
    assert Budget("demo", "reruns", tmp_path).spent(HEAD, "reruns") == 1


@pytest.mark.feature("rerun-budget-counts-admitted-reruns")
def test_released_gives_back_only_the_reruns_of_its_own_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    counted = payload("gh run rerun 1", "toolu_1")
    assert gate_over({"1": FAILED}).decide(Call.from_payload(counted), ME, state(tmp_path)).allowed
    for other in (payload("ls", "toolu_1"), payload("gh run rerun 1", "toolu_9"), payload("gh run rerun 1", "")):
        denied.released(other, tmp_path)
    assert Budget("demo", "reruns", tmp_path).spent(HEAD, "reruns") == 1


@pytest.mark.feature("rerun-budget-counts-admitted-reruns")
def test_a_gate_call_carries_the_tool_use_id_of_its_hook_payload() -> None:
    from scripts.gates import base

    assert base.Call.from_payload(payload("gh run rerun 1", "toolu_1")).tool_use_id == "toolu_1"
    assert base.Call.from_payload({"tool_name": "Bash"}).tool_use_id == ""


@pytest.mark.feature("rerun-budget-counts-admitted-reruns")
def test_a_rerun_panic_refuses_leaves_both_reruns_of_the_head_unspent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import hook_manager
    from hooks.context import blocker_window, conditions, context_recycle, quota_policy
    from scripts.swarm import panic
    from scripts.swarm.health import activity
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
    panic.engage(RedisStore(redis), "demo", "60 errors in the last hour", True, [], 0)
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "ah"))
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path / "ledgers"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", ME.name)
    monkeypatch.setattr(activity, "default_root", lambda: tmp_path)
    gate = gate_over({"5": FAILED})

    def conditions_run_the_reruns_gate(hook: dict[str, Any]) -> None:
        entry.evaluate(gate, Call.from_payload(hook))

    monkeypatch.setattr(conditions, "write_guard", lambda *args: None)
    monkeypatch.setattr(conditions, "pre_effect", conditions_run_the_reruns_gate)
    monkeypatch.setattr(quota_policy, "pretool", lambda *args: (None, None))
    monkeypatch.setattr(hook_manager, "_operator_question", lambda hook: "")
    monkeypatch.setattr(context_recycle, "gate", lambda *args, agent_id="": None)
    monkeypatch.setattr("hooks.context.local_test_guard.check_local_tests", lambda hook: None)
    monkeypatch.setattr("hooks.context.swarm_wait_nudge.check_github_watch", lambda hook: None)
    frozen = blocker_window.FROZEN.format(slug="demo", reason="60 errors in the last hour")
    for call in ("toolu_a", "toolu_b"):
        with pytest.raises(hook_manager.BlockAction) as refused:
            hook_manager.EVENT_HANDLERS["PreToolUse"](payload("gh run rerun 5 --failed", call))
        assert str(refused.value) == frozen
    assert [row["kind"] for row in rows(swarm_home()) if row["gate"] == "reruns"] == ["count", "count"]
    assert Budget("demo", "reruns").spent(HEAD, "reruns") == 0
    assert activity.open_calls("demo", ME.name) == []


@pytest.mark.feature("rerun-budget-counts-admitted-reruns")
def test_a_rerun_the_pre_tool_use_handler_admits_keeps_its_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import hook_manager

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "ah"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "demo")
    gate = gate_over({"5": FAILED})

    def admitted(hook: dict[str, Any]) -> None:
        assert gate.decide(Call.from_payload(hook), ME, Verdicts("demo", "reruns")).allowed

    monkeypatch.setattr(hook_manager, "on_pre_tool_use", admitted)
    for call in ("toolu_a", "toolu_b"):
        hook_manager.EVENT_HANDLERS["PreToolUse"](payload("gh run rerun 5 --failed", call))
    assert Budget("demo", "reruns").spent(HEAD, "reruns") == 2


def test_a_rerun_naming_no_run_or_no_jobs_is_let_through_unread(tmp_path):
    seen = []
    gate = gate_over({"1": []}, seen)
    assert gate.decide(bash("gh run rerun"), ME, state(tmp_path)).allowed
    assert gate.decide(bash("gh run rerun 1"), ME, state(tmp_path)).allowed
    assert seen == [Target(run="1")]
    assert rows(tmp_path) == []


def test_a_session_outside_a_swarm_is_never_read_or_counted(tmp_path):
    gate = RerunBudget(cap=0, jobs=lambda target: pytest.fail("read outside a swarm"))
    assert gate.decide(bash("gh run rerun 1"), Who(), state(tmp_path)).allowed


def test_exempt_only_when_every_unsuccessful_job_was_cancelled_without_a_runner():
    ran = {"conclusion": "cancelled", "runner_name": "GitHub Actions 2"}
    passed = [{"conclusion": c, "runner_name": "r"} for c in ("success", "skipped", "neutral")]
    assert exempt(NO_RUNNER)
    assert not exempt([*NO_RUNNER, ran])
    assert not exempt(FAILED)
    assert not exempt([{"conclusion": None, "runner_name": ""}])
    assert not exempt(passed)
    assert not exempt([])


def test_the_refusal_names_the_spend_the_cap_and_the_way_out():
    assert refusal("demo", HEAD, 2) == (
        f"CI reruns on pull request head {HEAD[:12]} are spent: 2 of 2. Read the failed job's log and push a fix, "
        'or block with agentihooks swarm demo block "<why>"'
    )


def fake_gh(answers):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(answers[argv[2]]), stderr="")

    run.calls = calls
    return run


def test_gh_jobs_reads_a_runs_jobs_in_the_named_or_current_repo():
    run = fake_gh({"repos/{owner}/{repo}/actions/runs/11/jobs?per_page=100": {"jobs": FAILED}})
    assert gh_jobs(Target(run="11"), run=run) == FAILED
    assert run.calls[0][0] == ["gh", "api", "repos/{owner}/{repo}/actions/runs/11/jobs?per_page=100"]
    assert run.calls[0][1] == {"capture_output": True, "text": True, "check": True, "timeout": 8}


def test_gh_jobs_reads_one_job_when_the_rerun_names_a_job():
    run = fake_gh({"repos/o/r/actions/jobs/22": FAILED[0]})
    assert gh_jobs(Target(job="22", repo="o/r"), run=run) == FAILED


def test_gh_jobs_prefers_the_job_over_the_run():
    run = fake_gh({"repos/{owner}/{repo}/actions/jobs/22": FAILED[0]})
    assert gh_jobs(Target(run="11", job="22"), run=run) == FAILED


def test_gh_jobs_reads_nothing_without_a_run_or_a_job():
    assert gh_jobs(Target(), run=lambda *a, **k: pytest.fail("called gh")) == []
