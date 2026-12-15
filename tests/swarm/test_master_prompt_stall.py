import json

import pytest

from scripts.gates import catalog
from scripts.gates import log as gate_log
from scripts.handoff import transfers
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import master_prompt_stall, master_retire, master_stall
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import MASTER, AgentRecord, RedisStore
from tests.swarm.test_tick import FakeLedger, FakeRuntime
from tests.swarm.test_tick import store as store

pytestmark = pytest.mark.unit
MINUTE = 60_000
START = 1_800_000_000_000


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path / "swarm")
    monkeypatch.setenv(master_retire.MINUTES, "5")


class PromptRuntime(FakeRuntime):
    def __init__(self):
        super().__init__()
        self.panes, self.tails = {}, {}

    def observe(self, agent):
        return self.panes.get(agent.name) or super().observe(agent)

    def pane_tail(self, pane_id, lines):
        assert lines == master_prompt_stall.TAIL_LINES
        tail = self.tails.get(pane_id, "")
        if isinstance(tail, Exception):
            raise tail
        return tail


QUESTION = PaneObservation("waiting", "Which task first?")
INTERRUPTED = PaneObservation("idle")
INTERRUPT = "● Asking the operator\n  ⎿  Interrupted · What should Claude do instead?\n\n─────\n❯ \n─────\n"


def master(store: RedisStore, pane: PaneObservation = QUESTION, slug: str = "sw") -> tuple[AgentRecord, PromptRuntime]:
    name = store.next_name(slug, MASTER)
    agent = AgentRecord(
        name, MASTER, MASTER, pane_id="w1:p1", started_at=START, seat=f"master@{slug}", harness="claude"
    )
    store.put_agent(slug, agent)
    store.seats.occupy(agent.seat, agent.name, START)
    runtime = PromptRuntime()
    runtime.live.add(name)
    runtime.panes[name] = pane
    runtime.tails[agent.pane_id] = INTERRUPT
    return agent, runtime


def operator_says(store, at, slug="sw", text="are you there"):
    inbox = InboxStore(store.redis)
    item = inbox.send("operator", f"master@{slug}", text)
    store.redis.hset(inbox.key("item", item.id), "created_at", at)
    return inbox.get(item.id)


class AlertLedger(FakeLedger):
    def __init__(self) -> None:
        super().__init__([])
        self.alerts: list[tuple[str, str, str]] = []

    def raise_alert(self, slug: str, source: str, text: str, item: str | None = None) -> None:
        self.alerts.append((slug, source, text))


def run(store, runtime, at, slug="sw", ledger=None):
    return master_prompt_stall.run(slug, store.config(slug), store, ledger or AlertLedger(), runtime, at)


def retire_asks(store: RedisStore, agent: AgentRecord) -> list[Item]:
    return [i for i in InboxStore(store.redis).pending_items(agent.seat) if i.ref.startswith(f"{master_retire.REF}:")]


def rows(slug="sw"):
    path = gate_log.gate_log_path(slug)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.feature("log-only-gates-removed")
@pytest.mark.parametrize("pane", [QUESTION, INTERRUPTED], ids=["question", "interrupted"])
def test_a_master_held_on_a_prompt_with_operator_items_is_never_woken_or_recycled(
    store: RedisStore, pane: PaneObservation
) -> None:
    agent, runtime = master(store, pane)
    operator_says(store, START)
    for minutes in (0, 10, 15, 60):
        assert run(store, runtime, START + minutes * MINUTE) == []
    assert [a.state for a in store.agents("sw")] != ["finished"]
    assert retire_asks(store, agent) == []
    assert rows() == []
    assert "reset" not in catalog.defaults()


@pytest.mark.feature("log-only-gates-removed")
def test_a_stale_prompt_hold_is_released_and_another_hold_is_left_to_its_owner(store: RedisStore) -> None:
    agent, runtime = master(store, INTERRUPTED)
    master_retire.hold(store, "sw", agent, f"{master_prompt_stall.HELD}the prompt Which task first?", True, START)
    assert run(store, runtime, START) == []
    assert master_retire.reason(store, "sw", agent.name) == ""
    master_retire.hold(store, "sw", agent, "the swarm is stopping", True, START)
    assert run(store, runtime, START + MINUTE) == []
    assert master_retire.reason(store, "sw", agent.name) == "the swarm is stopping"


