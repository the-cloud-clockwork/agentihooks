import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.classifier import Answer, ClassifierUnavailable, DecisionResult
from scripts.gates import Who
from scripts.gates import log as gate_log
from scripts.swarm import trace_plan
from tests.swarm.ledger_items import LedgerItems

DOGHOUSE = (
    "# Plan\n\n"
    "Pieces of the doghouse task.\n"
    "- walls and roof | doghouse/frame, doghouse/roof | the house needs a shell\n"
    "- a light over the door | doghouse/light | the dog sleeps there at night\n"
    "- a diesel generator | power/generator | it powers the light\n"
)
INTENT = {"project intent": "Keep the dog warm.", "phase": "Build", "phase intent": "Build the doghouse."}
WHO = Who(name="engineer@1-1", swarm="sw", task="t1")


def piece(what, *areas, why="the task needs it"):
    return trace_plan.Piece(what, areas or ("src",), why)


def needed(p_yes):
    return Answer(type="noul", noul=p_yes)


def size(score, confidence):
    return Answer(type="score", score=score, confidence=confidence)


class Recorder:
    def __init__(self, answers=None, error=None, source="pplx-decider-v1-27b", calibrated=True):
        self.answers, self.error, self.source, self.calibrated = answers, error, source, calibrated
        self.calls = []

    def __call__(self, state, questions, **kwargs):
        self.calls.append((state, questions, kwargs))
        if self.error:
            raise self.error
        return DecisionResult(self.answers, self.source, calibrated=self.calibrated)


def answers(*p_yes, score=1.0, confidence=0.9, start=0):
    found = {f"piece_{start + i}": needed(p) for i, p in enumerate(p_yes)}
    if score is not None:
        found["size"] = size(score, confidence)
    return found


@pytest.fixture
def ask(monkeypatch):
    def install(*p_yes, **kwargs):
        error = kwargs.pop("error", None)
        fake = Recorder(None if error else answers(*p_yes, **kwargs), error=error)
        monkeypatch.setattr(trace_plan, "decide", fake)
        return fake

    return install


# parse


def test_parse_reads_one_piece_per_dash_line_and_skips_prose():
    pieces = trace_plan.parse(DOGHOUSE, "t1")
    assert pieces == [
        piece("walls and roof", "doghouse/frame", "doghouse/roof", why="the house needs a shell"),
        piece("a light over the door", "doghouse/light", why="the dog sleeps there at night"),
        piece("a diesel generator", "power/generator", why="it powers the light"),
    ]
    assert pieces[0].key == "walls and roof | doghouse/frame, doghouse/roof | the house needs a shell"


def test_parse_drops_empty_areas_and_trims_spaces():
    [found] = trace_plan.parse("-   a light   |  a , ,b  |  why not  ", "t1")
    assert found == piece("a light", "a", "b", why="why not")


@pytest.mark.parametrize(
    ("line", "number"),
    [
        ("- only what", 1),
        ("- what | areas", 1),
        ("- what | a | why | extra", 1),
        ("- | a | why", 1),
        ("- what | , | why", 1),
        ("- what | a |  ", 1),
        ("- fine | a | ok\n- what | a", 2),
    ],
)
def test_parse_refuses_a_malformed_piece_line_by_number(line, number):
    with pytest.raises(ValueError) as refused:
        trace_plan.parse(line, "t1")
    assert str(refused.value) == f"plan line {number} is not a piece; write {trace_plan.FORMAT}"


def test_parse_refuses_a_plan_without_pieces():
    with pytest.raises(ValueError, match=r"^the plan holds no pieces; write one piece per line"):
        trace_plan.parse("# Plan\n\nnothing here\n", "t1")


def test_parse_refuses_a_piece_the_ledger_would_refuse_as_a_follow_up():
    with pytest.raises(ValueError) as refused:
        trace_plan.parse("- edit scripts/swarm/cli.py | scripts | it wires the command", "t1")
    assert str(refused.value).startswith(
        "plan line 1: the ledger would refuse its follow up, write what in plain words: "
    )
    assert "file name or path" in str(refused.value)


@pytest.mark.parametrize("task_id", ["my_task", "promo-38842603017-0"])
def test_parse_accepts_task_identifiers_the_ledger_would_refuse_in_prose(task_id):
    assert trace_plan.parse("- a light | a | b", task_id) == [trace_plan.Piece("a light", ("a",), "b")]


def test_parse_names_every_problem_of_a_piece():
    with pytest.raises(ValueError) as refused:
        trace_plan.parse("- fix plan_hash in cli.py | a | b", "t1")
    assert str(refused.value).endswith(": file name or path 'cli.py'; code identifier 'plan_hash'")


def test_parse_caps_the_number_of_pieces():
    allowed = "".join(f"- piece {i} | a | b\n" for i in range(trace_plan.MAX_PIECES))
    assert len(trace_plan.parse(allowed, "t1")) == trace_plan.MAX_PIECES
    with pytest.raises(ValueError, match=f"^the plan holds {trace_plan.MAX_PIECES + 1} pieces, at most 100$"):
        trace_plan.parse(allowed + "- one more | a | b\n", "t1")


@pytest.mark.parametrize("task_id", ["t1", "promo-38842603017-0"])
def test_followup_text_keeps_the_piece_without_the_task_identifier(task_id):
    text = trace_plan.followup_text(task_id, "a generator")
    assert text == "Cut from the plan: a generator"
    assert trace_plan.ledger_comments.problems(text, "item") == []


def test_plan_hash_changes_with_any_field_and_ignores_nothing():
    base = [piece("a", "x", why="w")]
    digest = trace_plan.plan_hash(base, {})
    assert digest == hashlib.sha256(b'["", "", ["a | x | w"]]').hexdigest()
    pair = trace_plan.plan_hash([piece("a", "x", why="w"), piece("b", "y", "z", why="v")], {})
    assert pair == hashlib.sha256(b'["", "", ["a | x | w", "b | y, z | v"]]').hexdigest()
    for other in ([piece("b", "x", why="w")], [piece("a", "y", why="w")], [piece("a", "x", why="v")], base * 2):
        assert trace_plan.plan_hash(other, {}) != digest


def test_intent_reads_project_phase_and_task():
    doc = {
        "overview": "Keep the dog warm.",
        "phases": [{"id": "p0", "title": "Other"}, {"id": "p1", "title": "Build", "description": "Build it."}],
    }
    doc["tasks"] = [
        {"id": "t0", "phase": "p0", "title": "Other"},
        {"id": "t1", "phase": "p1", "title": "Doghouse", "description": "A house for the dog."},
    ]
    assert trace_plan.intent(doc, "t1") == {
        "project intent": "Keep the dog warm.",
        "phase": "Build",
        "phase intent": "Build it.",
        "task": "Doghouse",
        "task intent": "A house for the dog.",
        "task ids": ["t0", "t1"],
        "scope authorizations": [],
    }
    blank = {
        **dict.fromkeys(("project intent", "phase", "phase intent", "task", "task intent"), ""),
        "scope authorizations": [],
    }
    assert trace_plan.intent({}, "t1") == {**blank, "task ids": []}
    assert trace_plan.intent(doc, "t9") == {**blank, "project intent": "Keep the dog warm.", "task ids": ["t0", "t1"]}


AUTHORIZED = {"id": "c-41a905ae9d", "by": "master@1-0", "text": "In scope: remove the obsolete allowance entries"}


def test_intent_carries_the_scope_authorizations_the_master_or_operator_recorded_on_the_task():
    relay = {
        "id": "relay-80db2c4f89",
        "by": "operator",
        "text": "Approved: a dog bed too.",
        "relayed_by": "master@1-0",
        "quote": "a dog bed too",
    }
    comments = [
        {"id": "c-1", "by": "operator", "text": "approved, set a condition"},
        {"id": "c-5", "by": "operator", "text": "In scope: a water bowl"},
        relay,
        AUTHORIZED,
        {"id": "c-2", "by": "master@1-0", "text": "Master proof: the walls stand."},
        {"id": "c-3", "by": "engineer@1-1", "text": "In scope: a diesel generator"},
        {"id": "c-4", "by": "master@1-0", "text": "  in scope: the roof paint"},
        {"id": "c-6", "by": "master@1-0", "text": "In scope: a dog door", "deleted": True},
    ]
    doc = {"tasks": [{"id": "t1", "description": "A house for the dog.", "comments": comments}]}
    assert trace_plan.intent(doc, "t1")["scope authorizations"] == [
        {"id": "c-5", "by": "operator", "text": "In scope: a water bowl"},
        {"id": "relay-80db2c4f89", "by": "operator", "text": "Approved: a dog bed too."},
        AUTHORIZED,
        {"id": "c-4", "by": "master@1-0", "text": "  in scope: the roof paint"},
    ]


@pytest.mark.feature("intent-check-scope-ruling")
@pytest.mark.parametrize("by", ["slave@a1b2c3-0002", "slave-2@a1b2c3-0002", "master-2@a1b2c3-0003"])
def test_intent_carries_the_scope_ruling_of_a_slave_or_numbered_master_seat(by: str) -> None:
    said = {"id": "c-1", "by": by, "text": "In scope: a water bowl"}
    doc = {"tasks": [{"id": "t1", "comments": [said, {**said, "id": "c-2", "by": f"x{by}"}]}]}
    assert trace_plan.intent(doc, "t1")["scope authorizations"] == [said]


