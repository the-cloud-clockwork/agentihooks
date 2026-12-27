import json
from collections.abc import Collection
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

import scripts.swarm_ledger.repository  # noqa: F401  puts the ledger folder on sys.path before ledger_core loads
from scripts.gates import log
from scripts.hive import scope
from scripts.inbox import seen
from scripts.inbox.outbox import stable_id
from scripts.inbox.store import Gone, InboxError, InboxStore, Item, replied
from scripts.swarm import delivery, ledger_client
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger import api_service
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_v2 import front_door, stand_in
from tests import sv2_mst04_cases as cases
from tests.sv2_mst04_cases import ENGINEER, LEAD, LEAD_NAME, SECOND, SECOND_NAME, SLUG

pytestmark = pytest.mark.unit

SEATLESS = "master@abcdef-0009"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path / "ledgers")
    core.LEDGER_DIR.mkdir()
    return cases.World()


OPERATOR_LINE = "o-1"


def operator_says(world, text="how is the deploy going"):
    core.sync(SLUG, ops=[{"op": "add", "thread": "chat", "id": OPERATOR_LINE, "text": text}])


def write(world, op, connect=None, home=None):
    door = front_door.Door(SLUG, connect=connect or (lambda: world.redis), home=home)
    state, rejected = core.sync(SLUG, ops=[op], gate=door)
    return op["id"] not in rejected, state["_meta"]["warnings"]


def chat(by, kind="add", n=0, text="hello from the masters", reply_to=OPERATOR_LINE):
    op = {"op": kind, "thread": "chat", "id": f"m-{n}", "by": by, "text": text, "to": "operator"}
    return {**op, "reply_to": reply_to} if kind == "add" and reply_to else op


def chat_texts(world):
    return [(entry["by"], entry["text"]) for entry in world.doc()["chat"] if entry["by"] != "operator"]


def test_the_front_door_is_the_bare_master_seat():
    assert front_door.seat("sw") == "master@sw"
    assert [front_door.holds("sw", held) for held in ("master@sw", "", "master-2@sw", "master@other")] == [
        True,
        True,
        False,
        False,
    ]


DOOR = AgentRecord(
    "master@a1b2c3-0001",
    "master",
    "master",
    harness="claude",
    account="home",
    seat="master@sw",
    route_kind="master-login",
)


@pytest.mark.feature("balance-master-route")
@pytest.mark.parametrize(
    ("change", "route"),
    [
        ({}, "claude ai login"),
        ({"route_kind": "interactive"}, "claude ai login"),
        ({"route_kind": "api"}, ""),
        ({"seat": ""}, "claude ai login"),
        ({"seat": "master-2@sw"}, ""),
        ({"lane": "eng"}, ""),
        ({"state": "finished"}, ""),
        ({"harness": "codex"}, ""),
    ],
)
def test_the_master_route_names_only_a_working_claude_front_door_masters_route(
    change: dict[str, str], route: str
) -> None:
    assert front_door.master_route("sw", replace(DOOR, **change), []) == route


@pytest.mark.feature("master-route-placement-fallback")
@pytest.mark.parametrize("route_kind", ["master-login", "interactive"])
@pytest.mark.parametrize("placement", ["fallback", "forced", ""])
def test_a_login_route_reads_the_login_whatever_placement_it_recorded(route_kind: str, placement: str) -> None:
    assert (
        front_door.master_route("sw", replace(DOOR, route_kind=route_kind, placement=placement), [])
        == "claude ai login"
    )


@pytest.mark.feature("master-route-fallback-only-from-login")
@pytest.mark.parametrize(
    ("change", "route"),
    [
        ({"route_kind": "subscription", "desired_route_kind": "interactive"}, ""),
        ({"route_kind": "subscription"}, ""),
        ({"route_kind": "subscription", "placement": "fallback"}, ""),
        ({"route_kind": "api", "desired_route_kind": "interactive"}, ""),
    ],
)
def test_the_master_route_says_nothing_for_any_route_but_the_login(change: dict[str, str], route: str) -> None:
    assert front_door.master_route("sw", replace(DOOR, **change), []) == route