@pytest.mark.feature("master-login-limit-recovery")
@pytest.mark.parametrize("state", ["stopping", "stopped"])
def test_stopping_swarm_is_left_to_its_stop(store: RedisStore, state: str) -> None:
    agent, runtime = master(store, INTERRUPTED)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    store.update("sw", state=state)
    assert run(store, runtime, START) == []


@pytest.mark.feature("master-login-limit-recovery")
def test_master_not_live_stays(store: RedisStore) -> None:
    agent, runtime = master(store, INTERRUPTED)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    runtime.live.discard(agent.name)
    assert run(store, runtime, START) == []


LOGIN_LIMIT = "● Login reached its time limit · Please run /login\n\n─────\n❯ \n─────\n"


@pytest.mark.feature("master-login-limit-recovery")
@pytest.mark.parametrize("pane", [INTERRUPTED, PaneObservation("done")], ids=["idle", "done"])
def test_a_master_on_a_login_limit_is_recycled_at_once_without_operator_items(
    store: RedisStore, pane: PaneObservation
) -> None:
    agent, runtime = master(store, pane)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    assert run(store, runtime, START) == [
        f"recycled master {agent.name} in its seat: {master_prompt_stall.LOGIN_LIMITED}"
    ]
    assert [a.state for a in store.agents("sw")] == ["finished"]
    handoff = store.handoff("sw", MASTER)
    assert f"{agent.name} {master_prompt_stall.LOGIN_LIMITED}" in handoff
    assert handoff.endswith("<!-- handoff complete -->\n")
    [row] = transfers.list_transfers(store, "sw")
    assert (row["reason"], row["predecessor"]) == (master_stall.STALLED, agent.name)


@pytest.mark.feature("master-login-limit-recovery")
@pytest.mark.parametrize("pane", [PaneObservation("working"), QUESTION], ids=["working", "question"])
def test_a_master_not_idle_on_a_login_limit_stays(store: RedisStore, pane: PaneObservation) -> None:
    agent, runtime = master(store, pane)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    assert run(store, runtime, START) == []
    assert [a.state for a in store.agents("sw")] != ["finished"]


@pytest.mark.feature("master-login-limit-recovery")
def test_a_dead_master_pane_on_a_login_limit_is_left_to_master_down(store: RedisStore) -> None:
    agent, runtime = master(store, INTERRUPTED)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    runtime.live.discard(agent.name)
    assert run(store, runtime, START) == []


@pytest.mark.feature("master-login-limit-recovery")
def test_a_master_on_a_login_limit_holds_while_the_operator_is_at_its_pane(store: RedisStore) -> None:
    import os

    from scripts.inbox import wake
    from scripts.swarm import idle

    agent, runtime = master(store, PaneObservation("idle", typed="/login"))
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    assert run(store, runtime, START) == []
    runtime.panes[agent.name] = INTERRUPTED
    idle.prompted(store.redis, "sw", agent.name, START)
    quiet = wake.quiet_ms(os.environ)
    assert run(store, runtime, START + quiet - 1) == []
    assert run(store, runtime, START + quiet) == [
        f"recycled master {agent.name} in its seat: {master_prompt_stall.LOGIN_LIMITED}"
    ]
    assert rows() == []