@pytest.mark.feature("intent-check-coverage-ruling")
def test_a_coverage_ruling_carries_its_author_time_and_reason() -> None:
    comments = [
        {
            "id": "c-1",
            "by": "slave@a1b2c3-0002",
            "at": 5,
            "text": "In scope: a water bowl\n covered: the bowl is built",
        },
        {"id": "c-2", "by": "operator", "at": 6, "edited_at": 9, "text": "Covered: all of it"},
        {"id": "c-3", "by": "engineer@a1b2c3-0003", "at": 7, "text": "Covered: my own work"},
        {"id": "c-4", "by": "master@a1b2c3-0001", "text": "Covered:"},
    ]
    assert trace_plan.coverage_rulings({"comments": comments}) == [
        {"id": "c-1", "by": "slave@a1b2c3-0002", "at": 5, "reason": "the bowl is built"},
        {"id": "c-2", "by": "operator", "at": 9, "reason": "all of it"},
    ]
    assert trace_plan.coverage_rulings({}) == []


def test_intent_keeps_the_latest_five_scope_authorizations():
    comments = [{"id": f"c-{n}", "by": "operator", "text": f"In scope: piece {n}"} for n in range(7)]
    doc = {"tasks": [{"id": "t1", "comments": comments}]}
    assert [a["id"] for a in trace_plan.intent(doc, "t1")["scope authorizations"]] == [f"c-{n}" for n in range(2, 7)]


def covered(monkeypatch, *p_yes, covers=(), **kwargs):
    found = answers(*p_yes, **kwargs) | {key: needed(p) for key, p in covers}
    fake = Recorder(found)
    monkeypatch.setattr(trace_plan, "decide", fake)
    return fake


SECOND = {"id": "relay-80db2c4f89", "by": "operator", "text": "Approved: a dog bed too."}


def test_a_piece_the_description_omits_is_kept_by_the_authorization_that_covers_it(monkeypatch):
    covers = [("covers_0_0", 0.9), ("covers_1_0", 0.0), ("covers_2_0", 0.1)]
    fake = covered(monkeypatch, 0.0, 0.9, 0.0, covers=covers)
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    pieces = [
        piece("drop the obsolete allowance entries"),
        piece("walls and roof"),
        piece("a diesel generator", why="the master authorized it in c-41a905ae9d"),
    ]
    record = trace_plan.trace(pieces, state, None)
    [(sent, questions, _)] = fake.calls
    assert sent["scope authorizations"] == [AUTHORIZED]
    assert list(questions) == ["piece_0", "piece_1", "piece_2", "covers_0_0", "covers_1_0", "covers_2_0", "size"]
    assert questions["covers_0_0"].instructions == (
        "Does scope authorization c-41a905ae9d, recorded on the task by its master or operator, "
        "cover piece 1, drop the obsolete allowance entries?"
    )
    assert record["verdict"] == "pass"
    assert [row["kept"] for row in record["pieces"]] == [True, True, False]
    assert record["pieces"][0]["authorized"] == "c-41a905ae9d"
    assert "authorized" not in record["pieces"][1] and "authorized" not in record["pieces"][2]
    assert record["authorizations"] == ["c-41a905ae9d"]


def test_the_first_covering_authorization_is_named(monkeypatch):
    covered(monkeypatch, 0.0, covers=[("covers_0_0", 0.69), ("covers_0_1", 0.7)])
    state = {**INTENT, "scope authorizations": [AUTHORIZED, SECOND]}
    record = trace_plan.trace([piece("a dog bed")], state, None)
    assert record["pieces"][0]["kept"] is True
    assert record["pieces"][0]["authorized"] == "relay-80db2c4f89"


def test_a_clearance_piece_asks_no_coverage_question(monkeypatch):
    fake = covered(monkeypatch, 0.0, 0.9, covers=[("covers_1_0", 0.0)])
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    trace_plan.trace([piece("append the rulings", "mutation-cleared.txt"), piece("b")], state, None)
    [(_, questions, _)] = fake.calls
    assert list(questions) == ["piece_0", "piece_1", "covers_1_0", "size"]


def test_authorized_pieces_never_count_as_cut_toward_a_failed_plan(monkeypatch):
    covers = [("covers_0_0", 0.9), ("covers_1_0", 0.0), ("covers_2_0", 0.0)]
    covered(monkeypatch, 0.0, 0.0, 0.9, covers=covers)
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    assert trace_plan.trace([piece("a"), piece("b"), piece("c")], state, None)["verdict"] == "pass"
    covered(monkeypatch, 0.0, 0.0, 0.9, covers=[(key, 0.0) for key, _ in covers])
    assert trace_plan.trace([piece("a"), piece("b"), piece("c")], state, None)["verdict"] == "fail"


def test_a_piece_appended_under_the_same_authorizations_is_traced_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    covered(monkeypatch, 0.9, 0.0, covers=[("covers_0_0", 0.0), ("covers_1_0", 0.9)])
    passed = trace_plan.trace([piece("a"), piece("b")], state, None)
    fake = covered(monkeypatch, 0.9, start=2, covers=[("covers_2_0", 0.0)])
    later = trace_plan.trace([piece("a"), piece("b"), piece("c")], state, passed)
    [(_, questions, _)] = fake.calls
    assert list(questions) == ["piece_2", "covers_2_0", "size"]
    assert "Judge only pieces [3]" in questions["size"].instructions
    assert later["pieces"][:2] == passed["pieces"] and later["pieces"][1]["authorized"] == "c-41a905ae9d"


def test_a_trace_without_authorizations_records_none(ask):
    ask(0.9)
    assert "authorizations" not in trace_plan.trace([piece("a")], INTENT, None)


# trace


def test_trace_asks_one_needed_question_per_piece_and_one_size_question(ask: Callable[..., Recorder]) -> None:
    fake = ask(0.9, 0.8, 0.1)
    pieces = trace_plan.parse(DOGHOUSE, "t1")
    record = trace_plan.trace(pieces, INTENT, None, now_ms=5)
    [(state, questions, kwargs)] = fake.calls
    assert kwargs == {"purpose": "trace-plan"}
    assert state == {
        **INTENT,
        "pieces": [
            {
                "piece": 1,
                "what": "walls and roof",
                "areas": ["doghouse/frame", "doghouse/roof"],
                "why": "the house needs a shell",
            },
            {
                "piece": 2,
                "what": "a light over the door",
                "areas": ["doghouse/light"],
                "why": "the dog sleeps there at night",
            },
            {"piece": 3, "what": "a diesel generator", "areas": ["power/generator"], "why": "it powers the light"},
        ],
    }
    assert list(questions) == ["piece_0", "piece_1", "piece_2", "size"]
    assert questions["piece_2"].instructions.startswith("Is piece 3, a diesel generator, needed to deliver the task?")
    assert (questions["piece_2"].true, questions["piece_2"].false) == ("the task needs it", "it serves something else")
    assert questions["size"].instructions == (
        "How much source work is the plan's slice in the task's own repository? "
        f"Judge only pieces {list(range(1, len(pieces) + 1))} in that repository with nonempty areas; "
        "a piece without a repo field belongs to the task's own repository. Test only pieces and the shared "
        "mutation clearance file are supporting proof, not additional scope."
    )
    assert questions["size"].levels == ["trivial", "one pull request", "several pull requests", "a whole phase"]
    assert record == {
        "verdict": "pass",
        "plan_hash": trace_plan.plan_hash(pieces, {}),
        "pieces": [
            {
                "what": "walls and roof",
                "areas": ["doghouse/frame", "doghouse/roof"],
                "why": "the house needs a shell",
                "probability": 0.9,
                "kept": True,
            },
            {
                "what": "a light over the door",
                "areas": ["doghouse/light"],
                "why": "the dog sleeps there at night",
                "probability": 0.8,
                "kept": True,
            },
            {
                "what": "a diesel generator",
                "areas": ["power/generator"],
                "why": "it powers the light",
                "probability": 0.1,
                "kept": False,
            },
        ],
        "size": {"level": 1, "name": "one pull request", "confidence": 0.9},
        "reasons": [],
        "source": "pplx-decider-v1-27b",
        "calibrated": True,
        "failures": 0,
        "filed": [],
        "accepted": [],
        "at": 5,
    }


def test_scope_questions_keep_required_runner_registration_without_allowing_unrelated_workflows(ask):
    fake = ask(0.95, 0.95, 0.05)
    pieces = [
        piece("Add the receipt replay CI job", ".github/workflows/proofs.yml"),
        piece("Register the receipt replay job in the runner class table", "scripts/ci_runner_classes.py"),
        piece("Change the release workflow schedule", ".github/workflows/release.yml"),
    ]
    state = {**INTENT, "task": "Add a CI job that replays receipt requests"}
    record = trace_plan.trace(pieces, state, None, now_ms=5)
    [(sent, questions, _)] = fake.calls
    assert sent["task"] == state["task"]
    for key in ("piece_0", "piece_1", "piece_2"):
        assert (
            "Registering a CI job added by the task in the runner class table is required"
            in questions[key].instructions
        )
        assert "Unrelated workflow edits remain out of scope" in questions[key].instructions
    assert [row["kept"] for row in record["pieces"]] == [True, True, False]
    assert record["verdict"] == "pass"


@pytest.mark.parametrize(
    "areas, expected",
    [
        (("tests", "tests/fixtures/profile", "./tests/swarm", "mutation-cleared.txt"), []),
        (
            ("./scripts/init_agent.py", "tests/test_profile_binding.py", "./mutation-cleared.txt"),
            ["./scripts/init_agent.py"],
        ),
        (
            ("tests_extra/module.py", "scripts/tests.py", "scripts/mutation-cleared.txt"),
            ["tests_extra/module.py", "scripts/tests.py", "scripts/mutation-cleared.txt"],
        ),
    ],
)
def test_scope_input_excludes_only_shared_proof_areas(
    ask: Callable[..., Recorder], areas: tuple[str, ...], expected: list[str]
) -> None:
    fake = ask(1.0)
    pieces = [trace_plan.Piece("proof backed source change", areas, "deliver the task")]
    record = trace_plan.trace(pieces, INTENT, None, now_ms=5)
    [(state, questions, _)] = fake.calls
    assert state["pieces"][0]["areas"] == expected
    assert questions["size"].instructions == (
        "How much source work is the plan's slice in the task's own repository? "
        f"Judge only pieces {list(range(1, len(pieces) + 1))} in that repository with nonempty areas; "
        "a piece without a repo field belongs to the task's own repository. Test only pieces and the shared "
        "mutation clearance file are supporting proof, not additional scope."
    )
    assert record["pieces"][0]["areas"] == list(areas)
    assert record["pieces"][0]["kept"] is True


