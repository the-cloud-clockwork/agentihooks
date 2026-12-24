"""Which task texts carry all an engineer needs: forty words, a stated proof, a territory and, for code, a seam."""

import signal
from typing import Any

import pytest

from scripts.swarm import slice_check
from scripts.swarm.thin_task import build_ready, stated

pytestmark = pytest.mark.unit

SEAM = "Tests assert ready(task) returns each missing part."
FULL = (
    "Add the task text check with one answer per task, read before an engineer claims it, and cover every rule with "
    "a unit test that plants exactly one fault each, so that a complete task is never sent back to a planner. "
    f"{SEAM} Done when the pull request is merged with CI green."
)
BARE = FULL.replace(f"{SEAM} ", "").replace("Done when", "Finished after")
CONTRACT = {"must": "The held task is released", "check": "The report names it", "judge": "master"}


def task(**fields: Any) -> dict[str, Any]:
    return {
        "id": "a",
        "lane": "eng",
        "kind": "code",
        "state": "open",
        "description": FULL,
        "territory": ["scripts/swarm"],
        **fields,
    }


@pytest.mark.feature("swarm-build-ready")
def test_forty_words_are_enough_and_thirty_nine_are_not() -> None:
    forty = " ".join(["word"] * 30) + " Tests assert ready(task) returns reasons. Done when the change merges"
    assert len(forty.split()) == 40
    assert build_ready(task(description=forty))
    assert not build_ready(task(description=" ".join(forty.split()[1:])))


@pytest.mark.feature("swarm-build-ready")
@pytest.mark.parametrize(
    "fields",
    [
        {"territory": []},
        {"territory": None},
        {"description": FULL.replace("Done when", "Finished after")},
        {"description": FULL.replace(f"{SEAM} ", "")},
        {"kind": "ci", "description": FULL.replace(f"{SEAM} ", "")},
        {"description": ""},
    ],
    ids=["no territory", "null territory", "no proof", "no seam", "ci without seam", "empty text"],
)
def test_each_missing_part_alone_leaves_a_task_not_ready(fields: dict[str, Any]) -> None:
    assert not build_ready(task(**fields))


@pytest.mark.feature("swarm-build-ready")
def test_work_beyond_code_needs_no_seam_and_a_task_without_a_kind_reads_as_code() -> None:
    seamless = task(description=FULL.replace(f"{SEAM} ", ""))
    assert build_ready({**seamless, "kind": "ops"})
    assert not build_ready({key: value for key, value in seamless.items() if key != "kind"})


@pytest.mark.feature("swarm-build-ready")
@pytest.mark.parametrize(
    "named",
    [
        "Tests assert hold(task) RETURNS a reason.",
        "Tests assert ready() == [].",
        "Tests assert GET /health has status 200.",
        "Tests assert file LICENSE contains license text.",
        "Tests observe text contains errors at file `LICENSE`.",
        "Tests assert hold(task)\nreturns a reason.",
        "Tests assert the function `hold` returns a reason.",
        "Tests assert the command `gh pr view` prints a title.",
        "Tests observe claim_hold returns a reason.",
        "Tests observe readiness.ready returns false.",
        "Tests assert /api/tasks/one returns status 404.",
        "Tests assert python -m pytest exits with status zero.",
    ],
)
def test_each_seam_shape_names_a_seam(named: str) -> None:
    assert build_ready(task(description=FULL.replace(SEAM, named)))


@pytest.mark.feature("swarm-build-ready")
@pytest.mark.parametrize(
    "unnamed",
    [
        "The seam is listed.",
        "It changes a _private(name) only.",
        "It changes e.g. the hold only.",
        "It changes and/or the hold only.",
        "It changes hold(task) only.",
        "Tests observe rejected tasks.",
        "Tests assert `some quoted prose` returns reasons.",
        "Tests assert the function returns reasons.",
        "Tests assert hold(returns reasons).",
        "Tests observe returns `hold(task)`.",
        "It changes hold(task). Tests assert output returns reasons.",
        "It changes hold(task)\n\nTests assert output returns reasons.",
        "- It changes hold(task)\n- Tests assert output returns reasons.",
        "Tests assert hold(task) returns.",
    ],
)
@pytest.mark.parametrize("kind", ["code", "ci"])
def test_a_seam_needs_a_boundary_and_an_observation_together(unnamed: str, kind: str) -> None:
    assert not build_ready(task(kind=kind, description=FULL.replace(SEAM, unnamed)))


@pytest.mark.feature("swarm-thin-proof-clauses")
@pytest.mark.parametrize(
    "fields",
    [
        {"contract": CONTRACT},
        {"description": f"{BARE} Proof: the sweep report names the released task."},
        {"description": f"{BARE} The proof : the sweep report names the released task."},
        {"description": f"{BARE} Done when the sweep report names the released task."},
    ],
    ids=["contract", "proof label", "lowercase proof label", "done when sentence"],
)
def test_a_task_states_its_proof_one_way_alone(fields: dict[str, Any]) -> None:
    assert not stated(task(description=BARE))
    assert stated({**task(description=BARE), **fields})


@pytest.mark.feature("swarm-thin-proof-clauses")
@pytest.mark.parametrize(
    "contract",
    [{"must": "The held task is released", "check": "The report names it"}, {**CONTRACT, "judge": ""}],
    ids=["no judge", "empty judge"],
)
def test_a_partial_contract_states_no_proof(contract: dict[str, str]) -> None:
    assert not stated(task(description=BARE, contract=contract))


@pytest.mark.feature("swarm-thin-proof-clauses")
@pytest.mark.parametrize(
    "label",
    [
        "Proof:",
        "Proof: the run.",
        "We have no proof: the agent never logged anything.",
        "Master scouter proof: CONFIRMED each cycle",
        "Proof: TBD. Make the board better.",
        "Proof: to be decided.",
        "Proof: will add later.",
        "Proof: n/a n/a",
        "Done when.",
        "Not done when the report names the task.",
        "Done when not ready for review.",
        "Done when no report is available.",
        "Done when never checked again.",
    ],
)
def test_narrative_short_and_empty_proof_clauses_state_no_proof(label: str) -> None:
    assert not stated(task(description=f"{BARE} {label}"))


@pytest.mark.feature("swarm-thin-proof-clauses")
def test_sentence_whitespace_without_proof_is_bounded() -> None:
    def timed_out(_signum: int, _frame: object) -> None:
        raise TimeoutError("Proof recognition exceeded its bounded whitespace check")

    previous = signal.signal(signal.SIGALRM, timed_out)
    timer = signal.setitimer(signal.ITIMER_REAL, 2.0)
    try:
        assert not stated(task(description="Finish." + " " * 100_000 + "Unstated"))
    finally:
        signal.setitimer(signal.ITIMER_REAL, *timer)
        signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize(
    ("words", "floor", "short"), [(19, 20, True), (20, 20, False), (39, 40, True), (40, 40, False)]
)
def test_the_word_rule_counts_words_below_its_floor(words: int, floor: int, short: bool) -> None:
    assert slice_check.short(" ".join(["word"] * words), floor) is short


def test_the_word_rule_defaults_to_the_slice_floor() -> None:
    assert slice_check.short(" ".join(["word"] * 19)) is True
    assert slice_check.short(" ".join(["word"] * 20)) is False


@pytest.mark.parametrize(
    ("text", "found"),
    [("Done when merged.", True), ("It is DONE WHEN green.", True), ("Abandoned whenever.", False), ("", False)],
)
def test_the_done_when_rule_finds_the_sentence(text: str, found: bool) -> None:
    assert slice_check.done_when(text) is found