@pytest.mark.feature("master-login-limit-recovery")
def test_a_relaunched_master_on_a_login_limit_waits_out_the_recycle_window(store: RedisStore) -> None:
    agent, runtime = master(store, INTERRUPTED)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    assert run(store, runtime, START) == [
        f"recycled master {agent.name} in its seat: {master_prompt_stall.LOGIN_LIMITED}"
    ]
    successor, _ = master(store, INTERRUPTED)
    runtime.live.add(successor.name)
    runtime.panes[successor.name] = INTERRUPTED
    window = master_prompt_stall.RESET_MINUTES * MINUTE
    assert run(store, runtime, START + window - 1) == []
    ledger = AlertLedger()
    assert run(store, runtime, START + window, ledger=ledger) == [
        f"recycled master {successor.name} in its seat: {master_prompt_stall.LOGIN_LIMITED}",
        f"raised the master login alert: {master_prompt_stall.LOGIN_ALERT}",
    ]
    assert ledger.alerts == [("sw", master_prompt_stall.LOGIN_ALERT_SOURCE, master_prompt_stall.LOGIN_ALERT)]
    third, _ = master(store, INTERRUPTED)
    runtime.live.add(third.name)
    runtime.panes[third.name] = INTERRUPTED
    assert run(store, runtime, START + 2 * window, ledger=ledger) == [
        f"recycled master {third.name} in its seat: {master_prompt_stall.LOGIN_LIMITED}"
    ]
    assert len(ledger.alerts) == 1
    assert int(store.redis.get(store.key("sw", master_prompt_stall.LOGIN_ALERT_KEY))) == START + window
    assert 0 < store.redis.ttl(store.key("sw", master_prompt_stall.LOGIN_ALERT_KEY)) <= master_prompt_stall.DAY_S


@pytest.mark.feature("master-login-limit-recovery")
def test_a_repeat_login_recycle_raises_no_alert_while_a_stored_slot_is_spare(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "spare", lambda: True)
    agent, runtime = master(store, INTERRUPTED)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    ledger = AlertLedger()
    run(store, runtime, START, ledger=ledger)
    successor, _ = master(store, INTERRUPTED)
    runtime.live.add(successor.name)
    runtime.panes[successor.name] = INTERRUPTED
    assert run(store, runtime, START + master_prompt_stall.RESET_MINUTES * MINUTE, ledger=ledger) == [
        f"recycled master {successor.name} in its seat: {master_prompt_stall.LOGIN_LIMITED}"
    ]
    assert ledger.alerts == []


@pytest.mark.feature("master-quota-login-guidance")
def test_master_login_alert_names_the_master_login_command() -> None:
    assert master_prompt_stall.LOGIN_ALERT == (
        "The master hit the Claude login limit again and no stored master login is left that passes its check; "
        "add a master login slot with agentihooks claude login --master so the master can run."
    )


@pytest.mark.feature("master-login-limit-recovery")
def test_a_login_limit_recycle_marks_the_slots_the_master_holds(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_claude_login

    marked: list[str] = []
    monkeypatch.setattr(master_claude_login, "mark_held_failed", lambda name: marked.append(name) or [1])
    agent, runtime = master(store, INTERRUPTED)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    run(store, runtime, START)
    assert marked == [agent.name]


@pytest.mark.feature("master-login-limit-recovery")
def test_a_login_limit_recycle_closes_the_retire_ask_and_stamps_its_window(store: RedisStore) -> None:
    agent, runtime = master(store, INTERRUPTED)
    master_retire.hold(store, "sw", agent, "a handoff was asked", True, START - MINUTE)
    [ask] = retire_asks(store, agent)
    runtime.tails[agent.pane_id] = LOGIN_LIMIT
    assert run(store, runtime, START) == [
        f"recycled master {agent.name} in its seat: {master_prompt_stall.LOGIN_LIMITED}"
    ]
    assert InboxStore(store.redis).get(ask.id).reason == f"done: {master_prompt_stall.LOGIN_RECYCLED}"
    assert master_retire.reason(store, "sw", agent.name) == ""
    assert f"Continue as the master of sw; {agent.name}" in store.handoff("sw", MASTER)
    recycle = store.key("sw", master_prompt_stall.LOGIN_RECYCLE_KEY)
    assert 0 < store.redis.ttl(recycle) <= master_prompt_stall.DAY_S


@pytest.mark.feature("master-login-limit-recovery")
def test_a_master_whose_pane_tail_cannot_be_read_stays(store: RedisStore) -> None:
    agent, runtime = master(store, INTERRUPTED)
    runtime.tails[agent.pane_id] = RuntimeError("pane gone")
    assert run(store, runtime, START) == []
    assert [a.state for a in store.agents("sw")] != ["finished"]