@pytest.mark.parametrize("name", ["versioned_resources", "incremental_observations"])
def test_observed_plans_keep_source_scope_and_original_proof_areas(monkeypatch, name):
    fixture = json.loads((Path(__file__).parents[1] / "fixtures" / "plan_scope" / f"{name}.json").read_text())
    pieces = trace_plan.parse(fixture["plan"], fixture["observed_task"])
    calls = []

    def classify(state, questions, **kwargs):
        calls.append(state)
        source_areas = [area for p in state["pieces"] for area in p["areas"]]
        assert not any(area.startswith("tests/") or area == "mutation-cleared.txt" for area in source_areas)
        return DecisionResult(answers(*([1.0] * len(pieces))), "scope-control", calibrated=True)

    monkeypatch.setattr(trace_plan, "decide", classify)
    record = trace_plan.trace(pieces, fixture["intent"], None, now_ms=5)
    assert record["verdict"] == "pass"
    assert record["size"]["name"] == "one pull request"
    assert [row["areas"] for row in record["pieces"]] == [list(p.areas) for p in pieces]
    assert any("mutation-cleared.txt" in row["areas"] for row in record["pieces"])
    assert [[p["what"], p["why"]] for p in calls[0]["pieces"]] == [[p.what, p.why] for p in pieces]


def test_oversized_source_plan_still_fails_with_all_source_areas_visible(monkeypatch):
    fixture = json.loads((Path(__file__).parents[1] / "fixtures" / "plan_scope" / "oversized.json").read_text())
    pieces = trace_plan.parse(fixture["plan"], fixture["observed_task"])

    def classify(state, questions, **kwargs):
        assert [area for p in state["pieces"] for area in p["areas"]] == [
            "services/billing",
            "services/identity",
            "apps/dashboard",
            "infrastructure/database",
        ]
        return DecisionResult(answers(1.0, 1.0, 1.0, 1.0, score=3.0), "scope-control", calibrated=True)

    monkeypatch.setattr(trace_plan, "decide", classify)
    record = trace_plan.trace(pieces, fixture["intent"], None, now_ms=5)
    assert record["verdict"] == "fail"
    assert record["reasons"] == ["the plan is sized a whole phase at confidence 0.90, above one pull request"]


@pytest.mark.parametrize(
    ("areas", "kept"),
    [
        (("mutation-cleared.txt",), True),
        (("./mutation-cleared.txt",), True),
        (("mutation-clearances",), True),
        (("./mutation-clearances/ruling.json",), True),
        (("mutation-clearances.bak/ruling.json",), False),
        (("scripts/mutation-clearances/ruling.json",), False),
        (("mutation-cleared.txt", "power/generator"), False),
        (("scripts/mutation-cleared.txt",), False),
        (("power/generator",), False),
    ],
)
def test_a_clearance_ruling_piece_is_kept_whatever_the_classifier_says(ask, areas, kept):
    ask(0.0, 0.9, 0.9)
    pieces = [piece("append the rulings", *areas), piece("b"), piece("c")]
    record = trace_plan.trace(pieces, INTENT, None)
    assert record["pieces"][0]["kept"] is kept
    assert record["verdict"] == "pass"


def test_clearance_pieces_never_count_as_cut_toward_a_failed_plan(ask):
    ask(0.0, 0.0, 0.9)
    pieces = [piece("append the rulings", "mutation-cleared.txt"), piece("b"), piece("c")]
    record = trace_plan.trace(pieces, INTENT, None)
    assert record["verdict"] == "pass"
    assert [row["kept"] for row in record["pieces"]] == [True, False, True]


@pytest.mark.parametrize(
    ("areas", "kept"),
    [
        (("changelog.d/fix-replay.md",), True),
        (("./changelog.d/fix-replay.md",), True),
        (("changelog.d/README.md",), False),
        (("changelog.d",), True),
        (("./changelog.d/",), True),
        (("changelog.d", "docs/guide.md"), False),
        (("CHANGELOG.md",), False),
        (("changelog.d/fix-replay.txt",), False),
        (("docs/changelog.d/fix-replay.md",), False),
        (("changelog.d/../guide.md",), False),
        (("changelog.d/nested/fix-replay.md",), False),
        (("changelog.d/fix-replay.md", "docs/guide.md"), False),
        (("docs/guide.md",), False),
    ],
)
def test_required_changelog_fragment_is_kept_without_scope_comment(ask, areas, kept):
    ask(0.95, 0.0, 0.0)
    pieces = [
        piece("Repair receipt replay", "scripts/receipt.py"),
        piece("Add the required changelog fragment for receipt replay", *areas),
        piece("Add an unrelated user guide", "docs/guide.md"),
    ]
    record = trace_plan.trace(pieces, INTENT, None, now_ms=5)
    assert record.get("authorizations", []) == []
    assert [row["kept"] for row in record["pieces"]] == [True, kept, False]
    assert record["verdict"] == ("pass" if kept else "fail")


NAMED = (
    "- scripts/receipt.py, feature-map.json\n- tests/receipt/test_replay.py: the replay guard\n"
    "see feature-map.d/receipt.json.\ntests/../scripts/receipt.py\n`tests/quoted/test_x.py`\nold/tests/gates/test_build.py\n"
    "tests/data/ABX\n"
)


@pytest.mark.feature("trace-plan-recon-protection")
@pytest.mark.parametrize(
    ("areas", "kept"),
    [
        (("feature-map.json", "tests/receipt/test_replay.py"), True),
        (("./tests/receipt/test_replay.py",), True),
        (("tests/receipt",), True),
        (("feature-map.d/receipt.json",), True),
        (("antoncore:tests/receipt/test_replay.py",), True),
        (("tests/quoted/test_x.py",), True),
        (("tests/data/ABX",), True),
        (("tests/receipt/test_other.py",), False),
        (("tests/receipt/test_replay",), False),
        (("tests/rec",), False),
        (("tests/gates/test_build.py",), False),
        (("feature-map.json", "scripts/receipt.py"), False),
        (("scripts/receipt.py",), False),
        (("tests/../scripts/receipt.py",), False),
        (("docs/feature-map.json",), False),
    ],
)
def test_a_protection_piece_the_recon_plan_names_is_kept_whatever_the_classifier_says(ask, areas, kept):
    ask(0.95, 0.0, 0.95)
    pieces = [
        piece("Repair receipt replay", "scripts/receipt.py"),
        piece("Register the replay guard tests in the feature map", *areas),
        piece("Add an unrelated user guide", "docs/guide.md"),
    ]
    record = trace_plan.trace(pieces, INTENT, None, now_ms=5, named=NAMED)
    assert [row["kept"] for row in record["pieces"]] == [True, kept, True]
    assert record["verdict"] == "pass"
    assert record["recon"] == hashlib.sha256(NAMED.encode()).hexdigest()


@pytest.mark.feature("trace-plan-recon-protection")
def test_without_a_recon_plan_naming_it_the_protection_piece_is_judged_by_the_classifier(ask):
    ask(0.95, 0.0, 0.95)
    pieces = [piece("a"), piece("Register the guard tests", "tests/receipt/test_replay.py"), piece("c")]
    record = trace_plan.trace(pieces, INTENT, None, now_ms=5)
    assert [row["kept"] for row in record["pieces"]] == [True, False, True]
    assert "recon" not in record


@pytest.mark.feature("trace-plan-recon-protection")
def test_the_protection_ruling_reaches_the_classifier_rule_and_asks_no_coverage():
    fresh = [piece("Register the guard tests", "tests/receipt/test_replay.py")]
    ruled = trace_plan._params(fresh, 0, False, ["c-1"], NAMED)
    judged = trace_plan._params(fresh, 0, False, ["c-1"], "")
    assert (ruled["pieces"][0]["ruling"], ruled["covers"]) == (True, [])
    assert (judged["pieces"][0]["ruling"], len(judged["covers"])) == (False, 1)


@pytest.mark.feature("trace-plan-recon-protection")
def test_a_piece_appended_after_the_recon_plan_changed_retraces_every_piece(ask):
    ask(0.95, 0.0)
    passed = trace_plan.trace([piece("a"), piece("b", "tests/x.py")], INTENT, None)
    fake = ask(0.95, 0.0, 0.95)
    later = trace_plan.trace([piece("a"), piece("b", "tests/x.py"), piece("c")], INTENT, passed, named="tests/x.py")
    [(_, questions, _)] = fake.calls
    assert list(questions) == ["piece_0", "piece_1", "piece_2", "size"]
    assert [row["kept"] for row in later["pieces"]] == [True, True, True]


@pytest.mark.feature("trace-plan-recon-protection")
def test_a_piece_appended_under_the_same_recon_plan_is_traced_alone(ask: Callable[..., Recorder]) -> None:
    ask(0.95, 0.0)
    passed = trace_plan.trace([piece("a"), piece("b", "tests/x.py")], INTENT, None, named="tests/x.py")
    fake = ask(0.95, start=2)
    later = trace_plan.trace([piece("a"), piece("b", "tests/x.py"), piece("c")], INTENT, passed, named="tests/x.py")
    [(_, questions, _)] = fake.calls
    assert list(questions) == ["piece_2", "size"]
    assert "Judge only pieces [3]" in questions["size"].instructions
    assert later["pieces"][:2] == passed["pieces"] and later["recon"] == passed["recon"]


