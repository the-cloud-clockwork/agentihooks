"""An ops or tune task whose work landed on dev is told to close with its commit, in the prompt and the stop gate."""

import pytest

from scripts.feature_checks import landed_close_words
from scripts.gates.claim_stop import refusal
from scripts.swarm import fresh_proof, prompt, tick
from scripts.swarm_ledger import ledger_kinds

pytestmark = pytest.mark.unit

LANDED = (
    "Work landed on dev also gives --commit <full GitHub link of the commit on dev>, "
    "whose message names the task or its issue."
)
PROOF = 'agentihooks swarm sw done --command "<command>" --output "<its output>"'
IDLE = "you hold task t1 with no open pull request and no wait. "


def _opening(kind: str) -> list[str]:
    task = {"id": "t1", "title": "x", "phase": "p1", "kind": kind}
    return prompt.build("sw", "/repo", "eng", "engineer@a1b2c3-0001", task).splitlines()


def _idle(kind: str) -> str:
    return refusal("idle", "sw", {"id": "t1", "kind": kind}, None)


@pytest.mark.feature("ops-tune-close-names-commit")
@pytest.mark.parametrize("kind", ["ops", "tune"])
def test_the_closing_step_of_the_prompt_names_the_commit_beside_the_command_and_output(kind: str) -> None:
    (closing,) = [line for line in _opening(kind) if PROOF in line]

    assert f"The ledger refuses done without both. {LANDED} {prompt.CLOSES}" in closing


@pytest.mark.feature("ops-tune-close-names-commit")
@pytest.mark.parametrize("kind", ["ops", "tune"])
def test_the_stop_gate_names_the_close_with_the_commit_when_no_pull_request_is_open(kind: str) -> None:
    assert _idle(kind).startswith(f"{IDLE}Close it once proven: {PROOF}. {LANDED} Name the wait: ")


@pytest.mark.feature("ops-tune-close-names-commit")
@pytest.mark.parametrize("kind", ["code", "ci", "troubleshoot", "research"])
def test_the_other_kinds_keep_their_words(kind: str) -> None:
    assert LANDED not in "\n".join(_opening(kind))
    if kind == "research":
        assert _idle(kind).startswith(f"{IDLE}Name the wait: ")


@pytest.mark.feature("landed-close-reminders")
@pytest.mark.parametrize("kind", ["code", "ci", "ops", "tune", "troubleshoot"])
@pytest.mark.parametrize("reminder", ["stop", "idle"])
def test_each_landed_kind_gets_the_shared_closing_line(kind: str, reminder: str) -> None:
    text = _idle(kind) if reminder == "stop" else tick.NUDGE.format(slug="sw")

    assert text.count(LANDED) == 1
    assert "agentihooks swarm sw done" in text
    if reminder == "stop" and kind in ("code", "ci", "troubleshoot"):
        assert text.startswith(f"{IDLE}Close it once proven: agentihooks swarm sw done. {LANDED} Name the wait: ")


@pytest.mark.feature("landed-close-reminders")
@pytest.mark.parametrize("kind", ["code", "ci", "troubleshoot"])
def test_a_pull_request_keeps_its_own_closing_line(kind: str) -> None:
    url = "https://github.com/the-cloud-clockwork/agentihooks/pull/42"
    task = {"id": "t1", "kind": kind, "pr_url": url}

    assert refusal("green", "sw", task, None) == (
        f"checks passed on {url}: merge it, then run agentihooks swarm sw done --pr {url}"
    )
    assert refusal("merged", "sw", task, None) == (
        f"your pull request {url} merged: close the task now with agentihooks swarm sw done --pr {url}"
    )


@pytest.mark.feature("ops-tune-close-names-commit")
def test_the_registered_check_reads_both_texts() -> None:
    assert fresh_proof.CHECKS["landed-close-words"] is landed_close_words.named
    assert landed_close_words.named()


@pytest.mark.feature("ops-tune-close-names-commit")
def test_the_registered_check_fails_once_the_shared_line_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_kinds, "ON_DEV", "")

    assert not landed_close_words.named()
