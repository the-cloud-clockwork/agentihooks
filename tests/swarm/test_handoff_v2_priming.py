from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import prompt
from scripts.swarm.store import MASTER, RedisStore
from scripts.swarm.tick import tick
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import _handoff_doc, env, run  # noqa: F401
from tests.swarm.test_take_master import taker  # noqa: F401
from tests.swarm.test_tick import FakeRuntime, masters, store, tasks, workers  # noqa: F401

pytestmark = pytest.mark.unit

RECAP = """## Done
- Seam one green, `pytest -k seam_one` 3 passed

## Stopped at
Seam two test red for the expected reason.

## Next
1. Make seam two green; done when its test passes."""


@pytest.mark.parametrize("caller,seat", [("engineer@a1b2c3-0001", "eng-1@sw"), ("master@a1b2c3-0001", "master@sw")])
@pytest.mark.feature("swarm-handoff")
def test_handoff_derives_the_seat_recap_without_another_file(
    env: tuple[RedisStore, Any, Any],  # noqa: F811
    tmp_path: Path,
    caller: str,
    seat: str,
) -> None:
    swarm, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    doc = _handoff_doc(tmp_path)
    assert run("sw", "--as", caller, "handoff", str(doc)) == 0
    (entry,) = swarm.memory.recaps(seat)
    assert (entry["occupant"], entry["task"]) == (caller, "master" if seat == "master@sw" else "t1")
    assert entry["text"] == RECAP