@pytest.mark.parametrize(("p_yes", "kept"), [(0.3, True), (0.29, False), (0.0, False), (1.0, True)])
def test_a_piece_under_three_tenths_is_cut(ask, p_yes, kept):
    ask(p_yes, 0.9, 0.9)
    record = trace_plan.trace([piece("a"), piece("b"), piece("c")], INTENT, None)
    assert record["pieces"][0]["kept"] is kept
    assert record["verdict"] == "pass"


@pytest.mark.parametrize(
    ("p_yes", "verdict"),
    [((0.1, 0.9), "pass"), ((0.1, 0.1, 0.9), "fail"), ((0.1, 0.1, 0.9, 0.9), "pass"), ((0.1, 0.1, 0.1, 0.9), "fail")],
)
def test_a_plan_with_more_than_half_its_pieces_cut_fails_whole(ask, p_yes, verdict):
    ask(*p_yes)
    pieces = [piece(f"piece {i}") for i in range(len(p_yes))]
    record = trace_plan.trace(pieces, INTENT, None)
    assert record["verdict"] == verdict
    cut = sum(1 for p in p_yes if p < 0.3)
    expected = [f"{cut} of {len(p_yes)} pieces are off the task intent, more than half"] if verdict == "fail" else []
    assert record["reasons"] == expected
    assert record["failures"] == (verdict == "fail")


@pytest.mark.parametrize(
    ("score", "confidence", "fails"),
    [(1.4, 0.99, False), (1.6, 0.7, True), (1.6, 0.69, False), (3.0, 0.95, True), (2.0, 1.0, True)],
)
def test_a_plan_sized_above_one_pull_request_at_confidence_fails_whole(ask, score, confidence, fails):
    ask(0.9, score=score, confidence=confidence)
    record = trace_plan.trace([piece("a")], INTENT, None)
    level = round(score)
    assert record["size"] == {"level": level, "name": trace_plan.SIZES[level], "confidence": confidence}
    assert record["verdict"] == ("fail" if fails else "pass")
    if fails:
        name = trace_plan.SIZES[level]
        assert record["reasons"] == [f"the plan is sized {name} at confidence {confidence:.2f}, above one pull request"]


def test_both_failure_reasons_are_given_together(ask):
    ask(0.1, score=3.0, confidence=0.9)
    record = trace_plan.trace([piece("a")], INTENT, None)
    assert record["reasons"] == [
        "1 of 1 pieces are off the task intent, more than half",
        "the plan is sized a whole phase at confidence 0.90, above one pull request",
    ]


BUNDLE = "agentihooks-bundle"
TWO_REPOS = (
    "- a light | src/light | it lights\n- a profile | agentihooks-bundle:profiles/x, agentihooks-bundle:rules | b\n"
)


def test_parse_reads_a_repository_prefix_on_a_piece():
    own, other = trace_plan.parse(TWO_REPOS, "t1")
    assert own == trace_plan.Piece("a light", ("src/light",), "it lights")
    areas = ("agentihooks-bundle:profiles/x", "agentihooks-bundle:rules")
    assert other == trace_plan.Piece("a profile", areas, "b", BUNDLE)
    assert other.key == "a profile | agentihooks-bundle:profiles/x, agentihooks-bundle:rules | b"
    assert trace_plan.repositories([own, other]) == ["", BUNDLE]


@pytest.mark.parametrize("areas", ["src, agentihooks-bundle:rules", "a:src, b:rules"])
def test_parse_refuses_a_piece_naming_two_repositories(areas):
    with pytest.raises(ValueError) as refused:
        trace_plan.parse(f"- fine | a | ok\n- what | {areas} | why", "t1")
    assert str(refused.value) == "plan line 2 names more than one repository; give each repository its own pieces"


def _two_repo_trace(monkeypatch, own, other):
    fake = Recorder({"piece_0": needed(0.9), "piece_1": needed(0.9), "size": size(*own), "size_1": size(*other)})
    monkeypatch.setattr(trace_plan, "decide", fake)
    return fake, trace_plan.trace(trace_plan.parse(TWO_REPOS, "t1"), INTENT, None)


@pytest.mark.feature("trace-plan-per-repository-size")
def test_a_two_repository_plan_with_one_pull_request_each_is_accepted(monkeypatch):
    fake, record = _two_repo_trace(monkeypatch, (1.0, 0.9), (1.0, 0.95))
    assert (record["verdict"], record["reasons"]) == ("pass", [])
    one = {"level": 1, "name": "one pull request"}
    assert record["sizes"] == [
        {"repo": "the task's own repository", **one, "confidence": 0.9},
        {"repo": BUNDLE, **one, "confidence": 0.95},
    ]
    assert record["pieces"][1]["repo"] == BUNDLE and "repo" not in record["pieces"][0]
    state, questions, _ = fake.calls[0]
    assert [p.get("repo") for p in state["pieces"]] == [None, BUNDLE]
    assert BUNDLE in questions["size_1"].instructions
    assert "the task's own repository" in questions["size"].instructions


def test_a_two_repository_plan_names_the_repository_whose_slice_is_too_big(monkeypatch):
    _, record = _two_repo_trace(monkeypatch, (1.0, 0.9), (2.0, 0.8))
    assert record["verdict"] == "fail"
    assert record["reasons"] == [
        f"the slice in {BUNDLE} is sized several pull requests at confidence 0.80, above one pull request"
    ]
    assert record["size"] == {"level": 2, "name": "several pull requests", "confidence": 0.8}


def test_a_plan_grown_into_a_new_repository_is_traced_and_sized_whole(monkeypatch):
    own, other = trace_plan.parse(TWO_REPOS, "t1")
    monkeypatch.setattr(trace_plan, "decide", Recorder({"piece_0": needed(0.9), "size": size(1.0, 0.9)}))
    previous = trace_plan.trace([own], INTENT, None)
    fake = Recorder({"piece_0": needed(0.9), "piece_1": needed(0.9), "size": size(1.0, 0.9), "size_1": size(2.0, 0.9)})
    monkeypatch.setattr(trace_plan, "decide", fake)
    record = trace_plan.trace([own, other], INTENT, previous)
    assert sorted(fake.calls[-1][1]) == ["piece_0", "piece_1", "size", "size_1"]
    assert record["verdict"] == "fail"


def test_a_plan_grown_inside_its_repositories_traces_only_the_new_piece(monkeypatch: pytest.MonkeyPatch) -> None:
    own, other = trace_plan.parse(TWO_REPOS, "t1")
    _, previous = _two_repo_trace(monkeypatch, (1.0, 0.9), (1.0, 0.9))
    more = trace_plan.Piece("a rule", ("agentihooks-bundle:rules/y",), "c", BUNDLE)
    fake = Recorder({"piece_2": needed(0.9), "size": size(1.0, 0.9)})
    monkeypatch.setattr(trace_plan, "decide", fake)
    record = trace_plan.trace([own, other, more], INTENT, previous)
    assert sorted(fake.calls[0][1]) == ["piece_2", "size"]
    assert f"slice in {BUNDLE}? Judge only pieces [3]" in fake.calls[0][1]["size"].instructions
    assert (record["verdict"], record["sizes"]) == ("pass", previous["sizes"])


@pytest.mark.feature("trace-plan-per-repository-size")
def test_a_single_repository_plan_sized_above_one_pull_request_is_refused(ask):
    ask(0.9, 0.9, score=2.0, confidence=0.9)
    record = trace_plan.trace(trace_plan.parse("- a | src | b\n- c | lib | d\n", "t1"), INTENT, None)
    assert record["verdict"] == "fail"
    assert record["reasons"] == ["the plan is sized several pull requests at confidence 0.90, above one pull request"]
    assert "sizes" not in record


def test_failures_add_up_across_plans_and_filed_pieces_carry(ask):
    ask(0.1)
    previous = {"verdict": "fail", "plan_hash": "old", "failures": 1, "filed": ["x"], "accepted": ["y"], "pieces": []}
    record = trace_plan.trace([piece("a")], INTENT, previous)
    assert (record["verdict"], record["failures"], record["filed"], record["accepted"]) == ("fail", 2, ["x"], ["y"])
    ask(0.9)
    record = trace_plan.trace([piece("a")], INTENT, previous)
    assert (record["verdict"], record["failures"]) == ("pass", 1)


def test_no_classifier_answer_is_unchecked_with_every_piece_kept(ask):
    ask(error=ClassifierUnavailable("down"))
    previous = {"verdict": "fail", "plan_hash": "old", "failures": 1, "filed": ["x"], "pieces": []}
    record = trace_plan.trace([piece("a"), piece("b")], INTENT, previous, now_ms=7)
    assert record == {
        "verdict": "unchecked",
        "plan_hash": trace_plan.plan_hash([piece("a"), piece("b")], {}),
        "pieces": [
            {"what": "a", "areas": ["src"], "why": "the task needs it", "probability": None, "kept": True},
            {"what": "b", "areas": ["src"], "why": "the task needs it", "probability": None, "kept": True},
        ],
        "size": None,
        "reasons": ["the classifier did not answer"],
        "source": "",
        "calibrated": False,
        "failures": 1,
        "filed": ["x"],
        "accepted": [],
        "at": 7,
    }


def test_an_uncalibrated_answer_records_its_source(monkeypatch):
    fake = Recorder(answers(0.9), source="claude-haiku", calibrated=False)
    monkeypatch.setattr(trace_plan, "decide", fake)
    record = trace_plan.trace([piece("a")], INTENT, None)
    assert (record["source"], record["calibrated"]) == ("claude-haiku", False)