@pytest.mark.feature("master-route-acting-front-door")
@pytest.mark.parametrize(
    ("seat", "held", "route"),
    [
        ("master-2@sw", ["master-2@sw"], "claude ai login"),
        ("master-2@sw", ["master@sw", "master-2@sw"], ""),
        ("master@sw", ["master-2@sw"], ""),
        ("master-3@sw", ["master-3@sw", "master-2@sw"], ""),
        ("", ["master@a1b2c3-0001"], "claude ai login"),
    ],
)
def test_the_master_route_follows_the_seat_the_tick_lead_rule_names(seat: str, held: list[str], route: str) -> None:
    assert front_door.master_route("sw", replace(DOOR, seat=seat), held) == route


@pytest.mark.feature("balance-master-route")
def test_the_master_routes_name_every_swarms_front_door_route_by_its_account() -> None:
    from tests.store_double import StoreDouble

    agents = {
        "sw": [
            DOOR,
            replace(DOOR, name="engineer@a1b2c3-0002", lane="eng", task="t1", seat="eng-1@sw", account="alpha"),
        ],
        "other": [
            replace(
                DOOR,
                name="master@d4e5f6-0001",
                seat="master@other",
                account="beta",
                route_kind="interactive",
            )
        ],
    }
    store = SimpleNamespace(redis=StoreDouble(), slugs=lambda: list(agents), agents=lambda slug: agents[slug])

    assert front_door.master_routes(cast(front_door.Swarms, store), lambda found: found) == {
        "home": "claude ai login",
        "beta": "claude ai login",
    }


@pytest.mark.feature("master-route-live-masters-only")
def test_the_master_routes_skip_a_front_door_master_the_live_rule_drops() -> None:
    from tests.store_double import StoreDouble

    agents = [DOOR, replace(DOOR, name="master@a1b2c3-0002", seat="master-2@sw", account="beta")]
    store = SimpleNamespace(redis=StoreDouble(), slugs=lambda: ["sw"], agents=lambda slug: agents)

    routes = front_door.master_routes(cast(front_door.Swarms, store), lambda found: found[1:])

    assert routes == {}


@pytest.mark.feature("master-route-acting-front-door")
def test_the_master_routes_name_the_lead_seat_when_no_master_seat_is_held() -> None:
    from scripts.inbox.seats import SeatRegistry
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    gone = replace(DOOR, name="master@a1b2c3-0009", state="finished")
    SeatRegistry(redis).occupy("master@sw", gone.name, 1)
    agents = [gone, DOOR]
    store = cast(front_door.Swarms, SimpleNamespace(redis=redis, slugs=lambda: ["sw"], agents=lambda slug: agents))

    assert (front_door.held_seats(store, "sw"), front_door.master_routes(store, lambda found: found)) == (
        [],
        {"home": "claude ai login"},
    )


@pytest.mark.feature("home-master-quota")
@pytest.mark.parametrize(
    ("change", "quota"),
    [
        ({}, "home"),
        ({"route_kind": "interactive", "placement": "forced"}, "home"),
        ({"placement": "fallback"}, "home"),
        ({"route_kind": "subscription"}, "API"),
        ({"route_kind": "api"}, "API"),
        ({"route_kind": "subscription", "desired_route_kind": "interactive"}, "API"),
        ({"account": ""}, "claude ai login"),
        ({"account": "", "route_kind": "api"}, "API"),
        ({"lane": "eng"}, ""),
        ({"state": "finished"}, ""),
        ({"harness": "codex"}, ""),
        ({"seat": "master-2@sw"}, ""),
    ],
)
def test_the_master_quota_names_the_login_account_or_api_for_the_front_door_only(
    change: dict[str, str], quota: str
) -> None:
    assert front_door.quota("sw", replace(DOOR, **change), []) == quota


@pytest.mark.feature("home-master-quota")
def test_the_master_quotas_list_every_swarms_front_door_by_swarm_name() -> None:
    from tests.store_double import StoreDouble

    agents = {
        "sw": [DOOR, replace(DOOR, name="engineer@a1b2c3-0002", lane="eng", task="t1", seat="eng-1@sw", account="x")],
        "other": [replace(DOOR, name="master@d4e5f6-0001", seat="master@other", account="beta", route_kind="api")],
        "idle": [],
    }
    store = SimpleNamespace(redis=StoreDouble(), slugs=lambda: list(agents), agents=lambda slug: agents[slug])

    assert front_door.quotas(cast(front_door.Swarms, store)) == [
        {"swarm": "other", "quota": "API"},
        {"swarm": "sw", "quota": "home"},
    ]