def test_a_legacy_recap_argument_cannot_replace_the_document_recap(
    env: tuple[RedisStore, Any, Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    swarm, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    doc = _handoff_doc(tmp_path)
    assert run("sw", "--as", "engineer@a1b2c3-0001", "handoff", str(doc), "--recap", "unused") == 0
    assert swarm.memory.recaps("eng-1@sw")[0]["text"] == RECAP


@pytest.mark.parametrize("lane", ["eng", "ci", MASTER])
def test_priming_reads_the_envelope_and_ranked_addresses_before_older_recaps(lane: str) -> None:
    handoff = """# Handoff v2
## Intent
Finish the task.
## Done
None
## Stopped at
None
## Decisions and promises
None
## Next
Finish the task.
## Read first
1. workspace:t1/proof What is verified?
2. ledger:sw/tasks/t1 What remains?
<!-- handoff complete -->"""
    task = {
        "id": "t1",
        "title": "task",
        "description": "task",
        "seat": f"{lane}@sw",
        "handoff": handoff,
        "handoff_envelope": {"reason": "quota", "conversation_id": "previous conversation"},
        "recaps": [
            {"occupant": "old", "task": "t1", "text": text}
            for text in ("latest recap contents", "older recap contents")
        ],
    }
    rendered = prompt.build("sw", "/repo", lane, "successor", task)
    envelope = rendered.index('"reason": "quota"')
    assert envelope < rendered.index(prompt.SEAT_BRIEF)
    assert handoff not in rendered
    assert "workspace:t1/proof" not in rendered and "older recap contents" not in rendered
    assert "previous conversation" in rendered


@pytest.mark.parametrize("lane", [MASTER])
def test_a_successor_spawn_receives_the_stored_envelope(
    store: RedisStore,  # noqa: F811
    lane: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ledger, runtime = tasks(("t1", "eng")), FakeRuntime()
    tick("sw", store, ledger, runtime, 1)
    first = masters(store)[0] if lane == MASTER else workers(store)[0]
    continuation = {
        "continue_from": "fresh",
        "remote_branch": "none",
        "remote_head": "none",
        "fresh_reason": "no branch was pushed",
    }
    monkeypatch.setattr("scripts.swarm.tick.reclaim", lambda *args, **kwargs: continuation)
    envelope: dict[str, Any] = {"reason": "recycle", "agent": first.name, "task": first.task, **continuation}
    if lane == MASTER:
        envelope["launch"] = {"profile": "master", "harness": "claude", "model": "claude-opus-5-5", "effort": "high"}
    store.put_handoff("sw", first.task, "document", seat=first.seat, envelope=envelope)
    store.put_agent("sw", replace(first, state="finished"))
    tick("sw", store, ledger, runtime, 2)
    primed = runtime.masters[-1][1] if lane == MASTER else runtime.tasks[-1]
    assert primed["handoff_envelope"] == {**envelope, "launch": {**envelope["launch"], "effort": "xhigh"}}
    assert store.handoff_envelope("sw", first.task) is None


def test_take_master_renders_the_stored_envelope(taker: Any, capsys: pytest.CaptureFixture[str]) -> None:  # noqa: F811
    swarm, _, _, _ = taker
    envelope = {"reason": "operator", "agent": "old master"}
    swarm.put_handoff("sw", MASTER, "master handoff", seat="master@sw", envelope=envelope)
    capsys.readouterr()
    assert run("sw", "take-master") == 0
    rendered = capsys.readouterr().out
    assert rendered.index('"agent": "old master"') < rendered.index(prompt.SEAT_BRIEF)
    assert "master handoff" not in rendered
    assert swarm.handoff_envelope("sw", MASTER) is None


@pytest.mark.parametrize(
    "text",
    [
        "run all tests",
        "run all tests because",
        "run all tests because...",
        "because failures matter",
        "run all tests becauseof failures",
    ],
)
@pytest.mark.feature("swarm-learned-notes")
def test_learned_refuses_a_missing_reason_and_writes_nothing(
    env: tuple[RedisStore, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    text: str,
) -> None:
    swarm, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    assert run("sw", "--as", "engineer@a1b2c3-0001", "learned", text) == 1
    assert "because" in capsys.readouterr().err
    assert swarm.memory.learned("eng-1@sw") == []


@pytest.mark.parametrize("maturity", ["data", "note", "insight", "canon"])
def test_learned_keeps_the_reason_and_maturity(env, maturity):  # noqa: F811
    swarm, _, _ = env
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    text = "Run all tests BECAUSE narrow runs missed integration failures on 3 December and 9 December"
    warrant = ("--warrant", "narrow runs missed it twice") if maturity == "canon" else ()
    assert run("sw", "--as", "master@a1b2c3-0001", "learned", text, "--maturity", maturity, *warrant) == 0
    (note,) = swarm.memory.learned("master@sw")
    assert (note["text"], note["maturity"]) == (text, maturity)


@pytest.mark.parametrize("lane", ["eng", "ci", MASTER])
def test_the_prompt_requests_one_handoff_document_and_a_learned_reason(lane):
    rendered = prompt.build("sw", "/repo", lane, "successor", {"id": "t1", "title": "task", "description": "task"})
    assert "--recap" not in rendered
    assert "Handoff v2" in rendered
    assert "handoff skill" in rendered
    assert "recap is derived" in rendered
    instruction = next(line for line in rendered.splitlines() if line.startswith("If your context nears its limit"))
    assert instruction.startswith(
        "If your context nears its limit a hook tells you to write a handoff document: use the handoff skill "
    )
    if lane == MASTER:
        assert "Handoff v2 headings, run agentihooks swarm sw --as successor handoff <doc> and stop." in instruction
    else:
        assert "then run agentihooks swarm sw handoff <doc> and stop;" in instruction
    assert "<lesson because reason>" in rendered


def test_codex_master_handoff_next_uses_the_inbox_wait():
    from scripts.swarm import prompt

    action = "Rearm a Monitor on the ledger and continue."
    task = {
        "id": "master",
        "harness": "codex",
        "seat": "master@sw",
        "handoff": "# Handoff v2\n## Next\n" + action + "\n## Read first\nNone\n",
        "transfer": {"id": "transfer", "next": action, "handoff": "saved handoff"},
    }
    text = prompt.build_master("sw", "/repo", "master", task)
    assert "Monitor" not in text
    assert "agentihooks msg inbox" in text
    assert "agentihooks swarm sw wait --inbox" in text
    assert "Read agentihooks msg inbox and run agentihooks swarm sw wait --inbox and continue." in text
    assert (
        "When writing a handoff, make its Next action read agentihooks msg inbox and use "
        "agentihooks swarm sw wait --inbox when no work remains."
    ) in text
    from scripts.profiles.codex_master import waiting

    assert waiting("sw") in text
    assert "Monitor" in task["handoff"]
    assert task["transfer"]["next"] == action


def test_claude_master_preserves_its_handoff_next() -> None:
    from scripts.swarm import prompt

    action = "Rearm a Monitor on the ledger and continue."
    task = {
        "id": "master",
        "harness": "claude",
        "seat": "master@sw",
        "handoff": "# Handoff v2\n## Next\n" + action,
        "transfer": {"id": "transfer", "next": action, "handoff": "saved handoff"},
    }
    text = prompt.build_master("sw", "/repo", "master", task)
    assert f"confirm-handoff transfer --next '{action}'" in text
    assert "saved handoff" not in text


def test_codex_master_spawn_passes_its_harness_to_the_prompt(tmp_path):
    from scripts.swarm import runtime
    from tests.swarm.test_runtime import _spawn_seen

    assert runtime.HerdrRuntime.__name__ == "HerdrRuntime"
    _spawn_seen(tmp_path, {"master": {"agent": "codex"}}, lane="master")
    text = (tmp_path / "sw/prompts/engineer@a1b2c3-0001.md").read_text()
    assert "agentihooks swarm sw wait --inbox" in text
    assert "When writing a handoff, make its Next action read agentihooks msg inbox" in text
