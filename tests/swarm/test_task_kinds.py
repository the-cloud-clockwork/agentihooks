from typing import Any

import pytest

from scripts.swarm import cli, prompt, templates
from scripts.swarm_ledger import ledger_kinds
from tests.helpers.seat import seat_agent
from tests.swarm.close_output import refusal_lines
from tests.swarm.test_cli import env, run  # noqa: F401

KINDS = ("code", "ci", "ops", "troubleshoot", "tune", "research")


def build(**task):
    return prompt.build("sw", "/repo", "eng", "engineer@a1b2c3-0001", {"id": "t1", "title": "x", "phase": "p1", **task})


def test_a_task_without_a_kind_gets_the_code_prompt():
    assert build() == build(kind="code")
    assert "agentihooks swarm sw ready <handoff doc>" in build()


def test_the_prompt_names_the_api_command_in_the_stop_hook_warning():
    assert (
        "A hook blocks your stop while operator events are unhandled or you have gone many "
        "tool calls without an api command."
    ) in build()


def test_each_kind_gets_its_own_prompt():
    texts = {kind: build(kind=kind) for kind in KINDS}
    assert len(set(texts.values())) == len(KINDS)
    assert "ready <handoff doc>" in texts["ci"]
    for kind in ("ops", "tune"):
        assert '--command "<command>" --output "<its output>"' in texts[kind]
        assert "done --pr" not in texts[kind]
    assert '--root-cause "<cause>" --evidence "<what shows it>"' in texts["troubleshoot"]
    assert "--fix <pr or commit url>" in texts["troubleshoot"]
    assert '--filed "<the follow up you proposed>"' in texts["troubleshoot"]
    assert "task add" not in texts["troubleshoot"]
    assert "--finding <link>" in texts["research"]
    for kind, text in texts.items():
        close = "agentihooks swarm sw ready" if kind in ("code", "ci") else "agentihooks swarm sw done"
        assert text.index("agentihooks api --slug sw --as engineer@a1b2c3-0001 leave") < text.index(close)


def test_the_prompt_carries_the_proof_contract():
    text = build(kind="tune", contract={"must": "p99 under 200 ms", "check": "the latency panel", "judge": "master"})
    assert "Proof contract" in text
    assert all(part in text for part in ("p99 under 200 ms", "the latency panel", "master"))


def test_the_prompt_names_post_merge_command_proof():
    assert prompt.contract_lines({"after": "yes"}) == [
        "Proof contract. After merge, record --command and --output before swarm done."
    ]
    assert "After merge, record" not in build(contract={"after": "no"})


def _review_prompt() -> list[str]:
    task = {"id": "r1", "title": "Review pull request 7 of repo", "lane": "review", "kind": "review"}
    return prompt.build("sw", "/repo", "review", "reviewer@a1b2c3-0001", task).splitlines()


@pytest.mark.feature("review-launch-prompt-steps")
def test_a_review_task_gets_the_reviewer_launch_steps() -> None:
    lines = _review_prompt()
    steps = [
        "Work it end to end with the swarm-reviewer skill, then stop. You edit, commit and push nothing:",
        "1. Read the change request your task names with agentihooks forge read <number> --remote <repository url>: "
        "its body, the whole diff, the feature map entries it touches and the code it reaches.",
        "2. Write strict findings whatever the checks say, at least one, each naming the file and line, what breaks, "
        "its evidence and the smallest fix.",
        "3. Post them on the change request with agentihooks review post <change request url> --slug sw "
        '--finding "<finding>", one --finding per finding; a forge post records nothing for done.',
        "4. Leave the crew with agentihooks api --slug sw --as reviewer@a1b2c3-0001 leave, then close the task: "
        "agentihooks swarm sw done --finding <change request url>. The ledger refuses done until review post has "
        "recorded a finding. The swarm then closes this session; stop working.",
    ]
    start = lines.index(steps[0])
    assert lines[start : start + len(steps)] == steps


@pytest.mark.feature("review-launch-prompt-steps")
def test_a_reviewer_that_cannot_finish_blocks_without_a_branch() -> None:
    lines = _review_prompt()
    assert 'If you cannot finish: agentihooks swarm sw block "<plain words naming the blocker>" and stop.' in lines
    assert not any("open a draft pull request" in line for line in lines)


@pytest.mark.feature("review-launch-prompt-steps")
def test_every_lane_template_kind_has_launch_steps() -> None:
    assignable = {*ledger_kinds.KINDS, *templates.DEFAULT_KINDS.values()} - {"workflow"}
    assert assignable <= set(prompt.STEPS)