@pytest.mark.feature("home-master-quota")
def test_the_master_quotas_name_each_swarms_own_lead_seat_when_it_holds_no_master_seat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agents = {"sw": [DOOR], "other": [replace(DOOR, name="master@d4e5f6-0001", seat="master@other", account="beta")]}
    store = SimpleNamespace(redis=None, slugs=lambda: list(agents), agents=lambda slug: agents[slug])
    monkeypatch.setattr(front_door, "held_seats", lambda found, slug: [])

    assert front_door.quotas(cast(front_door.Swarms, store)) == [
        {"swarm": "other", "quota": "beta"},
        {"swarm": "sw", "quota": "home"},
    ]


def test_the_refusal_names_the_inbox_route_to_the_front_door():
    assert front_door.refusal("sw", "master-2@sw") == (
        "page chat belongs to the front door master master@sw, so master-2@sw cannot write it; send it to the front "
        'door master by inbox with agentihooks msg send master@sw "<text>"'
    )


def test_the_say_refusal_names_the_inbox_route_to_the_front_door():
    assert front_door.say_refusal("sw", "engineer@abc-1") == (
        "no agent writes to the operator first, so engineer@abc-1 cannot say to him; the front door answers him only "
        'when he writes; send it to the front door master by inbox with agentihooks msg send master@sw "<text>"'
    )


def test_the_ask_refusal_names_the_inbox_route_to_the_front_door():
    assert front_door.ask_refusal("sw", "engineer@abc-1") == (
        "no agent asks the operator first, so engineer@abc-1 cannot add a question, priority or needs operator "
        "follow up; the front door answers him only when he writes; send it to the front door master by inbox with "
        'agentihooks msg send master@sw "<text>"'
    )


@pytest.mark.parametrize(
    ("op", "covered"),
    [
        ({"op": "add", "thread": "chat", "by": "m"}, True),
        ({"op": "edit", "thread": "chat", "by": "m"}, True),
        ({"op": "add", "thread": "chat"}, False),
        ({"op": "delete", "thread": "chat", "by": "m"}, True),
        ({"op": "clear", "thread": "chat", "by": "m"}, False),
        ({"op": "add", "thread": "followups/f1/comments", "by": "m"}, False),
        ({"op": "answer", "item": "questions/q1", "by": "m"}, False),
    ],
)
def test_only_agent_chat_adds_and_edits_are_covered(op, covered):
    assert front_door.chat_write(op) is covered


def gate_rows(home):
    return [json.loads(line) for line in log.gate_log_path(SLUG, home).read_text().splitlines()]


def test_a_backend_master_chat_write_is_refused_naming_the_front_door(world, tmp_path):
    accepted, warnings = write(world, chat(SECOND_NAME), home=tmp_path)

    assert accepted is False
    assert warnings == [front_door.refusal(SLUG, SECOND)]
    assert LEAD in warnings[0]
    assert chat_texts(world) == []
    assert [(r["gate"], r["kind"], r["agent"], r["tool"], r["reason"]) for r in gate_rows(tmp_path)] == [
        (front_door.NAME, "deny", SECOND_NAME, "ledger", warnings[0])
    ]


def test_a_former_backend_occupant_stays_refused(world):
    world.store.seats.occupy(SECOND, cases.SUCCESSOR, 2)

    assert write(world, chat(SECOND_NAME)) == (False, [front_door.refusal(SLUG, SECOND)])
    assert write(world, chat(cases.SUCCESSOR, n=1)) == (False, [front_door.refusal(SLUG, SECOND)])


def test_a_backend_master_chat_delete_is_refused(world):
    operator_says(world)
    assert write(world, chat(LEAD_NAME))[0] is True

    accepted, _ = write(world, {"op": "delete", "thread": "chat", "id": "m-0", "by": SECOND_NAME})

    assert accepted is False
    assert chat_texts(world) == [(LEAD_NAME, "hello from the masters")]


def test_a_backend_master_chat_edit_is_refused(world):
    operator_says(world)
    assert write(world, chat(LEAD_NAME))[0] is True

    accepted, warnings = write(world, chat(SECOND_NAME, kind="edit", text="changed by master two"))

    assert (accepted, warnings) == (False, [front_door.refusal(SLUG, SECOND)])
    assert chat_texts(world) == [(LEAD_NAME, "hello from the masters")]


