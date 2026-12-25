import json
from copy import deepcopy
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import lane_refusal_words
from scripts.hive import account_slots, registry
from scripts.hub import admission_seats
from scripts.swarm import capacity, fresh_proof, offer_quota, runtime
from scripts.swarm.offer_quota import accounts as real_accounts
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig
from tests.hub.test_admission import seat_bus as seat_bus

FULL = "no free account seat on the asking hive"
UNFIT = "no harness fits the task and its profile"


@pytest.fixture(autouse=True)
def _seats_read_through_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(offer_quota, "accounts", real_accounts)


def _accounts(monkeypatch: pytest.MonkeyPatch, rows: list[capacity.Account]) -> Mock:
    reader = Mock(side_effect=lambda *_args, **_kwargs: list(rows))
    monkeypatch.setattr(capacity, "accounts", reader)
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda profile: profile == "claude-only")
    return reader


@pytest.mark.feature("event-offer-account-seats")
@pytest.mark.parametrize("codex_sessions", [0, 6])
@pytest.mark.parametrize("requirement", ["harness", "profile", "lane"])
def test_a_claude_offer_is_held_before_claim_until_its_account_has_a_seat(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, codex_sessions: int, requirement: str
) -> None:
    rows = [
        capacity.Account("claude", "claude-a", "OPEN", 3, None, 90, 3),
        capacity.Account("codex", "codex-a", "OPEN", codex_sessions, None, 90, 6),
    ]
    reader = _accounts(monkeypatch, rows)
    monkeypatch.setenv("HUB_ACCOUNT_READING", "present")
    rig.rows["t1"].update(profile="planner", requires_harness="claude")
    if requirement == "profile":
        rig.rows["t1"].update(profile="claude-only", requires_harness="")
    if requirement == "lane":
        rig.rows["t1"]["requires_harness"] = ""
        rig.store.update(SLUG, lanes={"eng": {"agent": "claude"}})
    task = deepcopy(rig.rows["t1"])
    generation = rig.store.claim_generation(SLUG, "t1")
    lives = rig.store.claims(SLUG, "t1")

    for _ in range(4):
        held = rig.admitter.admit(SLUG, ask())
        assert held is not None and "held" in held
        assert rig.rows["t1"] == task
        assert rig.store.claimant(SLUG, "t1") is None
        assert rig.store.claim_generation(SLUG, "t1") == generation
        assert rig.store.claims(SLUG, "t1") == lives
        assert rig.store.agents(SLUG) == []
        assert rig.store.execution_occupants(SLUG) == {}
        assert rig.ledger.writes == []

    rows[0] = capacity.Account("claude", "claude-a", "OPEN", 2, None, 90, 3)
    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None and "held" not in admitted
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
    assert admitted["task"]["profile"] == task["profile"]
    assert admitted["task"]["requires_harness"] == task["requires_harness"]
    assert rig.store.claim_generation(SLUG, "t1") == generation + 1
    assert rig.store.claims(SLUG, "t1") == lives
    assert reader.call_args.kwargs["redis"] is rig.store.redis
    assert reader.call_args.args[0]["HUB_ACCOUNT_READING"] == "present"
    assert isinstance(reader.call_args.args[1], float)
    assert reader.call_args.kwargs["refresh"] is False


@pytest.mark.feature("event-offer-account-seats")
def test_a_mixed_offer_waits_for_either_harness_without_spending_a_claim_life(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        capacity.Account("claude", "claude-a", "OPEN", 3, None, 90, 3),
        capacity.Account("codex", "codex-a", "OPEN", 6, None, 90, 6),
    ]
    _accounts(monkeypatch, rows)
    rig.rows["t1"].update(profile="engineer", requires_harness="")
    before = deepcopy(rig.rows["t1"])

    assert "held" in rig.admitter.admit(SLUG, ask())
    assert rig.rows["t1"] == before
    assert rig.store.claim_generation(SLUG, "t1") == 0
    assert rig.store.claims(SLUG, "t1") == 0
    assert rig.store.agents(SLUG) == []
    assert rig.ledger.writes == []

    rows[1] = capacity.Account("codex", "codex-a", "OPEN", 5, None, 90, 6)
    admitted = rig.admitter.admit(SLUG, ask())

    assert admitted is not None and "held" not in admitted
    assert admitted["task"]["profile"] == "engineer"
    assert admitted["task"]["requires_harness"] == ""
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
    assert rig.store.claims(SLUG, "t1") == 0