def test_a_piece_appended_to_a_passing_plan_is_traced_alone(ask: Callable[..., Recorder]) -> None:
    first = [piece("walls"), piece("a light")]
    ask(0.9, 0.9)
    passed = trace_plan.trace(first, INTENT, None)
    passed["filed"], passed["accepted"] = ["k"], ["j"]
    fake = ask(0.2, start=2)
    fake.source, fake.calibrated = "claude-haiku", False
    later = trace_plan.trace([*first, piece("a generator")], INTENT, passed, now_ms=9)
    assert (later["source"], later["calibrated"], later["at"]) == ("claude-haiku", False, 9)
    [(state, questions, _)] = fake.calls
    assert state["pieces"] == [{"piece": 3, "what": "a generator", "areas": ["src"], "why": "the task needs it"}]
    assert list(questions) == ["piece_2", "size"]
    assert "Judge only pieces [3]" in questions["size"].instructions
    assert later["pieces"][:2] == passed["pieces"]
    assert later["pieces"][2] == {
        "what": "a generator",
        "areas": ["src"],
        "why": "the task needs it",
        "probability": 0.2,
        "kept": False,
    }
    assert (later["verdict"], later["size"], later["reasons"], later["filed"]) == ("pass", passed["size"], [], ["k"])
    assert later["accepted"] == ["j"]
    assert later["plan_hash"] == trace_plan.plan_hash([*first, piece("a generator")], {})


def test_an_appended_piece_with_no_answer_leaves_the_plan_unchecked(ask):
    ask(0.9)
    passed = trace_plan.trace([piece("walls")], INTENT, None)
    ask(error=ClassifierUnavailable("down"))
    later = trace_plan.trace([piece("walls"), piece("light")], INTENT, passed)
    assert (later["verdict"], later["size"]) == ("unchecked", passed["size"])
    assert later["pieces"] == [passed["pieces"][0], {**passed["pieces"][0], "what": "light", "probability": None}]


def test_a_trace_without_a_clock_stamps_the_time_in_milliseconds(ask):
    ask(0.9)
    before = int(time.time() * 1000)
    record = trace_plan.trace([piece("a")], INTENT, None)
    assert before <= record["at"] <= int(time.time() * 1000)


@pytest.mark.parametrize(
    "previous",
    [
        {"verdict": "fail", "pieces": [{"what": "walls", "areas": ["src"], "why": "the task needs it"}]},
        {"verdict": "unchecked", "pieces": [{"what": "walls", "areas": ["src"], "why": "the task needs it"}]},
        {"verdict": "pass", "pieces": [{"what": "roof", "areas": ["src"], "why": "the task needs it"}]},
        {"verdict": "pass", "pieces": [{"what": "walls", "areas": ["src"], "why": "the task needs it"}] * 2},
        {"verdict": "pass", "pieces": [{"what": "walls", "areas": ["src"], "why": "the task needs it"}] * 3},
        {
            "verdict": "pass",
            "pieces": [
                {"what": "walls", "areas": ["src"], "why": "the task needs it"},
                {"what": "light", "areas": ["src"], "why": "the task needs it"},
            ],
        },
    ],
)
def test_a_changed_failed_or_unchecked_plan_is_traced_whole(ask, previous):
    fake = ask(0.9, 0.9)
    trace_plan.trace([piece("walls"), piece("light")], INTENT, {**previous, "plan_hash": "old"})
    [(state, questions, _)] = fake.calls
    assert len(state["pieces"]) == 2 and "size" in questions


# run


class Ledger(LedgerItems):
    def __init__(self, refuse=False):
        self.followups, self.refuse, self.ids, self.doc = [], refuse, [], {}

    def followup_once(self, slug, text, by, op_id):
        assert (slug, by) == ("sw", "engineer@1-1")
        self.followups.append(text)
        self.ids.append(op_id)
        return not self.refuse

    def state(self, slug):
        assert slug == "sw"
        return self.doc


def write_plan(folder, text=DOGHOUSE):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plan.md").write_text(text)


def rows(home):
    return gate_log.recent("sw", 100, home)


def run(folder, ledger, home, mode="observe", now_ms=11):
    return trace_plan.run(folder, INTENT, ledger, WHO, mode, home=home, now_ms=now_ms)


def test_run_files_each_cut_piece_once_and_writes_the_verdict(ask: Callable[..., Recorder], tmp_path: Path) -> None:
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    ask(0.9, 0.8, 0.1)
    record, block = run(folder, ledger, home)
    assert (block, record["at"]) == (False, 11)
    assert ledger.followups == ["Cut from the plan: a diesel generator"]
    assert ledger.ids == [trace_plan.cut_id(WHO, "a diesel generator | power/generator | it powers the light")]
    assert record["accepted"] == ["a diesel generator | power/generator | it powers the light"]
    assert record["filed"] == []
    assert json.loads((folder / "plan-verdict.json").read_text()) == record
    [row] = rows(home)
    assert {k: row[k] for k in ("gate", "kind", "agent", "task", "reason")} == {
        "gate": "trace-plan",
        "kind": "count",
        "agent": "engineer@1-1",
        "task": "t1",
        "reason": "cut: a diesel generator",
    }
    write_plan(folder, DOGHOUSE + "- a dog bed | doghouse/bed | the dog sleeps on it\n")
    fake = ask(0.9, start=3)
    record, _ = run(folder, ledger, home)
    assert len(fake.calls) == 1
    assert ledger.followups == ["Cut from the plan: a diesel generator"]
    assert len(record["pieces"]) == 4 and len(rows(home)) == 1