@pytest.mark.parametrize("by", [LEAD_NAME, SEATLESS])
def test_a_front_door_reply_to_an_operator_line_is_accepted(world, by):
    operator_says(world)

    assert write(world, chat(by)) == (True, [])
    assert [(e["by"], e.get("reply_to")) for e in world.doc()["chat"]] == [("operator", None), (by, OPERATOR_LINE)]


@pytest.mark.parametrize("by", [LEAD_NAME, SEATLESS, SECOND_NAME, ENGINEER])
def test_an_unprompted_chat_write_is_refused_for_every_agent(world, by):
    accepted, warnings = write(world, chat(by, reply_to=""))

    assert (accepted, len(warnings)) == (False, 1)
    assert "agentihooks msg send master@" in warnings[0]
    assert chat_texts(world) == []


def test_the_front_door_cannot_reply_to_its_own_or_a_missing_line(world):
    operator_says(world)
    assert write(world, chat(LEAD_NAME))[0] is True

    assert write(world, chat(LEAD_NAME, n=1, reply_to="m-0"))[0] is False
    assert write(world, chat(LEAD_NAME, n=2, reply_to="o-9"))[0] is False
    assert chat_texts(world) == [(LEAD_NAME, "hello from the masters")]


@pytest.mark.parametrize("by", [SECOND_NAME, ENGINEER])
def test_a_non_front_door_reply_to_an_operator_line_is_refused(world, by, tmp_path):
    operator_says(world)
    held = SECOND if by == SECOND_NAME else by

    assert write(world, chat(by), home=tmp_path) == (False, [front_door.refusal(SLUG, held)])
    assert chat_texts(world) == []
    assert [(r["kind"], r["agent"]) for r in gate_rows(tmp_path)] == [("deny", by)]


def test_the_swarm_receipt_still_replies_to_an_operator_line(world):
    operator_says(world)
    receipt = {"op": "add", "thread": "chat", "id": "received-1", "by": "swarm", "to": "operator"}

    assert write(world, {**receipt, "text": "Received by the master inbox.", "reply_to": OPERATOR_LINE}) == (True, [])


ASKS = [
    {"op": "add_item", "id": "a-1", "list": "questions", "text": "Which port should the probe use"},
    {"op": "add_item", "id": "a-2", "list": "followups", "text": "Decide the port", "needs_operator": True},
    {"op": "set", "id": "a-3", "path": "followups/f1/needs_operator", "value": True},
    {"op": "priority", "id": "a-4", "item": "followups/f1", "text": "Decide the port"},
]


@pytest.mark.parametrize("ask", ASKS, ids=lambda ask: ask["id"])
@pytest.mark.parametrize("by", [LEAD_NAME, SECOND_NAME, ENGINEER])
def test_every_agent_ask_to_the_operator_is_refused(world, ask, by, tmp_path):
    accepted, warnings = write(world, {**ask, "by": by}, home=tmp_path)

    assert (accepted, warnings) == (False, [front_door.ask_refusal(SLUG, by)])
    assert [(r["kind"], r["agent"]) for r in gate_rows(tmp_path)] == [("deny", by)]


@pytest.mark.parametrize(
    "op",
    [
        {"op": "add_item", "list": "followups", "text": "x"},
        {"op": "add_item", "list": "followups", "text": "x", "needs_operator": False},
        {"op": "set", "path": "followups/f1/needs_operator", "value": False},
        {"op": "set", "path": "followups/f1/done", "value": True},
        {"op": "set", "value": True},
        {"op": "priority_clear", "target": "all"},
    ],
)
def test_other_item_writes_are_no_ask(op):
    assert front_door.asks_operator(op) is False


def test_the_swarm_still_raises_a_needs_operator_follow_up(world):
    op = {
        "op": "add_item",
        "id": "s-1",
        "by": "swarm",
        "list": "followups",
        "text": "Unread item",
        "needs_operator": True,
    }

    assert write(world, op) == (True, [])


def test_a_backend_master_still_comments_on_items(world):
    op = {"op": "add", "thread": f"{cases.FOLLOWUP}/comments", "id": "c-1", "by": SECOND_NAME, "text": "on it now"}

    assert write(world, op) == (True, [])