def _start(env, kind):  # noqa: F811
    store, ledger, _ = env
    ledger.rows["t1"]["kind"] = kind
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(store, ledger, "sw", "t1")
    seat_agent(store, ledger, "sw", "t2")
    return store, ledger


def test_an_ops_task_cannot_be_marked_done_without_command_evidence(env, monkeypatch, capsys):  # noqa: F811
    store, ledger = _start(env, "ops")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")
    assert run("sw", "done") == 1
    assert run("sw", "done", "--command", "kubectl get pods") == 1
    assert "--output" in capsys.readouterr().err
    assert ledger.rows["t1"]["state"] != "done"
    assert [a.state for a in store.agents("sw") if a.name == "engineer@a1b2c3-0001"] != ["finished"]
    assert run("sw", "done", "--command", "kubectl get pods", "--output", "cache-0 Running") == 0
    assert ledger.rows["t1"]["state"] == "done"
    assert ledger.rows["t1"]["proof"] == {"command": "kubectl get pods", "output": "cache-0 Running"}


def test_code_after_merge_done_requires_recorded_proof(env, monkeypatch, capsys):  # noqa: F811
    store, ledger = _start(env, "code")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")
    ledger.rows["t1"].update(contract={"after": "yes"}, pr_url="https://github.com/o/r/pull/9")
    assert run("sw", "done") == 1
    assert "--command" in capsys.readouterr().err
    assert run("sw", "done", "--command", "probe") == 1
    assert "--output" in capsys.readouterr().err
    assert ledger.rows["t1"]["state"] != "done"
    assert run("sw", "done", "--command", "probe", "--output", "ok") == 0
    assert ledger.rows["t1"]["state"] == "done"
    assert ledger.rows["t1"]["proof"] == {"command": "probe", "output": "ok"}


@pytest.mark.parametrize(
    "finding",
    ["my notes", "See https://example.com/artifact", "https://example.com/artifact explains the result", ""],
)
def test_research_done_refusal_explains_the_single_artifact_link(
    env: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    finding: str,
) -> None:
    store, ledger = _start(env, "research")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")
    capsys.readouterr()

    assert cli.main(["sw", "done", "--finding", finding]) == 1

    assert refusal_lines(capsys.readouterr().err) == (
        "swarm: a research task is done only with its proof: "
        "--finding must be a single link to the artifact; put prose in a task comment\n"
    )
    assert ledger.rows["t1"]["state"] == "claimed"
    assert next(a for a in store.agents("sw") if a.name == "engineer@a1b2c3-0001").state != "finished"


def test_troubleshoot_and_research_close_with_their_own_proof(env, monkeypatch):  # noqa: F811
    _, ledger = _start(env, "troubleshoot")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")
    assert run("sw", "done", "--root-cause", "a stale lock", "--evidence", "the lock age in the log") == 1
    args = ("--root-cause", "a stale lock", "--evidence", "the lock age in the log", "--filed", "t9")
    assert run("sw", "done", *args) == 0
    assert ledger.rows["t1"]["proof"]["filed"] == "t9"
    ledger.rows["t2"].update(kind="research", state="claimed")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "ci@a1b2c3-0001")
    assert run("sw", "done", "--finding", "my notes") == 1
    assert run("sw", "done", "--finding", "https://github.com/o/r/issues/4#issuecomment-1") == 0


@pytest.mark.parametrize("kind", KINDS)
def test_the_issue_step_applies_only_where_the_repo_has_issues(kind):
    text = build(kind=kind)
    assert "hasIssuesEnabled" in text
    assert "the ledger task is the spec" in text
    assert "1. Open a GitHub issue" not in text


@pytest.mark.parametrize("kind", ["code", "ci"])
def test_code_kinds_activate_serena_on_the_worktree(kind):
    text = build(kind=kind)
    assert "mcp__serena__activate_project" in text
    assert "replace_symbol_body" in text


@pytest.mark.parametrize("kind", ["code", "ci"])
def test_a_ci_agent_proposes_a_further_bottleneck_as_a_follow_up_and_never_queues_a_task(kind):
    text = prompt.build("sw", "/repo", "ci", "ci@a1b2c3-0001", {"id": "t1", "title": "x", "phase": "p1", "kind": kind})
    assert (
        "Propose a further bottleneck as a follow up: agentihooks api --slug sw --as ci@a1b2c3-0001 followup add"
        in text
    )
    assert "task add" not in text