def test_run_files_no_cut_for_a_piece_the_master_authorized_outside_the_description(monkeypatch, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    covered(monkeypatch, 0.9, 0.8, 0.0, covers=[("covers_0_0", 0.0), ("covers_1_0", 0.0), ("covers_2_0", 0.8)])
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    record, block = trace_plan.run(folder, state, ledger, WHO, "enforce", home=home, now_ms=11)
    assert (block, record["verdict"], record["accepted"]) == (False, "pass", [])
    assert ledger.followups == [] and rows(home) == []
    assert record["pieces"][2] == {
        "what": "a diesel generator",
        "areas": ["power/generator"],
        "why": "it powers the light",
        "probability": 0.0,
        "kept": True,
        "authorized": "c-41a905ae9d",
    }
    assert trace_plan.report("t1", record, block)["authorized"] == [
        {"what": "a diesel generator", "authorization": "c-41a905ae9d"}
    ]


def test_a_new_authorization_retraces_an_unchanged_plan(monkeypatch, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    covered(monkeypatch, 0.9, 0.8, 0.0)
    run(folder, ledger, home)
    fake = covered(monkeypatch, 0.9, 0.8, 0.0, covers=[("covers_0_0", 0.0), ("covers_1_0", 0.0), ("covers_2_0", 0.8)])
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    record, _ = trace_plan.run(folder, state, ledger, WHO, "observe", home=home, now_ms=12)
    assert len(fake.calls) == 1 and [row["kept"] for row in record["pieces"]] == [True, True, True]
    assert trace_plan.run(folder, state, ledger, WHO, "observe", home=home, now_ms=13)[0] == record
    assert len(fake.calls) == 1


@pytest.mark.feature("trace-plan-recon-protection")
def test_a_changed_recon_plan_retraces_an_unchanged_plan_once_and_keeps_its_protection_piece(ask, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(
        folder,
        "- Repair receipt replay | scripts/receipt.py | the task needs it\n"
        "- Register the guard tests | tests/receipt/test_replay.py | protect the replay\n"
        "- a dog bed | doghouse/bed | the dog sleeps on it\n",
    )
    fake = ask(0.95, 0.0, 0.95)
    record, _ = run(folder, ledger, home)
    assert [row["kept"] for row in record["pieces"]] == [True, False, True]
    assert "recon" not in record
    (folder / "recon.md").write_text(
        "## Code areas touched\nscripts/receipt.py\n## What might break\nreplay\n## Regression tests\n"
        "tests/receipt/test_replay.py\n"
    )
    record, _ = run(folder, ledger, home, now_ms=12)
    assert len(fake.calls) == 2
    assert [row["kept"] for row in record["pieces"]] == [True, True, True]
    assert record["recon"] == hashlib.sha256(b"scripts/receipt.py\ntests/receipt/test_replay.py").hexdigest()
    assert run(folder, ledger, home, now_ms=13)[0] == record
    assert len(fake.calls) == 2


def test_a_retrace_for_a_new_authorization_counts_no_new_failed_plan(monkeypatch, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    covered(monkeypatch, 0.0, 0.0, 0.9)
    assert run(folder, ledger, home, mode="enforce")[0]["failures"] == 1
    covered(monkeypatch, 0.0, 0.0, 0.9, covers=[(f"covers_{n}_0", 0.0) for n in range(3)])
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    record, block = trace_plan.run(folder, state, ledger, WHO, "enforce", home=home, now_ms=12)
    assert (record["verdict"], record["failures"], block) == ("fail", 1, False)


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_a_new_authorization_on_a_passed_plan_asks_no_size_question_and_keeps_its_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pieces = [piece("a"), piece("b"), piece("c")]
    covered(monkeypatch, 0.9, 0.9, 0.9, confidence=0.6)
    passed = trace_plan.trace(pieces, INTENT, None)
    covers = [(f"covers_{n}_0", 0.0) for n in range(3)]
    fake = covered(monkeypatch, 0.9, 0.9, 0.9, score=2.0, confidence=0.7, covers=covers)
    later = trace_plan.trace(pieces, {**INTENT, "scope authorizations": [AUTHORIZED]}, passed)
    [(_, questions, _)] = fake.calls
    assert list(questions) == ["piece_0", "piece_1", "piece_2", "covers_0_0", "covers_1_0", "covers_2_0"]
    assert (later["verdict"], later["size"], later["reasons"], later["failures"]) == ("pass", passed["size"], [], 0)
    assert later["authorizations"] == ["c-41a905ae9d"]


@pytest.mark.feature("trace-plan-authorization-keeps-size")
@pytest.mark.parametrize("authorized", [False, True])
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("score", [0.0, 2.0])
def test_new_or_changed_pieces_are_sized_without_finished_pieces(
    monkeypatch: pytest.MonkeyPatch, authorized: bool, changed: bool, score: float
) -> None:
    covered(monkeypatch, 0.9, 0.9, confidence=0.6)
    passed = trace_plan.trace([piece("a"), piece("b")], INTENT, None)
    pieces = [piece("a"), piece("b", "src/other")] if changed else [piece("a"), piece("b"), piece("c")]
    covers = [(f"covers_{n}_0", 0.0) for n in range(len(pieces))] if authorized else []
    fake = covered(monkeypatch, *[0.9] * len(pieces), score=score, confidence=0.7, covers=covers)
    state = {**INTENT, "scope authorizations": [AUTHORIZED]} if authorized else INTENT
    later = trace_plan.trace(pieces, state, passed)
    [(_, questions, _)] = fake.calls
    assert f"Judge only pieces {[2] if changed else [3]}" in questions["size"].instructions
    if score == 0.0:
        assert (later["verdict"], later["size"], later["failures"], later["reasons"]) == ("pass", passed["size"], 0, [])
    else:
        assert (later["verdict"], later["size"]["level"], later["failures"]) == ("fail", 2, 1)
        assert later["reasons"] == [
            "the plan is sized several pull requests at confidence 0.70, above one pull request"
        ]


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_a_new_authorization_on_a_passed_plan_writes_no_trace_deny_and_never_blocks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    first = {**INTENT, "scope authorizations": [AUTHORIZED]}
    covered(monkeypatch, 0.9, 0.9, 0.9, confidence=0.6, covers=[(f"covers_{n}_0", 0.0) for n in range(3)])
    passed, _ = trace_plan.run(folder, first, ledger, WHO, "enforce", home=home, now_ms=11)
    for n, authorizations in enumerate(([AUTHORIZED, SECOND], [SECOND]), start=12):
        state = {**INTENT, "scope authorizations": authorizations}
        covers = [(f"covers_{i}_{g}", 0.0) for i in range(3) for g in range(len(authorizations))]
        fake = covered(monkeypatch, 0.9, 0.9, 0.9, score=2.0, confidence=0.7, covers=covers)
        record, block = trace_plan.run(folder, state, ledger, WHO, "enforce", home=home, now_ms=n)
        assert "size" not in fake.calls[0][1]
        assert (record["verdict"], record["failures"], block, record["size"]) == ("pass", 0, False, passed["size"])
    assert [row for row in rows(home) if row["gate"] == "trace-plan"] == []


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_a_changed_piece_under_a_new_authorization_is_still_sized(monkeypatch: pytest.MonkeyPatch) -> None:
    covered(monkeypatch, 0.9, 0.9, confidence=0.6)
    passed = trace_plan.trace([piece("a"), piece("b")], INTENT, None)
    covers = [("covers_0_0", 0.0), ("covers_1_0", 0.0)]
    fake = covered(monkeypatch, 0.9, 0.9, score=2.0, confidence=0.7, covers=covers)
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    later = trace_plan.trace([piece("a"), piece("b", "src/other")], state, passed)
    [(_, questions, _)] = fake.calls
    assert "size" in questions
    assert (later["verdict"], later["size"]["confidence"], later["failures"]) == ("fail", 0.7, 1)


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_a_new_authorization_still_fails_a_passed_plan_whose_pieces_are_now_mostly_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pieces = [piece("a"), piece("b"), piece("c")]
    covered(monkeypatch, 0.9, 0.9, 0.9, confidence=0.6)
    passed = trace_plan.trace(pieces, INTENT, None)
    covered(monkeypatch, 0.0, 0.0, 0.9, covers=[(f"covers_{n}_0", 0.0) for n in range(3)])
    later = trace_plan.trace(pieces, {**INTENT, "scope authorizations": [AUTHORIZED]}, passed)
    assert (later["verdict"], later["failures"]) == ("fail", 0)
    assert later["reasons"] == ["2 of 3 pieces are off the task intent, more than half"]


def test_an_unchanged_passed_plan_rechecks_intent_without_sizing_again(monkeypatch: pytest.MonkeyPatch) -> None:
    pieces = [piece("a"), piece("b"), piece("c")]
    covered(monkeypatch, 0.9, 0.9, 0.9, confidence=0.6)
    passed = trace_plan.trace(pieces, INTENT, None)
    fake = covered(monkeypatch, 0.0, 0.0, 0.9)
    later = trace_plan.trace(pieces, INTENT, passed)
    [(_, questions, _)] = fake.calls
    assert list(questions) == ["piece_0", "piece_1", "piece_2"]
    assert [row["kept"] for row in later["pieces"]] == [False, False, True]
    assert (later["verdict"], later["size"], later["failures"]) == ("fail", passed["size"], 0)
    assert later["reasons"] == ["2 of 3 pieces are off the task intent, more than half"]


@pytest.mark.feature("trace-plan-authorization-keeps-size")
@pytest.mark.parametrize("unchecked", [False, True])
def test_a_new_authorization_still_sizes_a_failed_or_unchecked_plan_with_a_matching_hash(
    monkeypatch: pytest.MonkeyPatch, unchecked: bool
) -> None:
    pieces = [piece("a"), piece("b"), piece("c")]
    if unchecked:
        monkeypatch.setattr(trace_plan, "decide", Recorder(error=ClassifierUnavailable("down")))
    else:
        covered(monkeypatch, 0.9, 0.9, 0.9, score=2.0, confidence=0.9)
    previous = trace_plan.trace(pieces, INTENT, None)
    assert previous["verdict"] == ("unchecked" if unchecked else "fail")
    fake = covered(
        monkeypatch, 0.9, 0.9, 0.9, score=2.0, confidence=0.9, covers=[(f"covers_{n}_0", 0.0) for n in range(3)]
    )
    later = trace_plan.trace(pieces, {**INTENT, "scope authorizations": [AUTHORIZED]}, previous)
    [(_, questions, _)] = fake.calls
    assert "size" in questions
    assert (later["verdict"], later["size"]["level"], later["size"]["confidence"]) == ("fail", 2, 0.9)
    assert later["failures"] == previous["failures"]


@pytest.mark.feature("trace-plan-authorization-keeps-size")
@pytest.mark.parametrize("unchecked", [False, True])
def test_a_piece_appended_to_a_failed_or_unchecked_plan_with_a_matching_hash_asks_every_piece(
    monkeypatch: pytest.MonkeyPatch, unchecked: bool
) -> None:
    pieces = [piece("a"), piece("b")]
    if unchecked:
        monkeypatch.setattr(trace_plan, "decide", Recorder(error=ClassifierUnavailable("down")))
    else:
        covered(monkeypatch, 0.9, 0.9, score=2.0, confidence=0.9)
    previous = trace_plan.trace(pieces, INTENT, None)
    fake = covered(monkeypatch, 0.9, 0.9, 0.9)
    later = trace_plan.trace([*pieces, piece("c")], INTENT, previous)
    [(state, questions, _)] = fake.calls
    assert [row["piece"] for row in state["pieces"]] == [1, 2, 3]
    assert list(questions) == ["piece_0", "piece_1", "piece_2", "size"]
    assert "Judge only pieces [1, 2, 3]" in questions["size"].instructions
    assert later["verdict"] == "pass"


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_a_new_authorization_under_the_same_recon_plan_keeps_the_size_and_sizes_only_new_pieces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pieces = [piece("a"), piece("b")]
    covered(monkeypatch, 0.9, 0.9, confidence=0.6)
    passed = trace_plan.trace(pieces, INTENT, None, named="tests/x.py")
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    covers = [("covers_0_0", 0.0), ("covers_1_0", 0.0)]
    fake = covered(monkeypatch, 0.9, 0.9, score=2.0, confidence=0.9, covers=covers)
    later = trace_plan.trace(pieces, state, passed, named="tests/x.py")
    assert "size" not in fake.calls[0][1]
    assert (later["verdict"], later["size"]) == ("pass", passed["size"])
    fake = covered(monkeypatch, 0.9, start=2, score=0.0, confidence=0.9, covers=[("covers_2_0", 0.0)])
    grown = trace_plan.trace([*pieces, piece("c")], state, later, named="tests/x.py")
    [(_, questions, _)] = fake.calls
    assert list(questions) == ["piece_2", "covers_2_0", "size"]
    assert "Judge only pieces [3]" in questions["size"].instructions
    assert (grown["verdict"], grown["size"], "sizes" in grown) == ("pass", passed["size"], False)


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_a_plan_retraced_whole_after_its_recon_plan_changed_drops_the_earlier_larger_size(
    ask: Callable[..., Recorder],
) -> None:
    ask(0.9, 0.9, confidence=0.6)
    passed = trace_plan.trace([piece("a"), piece("b")], INTENT, None)
    fake = ask(0.9, 0.9, 0.9, score=0.0)
    later = trace_plan.trace([piece("a"), piece("b"), piece("c")], INTENT, passed, named="tests/x.py")
    assert "Judge only pieces [1, 2, 3]" in fake.calls[0][1]["size"].instructions
    assert later["size"] == {"level": 0, "name": "trivial", "confidence": 0.9}


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_a_smaller_new_piece_keeps_each_repository_size_of_a_passed_two_repository_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own, other = trace_plan.parse(TWO_REPOS, "t1")
    _, previous = _two_repo_trace(monkeypatch, (1.0, 0.6), (1.0, 0.5))
    more = trace_plan.Piece("a rule", ("agentihooks-bundle:rules/y",), "c", BUNDLE)
    monkeypatch.setattr(trace_plan, "decide", Recorder({"piece_2": needed(0.9), "size": size(0.0, 0.9)}))
    record = trace_plan.trace([own, other, more], INTENT, previous)
    assert record["sizes"] == previous["sizes"]
    assert record["size"] == {"level": 1, "name": "one pull request", "confidence": 0.6}


@pytest.mark.feature("trace-plan-authorization-keeps-size")
def test_no_classifier_answer_on_a_new_authorization_keeps_each_repository_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, passed = _two_repo_trace(monkeypatch, (1.0, 0.6), (1.0, 0.5))
    monkeypatch.setattr(trace_plan, "decide", Recorder(error=ClassifierUnavailable("down")))
    state = {**INTENT, "scope authorizations": [AUTHORIZED]}
    later = trace_plan.trace(trace_plan.parse(TWO_REPOS, "t1"), state, passed)
    assert (later["verdict"], later["size"], later["sizes"]) == ("unchecked", passed["size"], passed["sizes"])


def test_run_saves_the_pass_and_accepts_a_cut_only_after_its_follow_up_lands(ask, tmp_path):
    from scripts.swarm.store import SwarmError

    class Failing(Ledger):
        def followup_once(self, slug, text, by, op_id):
            self.ids.append(op_id)
            raise SwarmError("ledger sw: connection reset")

    folder, home, failing = tmp_path / "t1", tmp_path / "home", Failing()
    write_plan(folder)
    ask(0.9, 0.8, 0.1)
    with pytest.raises(SwarmError):
        run(folder, failing, home)
    saved = json.loads((folder / "plan-verdict.json").read_text())
    assert (saved["verdict"], saved["accepted"], rows(home)) == ("pass", [], [])
    fake, ledger = ask(0.1, 0.1, 0.9), Ledger()
    record, block = run(folder, ledger, home, now_ms=99)
    assert (fake.calls, block, record["at"]) == ([], False, 11)
    assert ledger.ids == failing.ids
    assert json.loads((folder / "plan-verdict.json").read_text())["accepted"] == [
        "a diesel generator | power/generator | it powers the light"
    ]
    assert [row["reason"] for row in rows(home)] == ["cut: a diesel generator"]
    run(folder, ledger, home)
    assert len(ledger.ids) == 1


def test_a_legacy_filed_cut_is_resent_only_when_the_ledger_lacks_its_text(ask, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    ask(0.9, 0.8, 0.1)
    run(folder, ledger, home)
    record = json.loads((folder / "plan-verdict.json").read_text())
    record["filed"] = record.pop("accepted")
    (folder / "plan-verdict.json").write_text(json.dumps(record))
    ledger.doc = {"followups": [{"id": "add_item-1", "text": "Cut from the plan: a diesel generator"}]}
    run(folder, ledger, home)
    assert len(ledger.ids) == 1
    (folder / "plan-verdict.json").write_text(json.dumps(record))
    ledger.doc = {}
    run(folder, ledger, home)
    assert len(ledger.ids) == 2 and ledger.ids[0] == ledger.ids[1]
    assert json.loads((folder / "plan-verdict.json").read_text())["accepted"] == record["filed"]


def test_a_cut_queued_while_the_ledger_is_down_stays_unaccepted_and_resends_its_identity(ask, tmp_path):
    folder, home, queued = tmp_path / "t1", tmp_path / "home", Ledger(refuse=True)
    write_plan(folder)
    ask(0.9, 0.8, 0.1)
    record, _ = run(folder, queued, home)
    assert (record["verdict"], record["accepted"], rows(home)) == ("pass", [], [])
    assert json.loads((folder / "plan-verdict.json").read_text())["accepted"] == []
    ledger = Ledger()
    record, _ = run(folder, ledger, home)
    assert ledger.ids == queued.ids and len(ledger.ids) == 1
    assert record["accepted"] == ["a diesel generator | power/generator | it powers the light"]
    assert [row["reason"] for row in rows(home)] == ["cut: a diesel generator"]


def test_a_refused_cut_does_not_stop_the_next_cut_in_the_same_run(ask, tmp_path):
    class RefusesFirst(Ledger):
        def followup_once(self, slug, text, by, op_id):
            return super().followup_once(slug, text, by, op_id) and len(self.ids) > 1

    folder, home, ledger = tmp_path / "t1", tmp_path / "home", RefusesFirst()
    write_plan(folder, DOGHOUSE + "- a dog bed | doghouse/bed | the dog sleeps on it\n")
    ask(0.9, 0.8, 0.1, 0.1)
    record, _ = run(folder, ledger, home)
    assert ledger.followups == ["Cut from the plan: a diesel generator", "Cut from the plan: a dog bed"]
    assert record["accepted"] == ["a dog bed | doghouse/bed | the dog sleeps on it"]
    assert [row["reason"] for row in rows(home)] == ["cut: a dog bed"]


def test_followup_once_reports_a_queued_write_as_not_accepted(monkeypatch):
    from scripts.swarm import ledger_client

    sent = []
    answers = iter([{"queued": "cut-1"}, {"followups": []}])
    monkeypatch.setattr(
        ledger_client.LedgerClient, "_call", lambda self, slug, ops: sent.append((slug, ops)) or next(answers)
    )
    client = ledger_client.LedgerClient()
    assert client.followup_once("sw", "Cut from the plan: a light", "engineer@1-1", "cut-1") is False
    assert client.followup_once("sw", "Cut from the plan: a light", "engineer@1-1", "cut-1") is True
    [(slug, [op])] = sent[:1]
    assert (slug, op["op"], op["id"], op["by"], op["list"], op["text"]) == (
        "sw",
        "add_item",
        "cut-1",
        "engineer@1-1",
        "followups",
        "Cut from the plan: a light",
    )


def test_a_cut_identity_is_stable_and_names_swarm_task_and_piece():
    key = "a diesel generator | power/generator | it powers the light"
    digest = hashlib.sha256(f"sw\nt1\n{key}".encode()).hexdigest()[:16]
    assert trace_plan.cut_id(WHO, key) == f"cut-{digest}"
    other = Who(name="engineer@1-1", swarm="sw", task="t2")
    assert trace_plan.cut_id(other, key) != trace_plan.cut_id(WHO, key)


def test_a_later_cut_is_filed_beside_the_earlier_one(ask: Callable[..., Recorder], tmp_path: Path) -> None:
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    ask(0.9, 0.8, 0.1)
    run(folder, ledger, home)
    write_plan(folder, DOGHOUSE + "- a dog bed | doghouse/bed | the dog sleeps on it\n")
    ask(0.1, start=3)
    record, _ = run(folder, ledger, home)
    assert record["accepted"] == [
        "a diesel generator | power/generator | it powers the light",
        "a dog bed | doghouse/bed | the dog sleeps on it",
    ]


def test_run_on_an_unchanged_plan_asks_nothing_and_writes_nothing(ask, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    ask(0.1, 0.1, 0.9)
    first, _ = run(folder, ledger, home)
    fake = ask(0.9, 0.9, 0.9)
    again, block = run(folder, ledger, home, now_ms=99)
    assert (again, block, fake.calls) == (first, False, [])
    assert again["failures"] == 1 and len(rows(home)) == 1


@pytest.mark.parametrize("field", ["task", "task intent"])
@pytest.mark.parametrize("append", [False, True])
def test_rewritten_task_text_retraces_every_piece(ask, tmp_path, field, append):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    state = {**INTENT, "task": "Build the doghouse", "task intent": "Keep the dog warm"}
    write_plan(folder)
    ask(0.9, 0.9, 0.1)
    first, _ = trace_plan.run(folder, state, ledger, WHO, "observe", home=home, now_ms=11)
    state[field] = "Keep the generator too"
    if append:
        write_plan(folder, DOGHOUSE + "- a switch | doghouse/switch | turn the light on\n")
    fake = ask(*([0.9] * (4 if append else 3)))
    again, block = trace_plan.run(folder, state, ledger, WHO, "observe", home=home, now_ms=22)
    assert len(fake.calls) == 1
    assert again["plan_hash"] != first["plan_hash"]
    assert all(row["kept"] for row in again["pieces"])
    assert again["at"] == 22 and not block
    assert len(fake.calls[0][0]["pieces"]) == (4 if append else 3)
    assert fake.calls[0][0][field] == state[field]
    fake = ask(0.1, 0.1, 0.1)
    reused, block = trace_plan.run(folder, state, ledger, WHO, "observe", home=home, now_ms=33)
    assert (reused, block, fake.calls) == (again, False, [])


def test_run_files_nothing_for_a_failed_plan_and_logs_the_would_be_refusal(ask, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    ask(0.1, 0.1, 0.9, score=3.0, confidence=0.8)
    record, block = run(folder, ledger, home)
    assert (record["verdict"], block, ledger.followups) == ("fail", False, [])
    [row] = rows(home)
    assert (row["gate"], row["kind"], row["reason"]) == (
        "trace-plan",
        "observe",
        "2 of 3 pieces are off the task intent, more than half and "
        "the plan is sized a whole phase at confidence 0.80, above one pull request",
    )


@pytest.mark.parametrize(
    ("mode", "kind", "blocks"), [("enforce", "deny", True), ("observe", "observe", False), ("off", None, False)]
)
def test_the_second_failed_plan_blocks_only_when_enforced(ask, tmp_path, mode, kind, blocks):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    ask(0.1, 0.1, 0.9)
    _, first = run(folder, ledger, home, mode)
    assert first is False
    write_plan(folder, DOGHOUSE.replace("diesel", "petrol"))
    record, second = run(folder, ledger, home, mode)
    assert (record["failures"], second) == (2, blocks)
    assert [row["kind"] for row in rows(home)] == ([kind, kind] if kind else [])


def test_run_logs_an_unchecked_plan_as_fail_open(ask, tmp_path):
    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    ask(error=ClassifierUnavailable("down"))
    record, block = run(folder, ledger, home, "enforce")
    assert (record["verdict"], block, ledger.followups) == ("unchecked", False, [])
    [row] = rows(home)
    assert (row["gate"], row["kind"], row["reason"]) == ("trace-plan", "fail-open", "the classifier did not answer")


@pytest.mark.wall_clock
@pytest.mark.feature("plan-checker-silent")
@pytest.mark.parametrize("recovered", [0.1, 0.9])
def test_a_classifier_that_never_answers_allows_work_and_retries_before_landing(
    ask: Callable[..., Recorder], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, recovered: float
) -> None:
    import sys

    from hooks.classifier import fallbacks
    from hooks.classifier.result import DecisionRequest
    from scripts.gates import build

    folder, home, ledger = tmp_path / "t1", tmp_path / "home", Ledger()
    write_plan(folder)
    monkeypatch.setenv("AGENTIHOOKS_CLASSIFIER_FALLBACK_TIMEOUT_S", "0.1")
    attempts = []

    def silent(state: dict[str, Any], questions: dict[str, Any], **kwargs: object) -> DecisionResult:
        attempts.append(state)
        try:
            fallbacks._run(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                DecisionRequest(state, questions),
                tmp_path,
            )
        except fallbacks.BackendFailure as exc:
            raise ClassifierUnavailable(str(exc)) from exc
        raise AssertionError("the sleeping classifier answered")

    monkeypatch.setattr(trace_plan, "decide", silent)
    started = time.monotonic()
    first, blocked = run(folder, ledger, home, "enforce")
    assert (first["verdict"], blocked) == ("unchecked", False)
    assert build.plan_areas(folder, WHO, (), INTENT) == ("unchecked", [])
    again, blocked = run(folder, ledger, home, "enforce", now_ms=22)
    assert (again["verdict"], blocked, len(attempts), again["at"]) == ("unchecked", False, 2, 22)
    assert time.monotonic() - started < 10
    answering = ask(recovered, recovered, recovered)
    final, blocked = run(folder, ledger, home, "enforce", now_ms=33)
    expected = "pass" if recovered == 0.9 else "fail"
    assert (final["verdict"], blocked, len(answering.calls)) == (expected, False, 1)
    assert build.plan_areas(folder, WHO, (), INTENT)[0] == expected


@pytest.mark.feature("plan-checker-silent")
def test_launch_and_report_say_unchecked_is_no_verdict_and_require_retry_before_landing() -> None:
    from scripts.swarm import prompt

    launch = " ".join(prompt.RECON_FIRST)
    assert "unchecked is no verdict" in launch
    assert "edits are allowed and counted" in launch
    assert "run trace-plan again before landing" in launch
    assert "A refusing verdict stops an edit or commit" in launch
    assert "before a passing verdict" not in launch
    record = {"verdict": "unchecked", "pieces": [], "reasons": [trace_plan.NO_ANSWER]}
    assert "unchecked is no verdict" in trace_plan.report("t1", record, False)["next"]
    assert "run trace-plan again before landing" in trace_plan.report("t1", record, False)["next"]


def test_run_needs_a_plan_file(tmp_path):
    with pytest.raises(ValueError) as refused:
        run(tmp_path / "t1", Ledger(), tmp_path / "home")
    assert str(refused.value) == f"write the plan first: {tmp_path / 't1' / 'plan.md'}, {trace_plan.FORMAT}"


@pytest.mark.parametrize(("mode", "kind"), [("enforce", "deny"), ("observe", "observe"), ("off", None)])
@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        (None, "write the plan first"),
        ("- a light\n", "plan line 1 is not a piece"),
        ("- fix Run 38842603017 failed | a | b\n", "plan line 1: the ledger would refuse its follow up"),
        ("prose only\n", "the plan holds no pieces"),
    ],
)
def test_run_logs_every_refusal_by_its_mode_before_raising(ask, tmp_path, mode, kind, text, refusal):
    folder, home = tmp_path / "t1", tmp_path / "home"
    if text is not None:
        write_plan(folder, text)
    fake = ask(0.9)
    with pytest.raises(ValueError) as refused:
        trace_plan.run(folder, INTENT, Ledger(), WHO, mode, home=home)
    assert str(refused.value).startswith(refusal) and fake.calls == []
    expected = [("trace-plan", kind, WHO.name, WHO.task, str(refused.value))] if kind else []
    assert [(r["gate"], r["kind"], r["agent"], r["task"], r["reason"]) for r in rows(home)] == expected


def test_run_accepts_a_task_identifier_the_ledger_would_refuse_in_prose(ask, tmp_path):
    folder = tmp_path / "t1"
    write_plan(folder, "- a light | a | b\n")
    fake = ask(0.9)
    who = Who(name="engineer@1-1", swarm="sw", task="my_task")
    record, block = trace_plan.run(folder, INTENT, Ledger(), who, "observe", home=tmp_path / "home")
    assert record["verdict"] == "pass" and not block
    assert len(fake.calls) == 1


@pytest.mark.parametrize("task_id", ["fx-8be892c4", "fx-8be892c4-code", "fx-8be892c4-cause", "promo-38842603017-0"])
def test_run_accepts_registered_doctor_task_and_files_cut_piece(ask, tmp_path, task_id):
    folder = tmp_path / "task"
    write_plan(folder)
    ask(0.9, 0.8, 0.1)
    doc = {
        "overview": "Keep the dog warm.",
        "tasks": [{"id": task_id, "title": "Doghouse", "description": "Build the doghouse."}],
    }
    state = trace_plan.intent(doc, task_id)
    who = Who(name="engineer@1-1", swarm="sw", task=task_id)

    class CheckedLedger(Ledger):
        def followup_once(self, slug, text, by, op_id):
            trace_plan.ledger_comments.check(text, "item")
            super().followup_once(slug, text, by, op_id)

    ledger = CheckedLedger()
    record, block = trace_plan.run(folder, state, ledger, who, "observe", home=tmp_path / "home")
    assert record["verdict"] == "pass" and not block
    assert ledger.followups == ["Cut from the plan: a diesel generator"]


@pytest.mark.parametrize("task_id", ["fx-8be892c4-code", "promo-38842603017-0"])
def test_run_accepts_registered_task_identifiers_in_piece_text(ask, tmp_path, task_id):
    folder = tmp_path / "task"
    write_plan(folder, f"- fix {task_id} | a | keep the task working\n")
    ask(0.9)
    state = {**INTENT, "task ids": [task_id]}
    record, block = trace_plan.run(folder, state, Ledger(), WHO, "enforce", home=tmp_path / "home")
    assert record["verdict"] == "pass" and not block
    assert record["pieces"][0]["what"] == f"fix {task_id}"


@pytest.mark.parametrize(
    "text", ["Run 38842603017 failed", "promo-38842603017-1", "promo-38842603017-0 Run 38842603017 failed"]
)
def test_promotion_task_context_still_refuses_free_run_numbers(text):
    found = trace_plan.ledger_comments.problems(text, "item", task_ids=["promo-38842603017-0"])
    assert any("run or job id" in problem for problem in found)


def test_run_reads_a_broken_verdict_file_as_no_verdict(ask, tmp_path):
    folder = tmp_path / "t1"
    write_plan(folder)
    (folder / "plan-verdict.json").write_text("[1")
    fake = ask(0.9, 0.9, 0.9)
    record, _ = run(folder, Ledger(), tmp_path / "home")
    assert record["verdict"] == "pass" and len(fake.calls) == 1
    (folder / "plan-verdict.json").write_text("[1]")
    assert trace_plan.load(folder) == {}


# report and block note


def test_report_tells_the_agent_what_comes_next() -> None:
    passed = {"verdict": "pass", "pieces": [{"what": "a", "kept": True}, {"what": "b", "kept": False}], "reasons": []}
    assert trace_plan.report("t1", passed, False) == {
        "task": "t1",
        "verdict": "pass",
        "kept": ["a"],
        "cut": ["b"],
        "authorized": [],
        "reasons": [],
        "next": "edit only inside the kept pieces' areas; each cut piece is a ledger follow up",
    }
    failed = {**passed, "verdict": "fail", "reasons": ["r1", "r2"]}
    assert trace_plan.report("t1", failed, False)["next"] == "revise plan.md and run trace-plan again: r1 and r2"
    assert trace_plan.report("t1", failed, True)["next"] == "stop now; the plan failed twice and the task is blocked"
    unchecked = {**passed, "verdict": "unchecked"}
    assert trace_plan.report("t1", unchecked, False)["next"] == (
        "the classifier did not answer; unchecked is no verdict; edits are allowed and counted, "
        "run trace-plan again before landing"
    )


def test_the_block_note_passes_the_ledger_comment_filter():
    from scripts.swarm_ledger import ledger_comments

    record = {
        "failures": 2,
        "reasons": [
            "3 of 4 pieces are off the task intent, more than half",
            "the plan is sized several pull requests at confidence 0.82, above one pull request",
        ],
    }
    note = trace_plan.block_note(record)
    assert note == (
        "Blocked by the plan trace after 2 failed plans: 3 of 4 pieces are off the task intent, more than half "
        "and the plan is sized several pull requests at confidence 0.82, above one pull request"
    )
    assert ledger_comments.problems(note, "comment") == []
