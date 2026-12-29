"""A troubleshoot task whose cause a judge refuted closes with one command, which lands nothing and names the judge."""

import json
import shlex
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import claim_stop, intent
from scripts.swarm import cli, done_gate, hold_expiry, prompt, troubleshooting_crew
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_refuted
from tests.gates.test_intent import WHO, bash, verdicts
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.close_output import refusal_lines
from tests.swarm.test_cli import env, run

_fixture = env
pytestmark = pytest.mark.unit
HOLDER, SLAVE, MASTER = "engineer@a1b2c3-0001", "slave@a1b2c3-0002", "master@a1b2c3-0003"
LINK = "https://github.com/o/r/issues/7#issuecomment-1"
PULL = "https://github.com/o/r/pull/9"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
CLAIM = "the lock isn't stale"
REFUTED = ("--refuted", CLAIM, "--evidence", LINK)
FIX = ("--root-cause", "a stale lock", "--evidence", "the log names it", "--fix", "release the lock")


def said(by: str, text: str = f"Cause refuted: {LINK}") -> dict[str, Any]:
    return {"id": f"c-{by}", "by": by, "at": 1, "text": text}


@pytest.fixture
def seated(env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """An engineer on a troubleshoot fix, behind the ledger write that judges a refuted close."""
    store, rows, _ = env
    run("sw", "create", "--repo", "/repo")
    seat_agent(store, rows, SLUG, "t1")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", HOLDER)
    rows.rows["t1"].update({"kind": "troubleshoot", "change": "fix"})
    rows.thread = []
    written = rows.update_task

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
        settled, refusal = ledger_refuted.settled({**rows.rows[task_id], "comments": rows.thread}, fields)
        if refusal:
            raise SwarmError(refusal)
        return written(slug, task_id, settled, **guards)

    def view(url: str) -> PullRequest | None:
        return rows.pulls.get(url)

    monkeypatch.setattr(rows, "update_task", update_task)
    monkeypatch.setattr(cli.ledger_events, "view", view)
    return rows


def refusal(capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    capsys.readouterr()
    assert run("sw", "done", *flags) == 1
    return refusal_lines(capsys.readouterr().err)


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize("judge", [SLAVE, MASTER, "operator"])
def test_a_judged_refuted_cause_closes_with_one_command(
    seated: Any, capsys: pytest.CaptureFixture[str], judge: str
) -> None:
    seated.thread = [said(judge)]
    capsys.readouterr()
    assert run("sw", "done", *REFUTED) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["state"] == "done"
    row = seated.rows["t1"]
    assert (row["state"], row.get("pr_url", "")) == ("done", "")
    assert row["proof"] == {"refuted": CLAIM, "evidence": LINK, "judged_by": judge}


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize(
    "thread", [[], [said(HOLDER)], [said(SLAVE), said(MASTER, "Cause stands: the log shows it")]], ids=str
)
def test_an_unjudged_close_names_the_message_to_the_judge_and_the_wait(
    seated: Any, capsys: pytest.CaptureFixture[str], thread: list[dict[str, Any]]
) -> None:
    seated.thread = thread
    lines = refusal(capsys, *REFUTED).splitlines()
    (sent,) = [shlex.split(line) for line in lines if line.startswith("agentihooks msg send ")]
    assert sent[:4] == ["agentihooks", "msg", "send", "master@sw"]
    assert len(sent) == 5
    assert all(part in sent[4] for part in ("t1", CLAIM, LINK, f'comment tasks/t1 "Cause refuted: {LINK}"'))
    assert "agentihooks swarm sw wait --on reply <item id>" in lines
    assert "unproven" in lines[-1]
    assert seated.rows["t1"]["state"] == "claimed"


@pytest.mark.feature("refuted-close-command")
def test_the_refusal_carries_the_ledgers_own_reason(seated: Any, capsys: pytest.CaptureFixture[str]) -> None:
    seated.thread = [said(MASTER, "Cause stands: the log shows it")]
    assert f"{MASTER} said Cause stands:" in refusal(capsys, *REFUTED)


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize("flags", [("--pr", PULL), ("--commit", COMMIT)])
def test_a_refuted_close_refuses_a_landing(
    seated: Any, capsys: pytest.CaptureFixture[str], flags: tuple[str, str]
) -> None:
    seated.thread = [said(SLAVE)]
    assert "lands nothing" in refusal(capsys, *REFUTED, *flags)
    assert seated.rows["t1"]["state"] == "claimed"


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize(("state", "step"), [("OPEN", "close it first"), ("MERGED", "a change landed")])
def test_a_recorded_pull_request_that_is_open_or_merged_refuses_the_close(
    seated: Any, capsys: pytest.CaptureFixture[str], state: str, step: str
) -> None:
    seated.thread = [said(SLAVE)]
    seated.rows["t1"]["pr_url"] = PULL
    seated.pulls[PULL] = PullRequest(state, None, 1, False)
    found = refusal(capsys, *REFUTED)
    assert PULL in found and step in found
    assert seated.rows["t1"]["state"] == "claimed"


@pytest.mark.feature("refuted-close-command")
def test_a_recorded_pull_request_nobody_can_read_refuses_the_close(
    seated: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    seated.thread = [said(SLAVE)]
    seated.rows["t1"]["pr_url"] = PULL
    assert f"could not read pull request {PULL}" in refusal(capsys, *REFUTED)


@pytest.mark.feature("refuted-close-command")
def test_a_recorded_commit_refuses_the_close(seated: Any, capsys: pytest.CaptureFixture[str]) -> None:
    seated.thread = [said(SLAVE)]
    seated.rows["t1"]["pr_url"] = COMMIT
    assert "a change landed" in refusal(capsys, *REFUTED)


@pytest.mark.feature("refuted-close-command")
def test_a_pull_request_closed_unmerged_leaves_the_close_free(seated: Any) -> None:
    seated.thread = [said(SLAVE)]
    seated.rows["t1"]["pr_url"] = PULL
    seated.pulls[PULL] = PullRequest("CLOSED", None, 1, False)
    assert run("sw", "done", *REFUTED) == 0
    assert seated.rows["t1"]["state"] == "done"


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize("evidence", [(), ("--evidence", "the log names it")])
def test_a_refuted_close_needs_one_link_as_evidence(
    seated: Any, capsys: pytest.CaptureFixture[str], evidence: tuple[str, ...]
) -> None:
    seated.thread = [said(SLAVE)]
    assert "give --evidence, one link when the cause is refuted" in refusal(capsys, "--refuted", CLAIM, *evidence)


@pytest.mark.feature("refuted-close-command")
def test_a_fix_an_earlier_close_left_does_not_stand_beside_the_refutation(seated: Any) -> None:
    seated.thread = [said(SLAVE)]
    seated.rows["t1"]["proof"] = {"root_cause": "a stale lock", "evidence": "the log", "fix": COMMIT}
    assert run("sw", "done", *REFUTED) == 0
    assert "fix" not in seated.rows["t1"]["proof"]


@pytest.mark.feature("refuted-close-command")
def test_a_refuted_close_beside_a_fix_or_on_another_kind_is_refused(
    seated: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    seated.thread = [said(SLAVE)]
    beside = refusal(capsys, *REFUTED, "--fix", COMMIT)
    seated.rows["t1"]["kind"] = "ops"
    other = refusal(capsys, *REFUTED, "--command", "probe", "--output", "ok")
    assert ledger_refuted.BESIDE in beside and ledger_refuted.OTHER_KIND.format(kind="ops") in other
    assert "msg send" not in beside + other


@pytest.mark.feature("refuted-close-command")
def test_no_flag_names_the_judge(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["sw", "done", *REFUTED, "--judged-by", SLAVE])
    assert "--judged-by" in capsys.readouterr().err


@pytest.mark.feature("refuted-close-command")
def test_a_fix_close_keeps_its_proof(seated: Any) -> None:
    seated.rows["t1"].pop("change")
    assert run("sw", "done", *FIX) == 0
    assert seated.rows["t1"]["proof"]["fix"] == "release the lock"


@pytest.mark.feature("refuted-close-command")
def test_a_retired_hold_no_longer_refuses_a_refuted_close_beside_a_pull_request(
    seated: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def retired(redis: Any, name: str) -> bool:
        return name != done_gate.REFUTED_LANDING

    seated.thread = [said(SLAVE)]
    seated.rows["t1"]["pr_url"] = PULL
    seated.pulls[PULL] = PullRequest("OPEN", None, 1, False)
    monkeypatch.setattr(hold_expiry, "live", retired)
    assert run("sw", "done", *REFUTED) == 0


@pytest.mark.feature("refuted-close-command")
def test_an_unjudged_close_stays_refused_when_the_ledger_can_not_be_reached(
    seated: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def lost(*args: Any, **guards: Any) -> None:
        raise SwarmError("the ledger is away")

    monkeypatch.setattr(seated, "update_task", lost)
    assert refusal(capsys, *REFUTED) == "swarm: the ledger is away\n"


class Reopened:
    """A ledger that holds one reopened refuted close, one judged task never closed and one fix at work."""

    def tasks_where(self, slug: str, states: Any, fields: Any) -> list[dict[str, Any]]:
        assert "done" not in states
        if slug == "away":
            raise SwarmError("away")
        rows = {
            "back": {"evidence": LINK},
            "judged": {},
            "other": {"evidence": f"{LINK}0"},
            "fix": {"evidence": "a log"},
        }
        return [{"id": key, "kind": "troubleshoot", "state": "open", "proof": proof} for key, proof in rows.items()]

    def thread_entries(self, slug: str, record: str, name: str) -> list[dict[str, Any]]:
        return [said(SLAVE)]


@pytest.mark.feature("refuted-close-command")
@pytest.mark.parametrize(
    ("slugs", "window", "found"), [(["a", "b"], (0, 9), 2.0), (["a"], (2, 9), 0.0), (["a", "away"], (0, 9), None)]
)
def test_the_hold_is_measured_by_the_refuted_closes_later_reopened(
    monkeypatch: pytest.MonkeyPatch, slugs: list[str], window: tuple[int, int], found: float | None
) -> None:
    spec = hold_expiry.HOLDS[done_gate.REFUTED_LANDING]
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: SimpleNamespace(slugs=lambda: slugs))
    monkeypatch.setattr("scripts.swarm.ledger_client.LedgerClient", Reopened)
    assert spec.direction == hold_expiry.DOWN
    assert hold_expiry.READERS[spec.read]("")(spec.metric, *window) == found


@pytest.mark.feature("refuted-close-command")
def test_a_stored_refutation_never_hides_the_open_pull_request_of_a_fix_close(
    seated: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    seated.rows["t1"].update({"pr_url": PULL, "proof": {"refuted": CLAIM, "judged_by": SLAVE}})
    seated.pulls[PULL] = PullRequest("OPEN", None, 1, False)
    assert f"pull request {PULL} is open, not merged" in refusal(capsys, *FIX)


@pytest.mark.feature("refuted-close-command")
def test_the_intent_gate_lets_a_refuted_close_with_no_plan_verdict_pass(tmp_path: Path) -> None:
    command = shlex.join(["agentihooks", "swarm", SLUG, "done", *REFUTED])
    gate = intent.IntentGate()
    assert gate.matches(bash(command))
    assert gate.decide(bash(command), WHO, verdicts(tmp_path)).allowed


@pytest.mark.feature("refuted-close-command")
def test_the_opening_prompt_of_a_troubleshoot_task_names_the_refuted_close() -> None:
    task = {"id": "t1", "title": "x", "phase": "p1", "kind": "troubleshoot"}
    text = prompt.build("sw", "/repo", "eng", HOLDER, task)
    assert 'agentihooks swarm sw done --refuted "<claim>" --evidence <link>' in text
    assert "Unproven is not refuted" in text


@pytest.mark.feature("refuted-close-command")
def test_the_stop_gate_and_the_scout_text_name_the_refuted_close() -> None:
    task = {"id": "t1", "kind": "troubleshoot"}
    idle = claim_stop.refusal("idle", SLUG, task, None)
    assert 'agentihooks swarm sw done --refuted "<claim>" --evidence <link>' in idle
    assert "an unproven cause is not refuted" in idle
    assert "--refuted" not in claim_stop.refusal("idle", SLUG, {**task, "kind": "ops"}, None)
    assert "done --refuted" in troubleshooting_crew.SCOUT_TEXT
    assert "an unproven one is not refuted" in troubleshooting_crew.SCOUT_TEXT