def test_other_writes_never_reach_redis(world):
    def unreachable():
        raise AssertionError("the front door connected to Redis for a write it does not cover")

    assert write(world, chat(ENGINEER), connect=unreachable) == (False, [front_door.refusal(SLUG, ENGINEER)])


def test_a_crashed_seat_lookup_lets_the_write_through_and_logs_it(world, tmp_path):
    operator_says(world)

    def broken():
        raise ConnectionError("redis down")

    assert write(world, chat(SECOND_NAME), connect=broken, home=tmp_path) == (True, [])
    assert [(r["gate"], r["kind"], r["agent"], r["tool"], r["reason"]) for r in gate_rows(tmp_path)] == [
        (front_door.NAME, "fail-open", SECOND_NAME, "ledger", "ConnectionError: redis down")
    ]


def test_the_door_passes_admitted_writes_to_its_inner_gate(world):
    seen = []

    class Inner:
        def apply(self, doc, op, ctx, apply):
            seen.append(op["id"])
            return apply(doc, op, ctx)

        def publish(self, rejected: Collection[str]) -> None: ...

    operator_says(world)
    door = front_door.Door(SLUG, Inner(), connect=lambda: world.redis)
    _, rejected = core.sync(SLUG, ops=[chat(LEAD_NAME, n=1), chat(SECOND_NAME, n=2)], gate=door)

    assert (seen, set(rejected)) == (["m-1"], {"m-2"})


def test_an_authorless_write_passes_without_an_author_lookup():
    class Ctx:
        refused = []

        def author(self, name):
            raise AssertionError("the front door looked up an author for a write without one")

    door = front_door.Door(SLUG, connect=lambda: None)
    op = {"op": "add", "thread": "chat", "id": "m-1", "text": "hello"}

    assert door.apply({}, op, Ctx(), lambda doc, op, ctx: "applied") == "applied"


def test_the_server_write_gate_refuses_a_backend_master_chat_write_naming_the_front_door(world, monkeypatch):
    monkeypatch.setattr(front_door, "_connect", lambda: world.redis)
    operator_says(world)
    ops = [chat(SECOND_NAME, n=1), chat(LEAD_NAME, n=2)]

    state, rejected = core.sync(SLUG, ops=ops, gate=api_service.write_gate(SLUG))

    assert set(rejected) == {"m-1"}
    assert state["_meta"]["warnings"] == [front_door.refusal(SLUG, SECOND)]
    assert chat_texts(world) == [(LEAD_NAME, "hello from the masters")]


THIRD, THIRD_NAME = f"master-3@{SLUG}", "master@abcdef-0008"


@pytest.fixture
def stood_in(world: cases.World) -> cases.World:
    """The world whose second master stands in for the front door, with a third master and a line of the operator."""
    world.seat(THIRD_NAME, THIRD)
    to_second = stand_in.Candidate(SECOND, "spare")
    assert stand_in.open_record(world.redis, SLUG, 0, to_second, "root", "root is silent", 1)
    operator_says(world)
    return world


@pytest.mark.feature("stand-in-operator-answers")
def test_the_acting_master_answers_an_operator_line(stood_in: cases.World) -> None:
    assert write(stood_in, chat(SECOND_NAME)) == (True, [])
    assert chat_texts(stood_in) == [(SECOND_NAME, "hello from the masters")]


@pytest.mark.feature("stand-in-operator-answers")
@pytest.mark.parametrize(
    ("by", "held"), [(LEAD_NAME, LEAD), (SEATLESS, SEATLESS), (THIRD_NAME, THIRD)], ids=["front", "seatless", "third"]
)
def test_every_other_master_is_refused_naming_the_acting_seat(stood_in: cases.World, by: str, held: str) -> None:
    assert write(stood_in, chat(by)) == (
        False,
        [
            f"page chat belongs to the front door master {SECOND}, so {held} cannot write it; send it to the front "
            f'door master by inbox with agentihooks msg send {SECOND} "<text>"'
        ],
    )
    assert chat_texts(stood_in) == []


@pytest.mark.feature("stand-in-operator-answers")
def test_the_acting_master_never_starts_a_chat_line_or_asks(stood_in: cases.World) -> None:
    assert write(stood_in, chat(SECOND_NAME, reply_to=""))[0] is False
    asked = [write(stood_in, {**ask, "by": SECOND_NAME}) for ask in ASKS]
    assert asked == [(False, [front_door.ask_refusal(SLUG, SECOND_NAME)])] * len(ASKS)
    assert chat_texts(stood_in) == []