@pytest.mark.feature("event-offer-account-seats")
@pytest.mark.parametrize("requirement", ["harness", "profile"])
def test_an_offer_no_harness_may_take_is_refused_before_any_account_read_or_claim(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], requirement: str
) -> None:
    reader = _accounts(
        monkeypatch,
        [
            capacity.Account("claude", "claude-a", "OPEN", 0, None, 90, 3),
            capacity.Account("codex", "codex-a", "OPEN", 0, None, 90, 6),
        ],
    )
    rig.store.update(SLUG, lanes={"eng": {"agent": "codex"}})
    rig.rows["t1"].update(profile="planner", requires_harness="claude")
    if requirement == "profile":
        rig.rows["t1"].update(profile="claude-only", requires_harness="")
    before = deepcopy(rig.rows["t1"])
    generation = rig.store.claim_generation(SLUG, "t1")
    lives = rig.store.claims(SLUG, "t1")

    answer = rig.admitter.admit(SLUG, ask())

    assert answer is None
    refusal = capsys.readouterr().err
    assert f"events admission swarm={SLUG} task=t1 " in refusal
    assert "refused: the lane agent, required harness and profile permit no harness" in refusal
    reader.assert_not_called()
    assert rig.rows["t1"] == before
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.store.claim_generation(SLUG, "t1") == generation
    assert rig.store.claims(SLUG, "t1") == lives
    assert rig.store.agents(SLUG) == []
    assert rig.ledger.writes == []


@pytest.mark.feature("hub-admission-hive-account-seat")
@pytest.mark.parametrize(
    ("agent", "task", "words"),
    [
        ("claude", {"requires_harness": "codex"}, f"{UNFIT}: lane eng is set to claude, the task requires codex"),
        ("codex", {"profile": "claude-only"}, f"{UNFIT}: lane eng is set to codex, the task requires any harness"),
        ("auto", {"requires_harness": "other"}, f"{UNFIT}: lane eng is set to any harness, the task requires other"),
        ("auto", {"requires_harness": "codex"}, FULL),
        ("codex", {"requires_harness": "codex"}, FULL),
    ],
    ids=["lane-set-to-another", "claude-only-profile", "unknown-harness", "full-account", "full-account-of-the-lane"],
)
def test_a_held_offer_says_whether_its_lane_or_a_full_account_holds_it(
    rig: SimpleNamespace,
    seat_bus: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    agent: str,
    task: dict[str, str],
    words: str,
) -> None:
    _accounts(monkeypatch, [])
    slots = [{"harness": "claude", "account": "a", "cap": 1}, {"harness": "codex", "account": "b", "cap": 1}]
    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": 6_000, "slots": slots})
    if words == FULL:
        value = {"holders": {"busy": {"hive": "hive-a", "expires_ms": 7_001}}, "hives": {}}
        seat_bus.bucket.create(account_slots.key("codex", "b"), json.dumps(value).encode())
    rig.store.update(SLUG, lanes={"eng": {"agent": agent}})
    rig.rows["t1"].update({"profile": "planner", "requires_harness": "", **task})

    answer = rig.admitter.admit(SLUG, ask())

    assert answer == {"held": words}
    assert f"task=t1 hive=hive-a: refused, {words}\n" in capsys.readouterr().err
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.store.claim_generation(SLUG, "t1") == 0
    assert rig.ledger.writes == []


@pytest.mark.feature("hub-admission-hive-account-seat")
def test_the_registered_refusal_check_passes_on_the_installed_hub() -> None:
    assert fresh_proof.CHECKS["lane-refusal-words"] is lane_refusal_words.holds
    assert lane_refusal_words.holds() is True
    assert lane_refusal_words.probe() is True


@pytest.mark.feature("hub-admission-hive-account-seat")
@pytest.mark.parametrize(
    ("owner", "name", "broken"),
    [
        (offer_quota, "refusal", FULL),
        (offer_quota, "permitted", ()),
        (admission_seats, "available", True),
        (admission_seats, "available", False),
    ],
    ids=["seat-words-for-a-lane", "lane-words-for-a-full-account", "nothing-refused", "everything-refused"],
)
def test_the_refusal_check_fails_once_the_words_or_the_seats_are_wrong(
    monkeypatch: pytest.MonkeyPatch, owner: ModuleType, name: str, broken: object
) -> None:
    monkeypatch.setattr(owner, name, Mock(return_value=broken))
    assert lane_refusal_words.probe() is False