@pytest.mark.feature("stand-in-operator-answers")
def test_the_front_door_answers_the_chat_again_after_the_close(stood_in: cases.World) -> None:
    assert stand_in.close_record(stood_in.redis, SLUG, 1, 2)
    assert write(stood_in, chat(SECOND_NAME, n=1)) == (False, [front_door.refusal(SLUG, SECOND)])
    assert write(stood_in, chat(LEAD_NAME, n=2)) == (True, [])


@pytest.mark.feature("stand-in-operator-answers")
@pytest.mark.parametrize("gate", ["chat", "replies"])
def test_the_live_check_plays_a_stand_in_and_fails_once_the_old_front_door_still_answers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], gate: str
) -> None:
    from scripts.feature_checks import stand_in_operator_answers as check
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof

    def always_front(redis: object, slug: str) -> str:
        return front_door.seat(slug)

    def front(inbox: InboxStore, sender: str) -> tuple[str, bool]:
        return check.FRONT, inbox.seats.seat_of(sender) == check.FRONT

    assert fresh_proof.CHECKS["stand-in-operator-answers"] is check.only_the_acting_seat
    assert check.main() == 0
    if gate == "chat":
        monkeypatch.setattr(front_door, "stand_in", SimpleNamespace(acting_seat=always_front))
    else:
        monkeypatch.setattr(InboxStore, "front_door_of", front)
    assert check.main() == 1
    assert "FAIL" in capsys.readouterr().out


class Late:
    """The front door answered the operator's page chat line and the page has not shown that answer yet."""

    def __init__(self, world: cases.World) -> None:
        self.world, self.box = world, InboxStore(world.redis)
        self.front, self.second = (world.store.names.next(SLUG, "master") for _ in range(2))
        world.seat(self.front, LEAD)
        world.seat(self.second, SECOND)
        operator_says(world)
        self.line = self.box.send("operator", LEAD, "how is the deploy going", ref=f"{SLUG}:1:{OPERATOR_LINE}")
        self.answer = self.box.reply(self.line.id, self.front, "the deploy is on its way")

    def stand_in_starts(self) -> None:
        to_second = stand_in.Candidate(SECOND, "spare")
        assert stand_in.open_record(self.world.redis, SLUG, 0, to_second, "root", "root is silent", 1)

    def stand_in_answers(self) -> Item:
        self.stand_in_starts()
        assert self.relay() == 0
        return self.box.reply(self.line.id, self.second, "the deploy is done")

    def duties_return(self) -> None:
        assert stand_in.close_record(self.world.redis, SLUG, 1, 2)

    def relay(self) -> int:
        return delivery.relay_to_page(self.box, SLUG, self.world.store.agents(SLUG), LedgerClient())

    def held(self) -> tuple[str, str, str, str]:
        line = self.box.get(self.line.id)
        return line.address, line.state, line.text, line.ref

    def answers(self) -> list[tuple[str, str, str]]:
        chat = self.world.doc()["chat"]
        return [(entry["by"], entry["text"], entry["reply_to"]) for entry in chat if entry["by"] != "operator"]


@pytest.fixture
def late(world: cases.World, monkeypatch: pytest.MonkeyPatch) -> Late:
    def call(slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        state, rejected = core.sync(slug, ops=ops, gate=front_door.Door(slug, connect=lambda: world.redis))
        return {**state, "rejected": rejected}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    return Late(world)


@pytest.mark.feature("stand-in-refused-line")
def test_a_line_whose_answer_was_refused_goes_to_the_acting_master_once(late: Late) -> None:
    late.stand_in_starts()
    assert late.relay() == 0
    assert late.held() == (SECOND, "pending", late.line.text, late.line.ref)
    assert late.box.get(late.answer.id).state == "cancelled"
    assert [item.id for item in late.box.open_mail(late.second)] == [late.line.id]
    [notice] = late.box.pending_mail(late.front)
    assert (notice.text, notice.fyi) == (delivery.HANDED.format(id=late.answer.id, door=SECOND), True)
    assert stand_in.take_mail(late.world.store, SLUG) == []
    history = late.box.history(late.line.id)
    assert late.relay() == 0 and late.box.history(late.line.id) == history
    late.box.reply(late.line.id, late.second, "the deploy is done")
    assert late.relay() == 1
    assert late.answers() == [(late.second, "the deploy is done", OPERATOR_LINE)]
    assert late.held()[:2] == (SECOND, "done")


@pytest.mark.feature("stand-in-refused-line")
def test_a_line_whose_answer_the_page_already_shows_stays_answered(late: Late, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as lost:
        lost.setattr(late.box, "close", Mock(side_effect=ConnectionError("lost close acknowledgement")))
        with pytest.raises(ConnectionError, match="lost close acknowledgement"):
            late.relay()
    late.stand_in_starts()
    assert late.relay() == 1
    assert late.answers() == [(late.front, "the deploy is on its way", OPERATOR_LINE)]
    assert late.held()[:2] == (LEAD, "done")
    assert late.box.get(late.answer.id).state == "done"
    assert late.box.open_mail(late.second) == []


@pytest.mark.feature("stand-in-refused-line")
def test_only_the_repeat_of_the_shown_answer_passes_the_acting_seat(late: Late) -> None:
    assert late.relay() == 1
    late.stand_in_starts()
    shown = {**chat(late.front, text="the deploy is on its way"), "id": late.answer.id}
    refused = [front_door.refusal(SLUG, LEAD, SECOND)]
    assert write(late.world, shown) == (True, [])
    assert write(late.world, {**shown, "id": "m-9"}) == (False, refused)
    assert write(late.world, {**shown, "op": "edit", "text": "the deploy failed"}) == (False, refused)
    assert late.answers() == [(late.front, "the deploy is on its way", OPERATOR_LINE)]


@pytest.mark.feature("stand-in-refused-line")
@pytest.mark.parametrize("opened", [False, True], ids=["never-opened", "closed-again"])
def test_with_no_stand_in_open_the_late_answer_shows(late: Late, opened: bool) -> None:
    if opened:
        late.stand_in_starts()
        assert stand_in.close_record(late.world.redis, SLUG, 1, 2)
    assert late.relay() == 1
    assert late.answers() == [(late.front, "the deploy is on its way", OPERATOR_LINE)]
    assert late.held()[:2] == (LEAD, "done")


@pytest.mark.feature("stand-in-refused-line")
def test_a_handover_that_stopped_halfway_ends_on_the_next_pass(late: Late, monkeypatch: pytest.MonkeyPatch) -> None:
    late.stand_in_starts()
    with monkeypatch.context() as busy:
        busy.setattr(late.box, "redirect", Mock(side_effect=InboxError("the message changed meanwhile")))
        assert late.relay() == 0
    assert (late.held()[:2], late.box.get(late.answer.id).state) == ((LEAD, "read"), "pending")
    assert late.relay() == 0
    assert (late.held()[:2], late.box.get(late.answer.id).state) == ((SECOND, "pending"), "cancelled")


@pytest.mark.feature("stand-in-refused-line")
def test_a_line_left_open_halfway_closes_with_the_answer_the_page_then_shows(
    late: Late, monkeypatch: pytest.MonkeyPatch
) -> None:
    late.stand_in_starts()
    with monkeypatch.context() as busy:
        busy.setattr(late.box, "redirect", Mock(side_effect=InboxError("the message changed meanwhile")))
        assert late.relay() == 0
    assert stand_in.close_record(late.world.redis, SLUG, 1, 2)
    assert late.relay() == 1
    assert late.held()[:2] == (LEAD, "done")
    assert late.answers() == [(late.front, "the deploy is on its way", OPERATOR_LINE)]


@pytest.mark.feature("stand-in-refused-line")
def test_a_refused_alert_about_an_unread_message_leaves_the_operators_line_alone(late: Late) -> None:
    unread = late.box.send(late.front, SECOND, "please look at this", ref=late.line.id)
    late.stand_in_starts()
    assert delivery.post(late.box, unread, lambda: False) is False
    assert late.held()[:2] == (LEAD, "done")
    assert late.line.id not in [item.id for item in late.box.open_mail(late.second)]


@pytest.mark.feature("stand-in-refused-line")
@pytest.mark.parametrize("read", [False, True], ids=["copy-waiting", "copy-read"])
def test_the_acting_master_receives_the_line_it_had_an_information_copy_of(late: Late, read: bool) -> None:
    ref = late.line.ref
    copy = late.box.send("operator", SECOND, "for your awareness", ref, True, item_id=stable_id(ref, SECOND))
    if read:
        assert [item.id for item in seen.claim(late.box, late.second)] == [copy.id]
    late.stand_in_starts()
    assert late.relay() == 0
    assert [item.id for item in seen.claim(late.box, late.second)] == [late.line.id]


@pytest.mark.feature("stand-in-refused-line")
def test_a_line_kept_in_a_hives_own_inbox_reaches_the_acting_master(
    late: Late, monkeypatch: pytest.MonkeyPatch
) -> None:
    hive = InboxStore(late.world.redis, world="hive")
    with monkeypatch.context() as member:
        member.setattr(scope, "member", lambda: "hive")
        line = hive.send("operator", LEAD, "is the backup done", ref=f"{SLUG}:2:{OPERATOR_LINE}")
        hive.close(line.id, late.front, "done", replied("a-2"))
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    late.box.send(late.front, "operator", "the backup is done", ref=line.id, item_id="a-2")
    late.stand_in_starts()
    assert late.relay() == 0
    assert (late.box.get(line.id).address, late.box.get(line.id).state) == (SECOND, "pending")
    with pytest.raises(Gone):
        hive.get(line.id)


@pytest.mark.feature("stand-in-refused-line")
def test_a_line_whose_stand_in_answer_was_refused_goes_back_to_the_front_door_once(late: Late) -> None:
    answer = late.stand_in_answers()
    late.duties_return()
    assert late.relay() == 0
    assert late.held() == (LEAD, "pending", late.line.text, late.line.ref)
    assert late.box.get(answer.id).state == "cancelled"
    [notice] = late.box.pending_mail(late.second)
    assert (notice.text, notice.fyi) == (delivery.HANDED.format(id=answer.id, door=LEAD), True)
    assert "stands in" not in notice.text
    history = late.box.history(late.line.id)
    assert late.relay() == 0 and late.box.history(late.line.id) == history
    late.box.reply(late.line.id, late.front, "the deploy is live")
    assert late.relay() == 1
    assert late.answers() == [(late.front, "the deploy is live", OPERATOR_LINE)]
    assert late.held()[:2] == (LEAD, "done")


@pytest.mark.feature("stand-in-refused-line")
def test_the_line_goes_back_also_when_the_stand_ins_seat_has_a_new_holder(late: Late) -> None:
    late.stand_in_answers()
    late.duties_return()
    late.world.seat(late.world.store.names.next(SLUG, "master"), SECOND)
    assert late.relay() == 0
    assert late.held()[:2] == (LEAD, "pending")


@pytest.mark.feature("stand-in-refused-line")
def test_a_stand_in_answer_the_page_already_shows_stays_after_the_duties_return(
    late: Late, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = late.stand_in_answers()
    with monkeypatch.context() as lost:
        lost.setattr(late.box, "close", Mock(side_effect=ConnectionError("lost close acknowledgement")))
        with pytest.raises(ConnectionError, match="lost close acknowledgement"):
            late.relay()
    late.duties_return()
    assert late.relay() == 1
    assert late.answers() == [(late.second, "the deploy is done", OPERATOR_LINE)]
    assert (late.held()[:2], late.box.get(answer.id).state) == ((SECOND, "done"), "done")


@pytest.mark.feature("stand-in-refused-line")
@pytest.mark.parametrize("replaced", [False, True], ids=["seated", "replaced"])
def test_a_wording_refusal_of_the_front_door_after_the_return_opens_no_line(late: Late, replaced: bool) -> None:
    late.stand_in_starts()
    late.duties_return()
    if replaced:
        late.world.seat(late.world.store.names.next(SLUG, "master"), LEAD)
    assert delivery.post(late.box, late.answer, lambda: False) is False
    assert late.held()[:2] == (LEAD, "done")


@pytest.mark.feature("stand-in-refused-line")
def test_with_no_stand_in_ever_opened_another_masters_refusal_changes_nothing(late: Late) -> None:
    assert delivery.post(late.box, replace(late.answer, sender=late.second), lambda: False) is False
    assert late.held()[:2] == (LEAD, "done")
    repeat = chat(late.second)
    core.sync(SLUG, ops=[repeat])
    assert write(late.world, repeat) == (False, [front_door.refusal(SLUG, SECOND)])
