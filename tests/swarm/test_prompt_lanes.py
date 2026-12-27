"""What an agent and a master read about the numbered swarm lanes in a prompt, a handoff and the refocus block."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import swarm_refocus
from scripts.feature_checks import swarm_lane_intents
from scripts.handoff import envelope
from scripts.hub import admission
from scripts.storage.errors import StoreGone
from scripts.swarm import (
    admission_view,
    fresh_proof,
    hook_redis,
    lane_lines,
    ledger_client,
    ledger_read,
    prompt,
    runtime,
)
from scripts.swarm.health import focus_check
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_link, storage
from tests.helpers.narrow_ledger import DocLedger
from tests.hub.test_admission import claimant_only
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_readiness import doc, task
from tests.swarm.test_take_master import taker  # noqa: F401
from tests.swarm_ledger import legacy_page

pytestmark = pytest.mark.unit

SLUG = "sw"
ENGINEER, MASTER_NAME = "engineer@a1b2c3-0001", "master@a1b2c3-0001"
WEIGHTS = [50, 30, 20]
INTENTS = {1: "the main order", 2: "faster builds"}
LANE_1 = "Swarm lane 1, weight 50, 2 unfinished tasks: the main order"
LANE_2 = "Swarm lane 2, weight 30, 1 unfinished task: faster builds"
LANE_3 = "Swarm lane 3, weight 20, 1 unfinished task"
AGENT_LINE = "Swarm lane 2: faster builds"


def lanes(**given: int) -> dict[str, Any]:
    """A ledger with one open task for each name, in the swarm lane given; 0 leaves the lane unset."""
    return doc([{**task(name), **({"swarm_lane": lane} if lane else {})} for name, lane in given.items()])


def three() -> dict[str, Any]:
    return lanes(t1=0, t2=0, t3=2, t4=3)


def one() -> dict[str, Any]:
    return lanes(t1=0, t2=1)


@pytest.mark.feature("swarm-lane-intent-lines")
def test_each_lane_with_unfinished_work_is_one_line_with_weight_count_and_intent() -> None:
    assert lane_lines.lines(three(), WEIGHTS, INTENTS) == [LANE_1, LANE_2, LANE_3]


@pytest.mark.feature("swarm-lane-intent-lines")
def test_nothing_is_listed_when_only_lane_1_holds_work() -> None:
    finished = doc([task("t1"), task("t2", swarm_lane=2, state="done"), task("t3", swarm_lane=3, out_of_scope=True)])
    assert lane_lines.lines(one(), WEIGHTS, INTENTS) == []
    assert lane_lines.lines(finished, WEIGHTS, INTENTS) == []
    assert lane_lines.lines(doc([]), WEIGHTS, INTENTS) == []


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_lane_1_task_lane_2_waits_on_counts_in_lane_2_and_an_empty_lane_1_is_not_listed() -> None:
    pulled = doc([task("t1"), task("t2", swarm_lane=2, depends_on=["t1"])])
    assert lane_lines.lines(pulled, WEIGHTS, INTENTS) == ["Swarm lane 2, weight 30, 2 unfinished tasks: faster builds"]


@pytest.mark.feature("swarm-lane-intent-lines")
def test_an_agent_on_lane_2_work_reads_the_intent_under_its_task() -> None:
    given = {"id": "t3", "title": "Cache wheels", "phase": "p1", "description": "Keep the wheels."}
    plain = prompt.build(SLUG, "/repo", "eng", ENGINEER, given)
    built = prompt.build(SLUG, "/repo", "eng", ENGINEER, {**given, lane_lines.WORK: AGENT_LINE})
    assert built == plain.replace("\nKeep the wheels.\n", f"\nKeep the wheels.\n{AGENT_LINE}\n", 1)
    assert built != plain


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_master_prompt_lists_the_open_lanes_and_is_unchanged_without_any(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompt, "summary_lines", lambda slug: [])
    given: dict[str, Any] = {"id": MASTER, "handoff": ""}
    plain = prompt.build_master(SLUG, "/repo", MASTER_NAME, given)
    built = prompt.build_master(SLUG, "/repo", MASTER_NAME, {**given, lane_lines.OPEN: [LANE_1, LANE_2]})
    assert f"\n{lane_lines.NOW}\n{LANE_1}\n{LANE_2}\n" in built
    assert built.replace(f"{lane_lines.NOW}\n{LANE_1}\n{LANE_2}\n", "") == plain
    assert prompt.build_master(SLUG, "/repo", MASTER_NAME, {**given, lane_lines.OPEN: []}) == plain


@pytest.fixture
def ledgers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    return tmp_path


def settings() -> Any:
    return SimpleNamespace(lane_weights=WEIGHTS, lane_intents=INTENTS)


@pytest.mark.feature("swarm-lane-intent-lines")
def test_the_open_lanes_are_read_from_the_stored_ledger(ledgers: Path) -> None:
    legacy_page.store(ledgers, SLUG, three())
    assert lane_lines.read(SLUG, settings) == [LANE_1, LANE_2, LANE_3]


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_ledger_with_every_row_in_lane_1_is_never_read_whole(ledgers: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def whole(*_: str) -> dict[str, Any]:
        raise AssertionError("the whole ledger was read")

    legacy_page.store(ledgers, SLUG, one())
    monkeypatch.setattr(ledger_read, "parts", whole)
    assert lane_lines.read(SLUG, settings) == []


@pytest.mark.feature("swarm-lane-intent-lines")
def test_the_open_lanes_of_a_hosted_ledger_come_from_its_whole_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_link, "remote", lambda environ=None: True)
    monkeypatch.setattr(storage, "shared", lambda: None)
    monkeypatch.setattr(ledger_client.LedgerClient, "state", lambda self, slug: three())
    assert lane_lines.read(SLUG, settings) == [LANE_1, LANE_2, LANE_3]


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_ledger_that_cannot_be_read_lists_no_lane(ledgers: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*_: str) -> dict[str, Any]:
        raise SwarmError("unreachable")

    legacy_page.store(ledgers, SLUG, three())
    monkeypatch.setattr(ledger_read, "parts", down)
    assert lane_lines.read(SLUG, settings) == []


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.create(SwarmConfig(SLUG, "/repo", 2, 2, lane_weights=WEIGHTS, lane_intents=INTENTS))
    return found


def handed(store: RedisStore, ledger: dict[str, Any]) -> dict[str, Any]:
    master = AgentRecord(MASTER_NAME, MASTER, MASTER, seat=f"master@{SLUG}")
    return envelope.with_orders({"ledger": SLUG}, store, SimpleNamespace(state=lambda slug: ledger), master)


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_master_envelope_carries_the_open_lanes_and_the_successor_reads_them_after_the_orders(
    store: RedisStore,
) -> None:
    found = handed(store, three())
    assert found == {"ledger": SLUG, "orders": [], "swarm_lanes": [LANE_1, LANE_2, LANE_3]}
    assert prompt.handoff_lines({"handoff_envelope": found}) == [
        "Handoff runtime envelope:",
        json.dumps({"ledger": SLUG}, indent=2),
        prompt.ORDERS_NONE,
        lane_lines.AT_HANDOFF,
        LANE_1,
        LANE_2,
        LANE_3,
    ]


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_master_envelope_says_nothing_of_lanes_when_only_lane_1_holds_work(store: RedisStore) -> None:
    assert handed(store, one()) == {"ledger": SLUG, "orders": []}


def admitted(store: RedisStore, ledger: dict[str, Any], task_id: str) -> dict[str, Any]:
    """The task a hub admission hands the hive, from the narrow reads of ledger alone."""

    def unread(slug: str) -> dict[str, Any]:
        raise AssertionError("the whole ledger was read")

    reads: Any = DocLedger(ledger)
    reads.state = unread
    source: Any = SimpleNamespace(slugs=lambda: [SLUG], state=unread)
    admitter = admission.Admission(store, reads, source, clock=lambda: 7_000)
    admitter.view = admission_view.Narrow(lambda: store, reads, source, claims=claimant_only)
    answer = admitter.admit(SLUG, {"hive": "hive-a", "task": task_id, "lane": "eng", "generation": 0})
    assert answer is not None
    found: dict[str, Any] = answer["task"]
    return found


@pytest.mark.feature("swarm-lane-intent-lines")
def test_an_admitted_lane_2_task_carries_its_line_and_reads_it_in_its_prompt(store: RedisStore) -> None:
    found = admitted(store, lanes(t1=2), "t1")
    assert found[lane_lines.WORK] == AGENT_LINE
    assert f"\n{AGENT_LINE}\n" in prompt.build(SLUG, "/repo", "eng", found["claimed_by"], found)


@pytest.mark.feature("swarm-lane-intent-lines")
def test_an_admitted_lane_1_task_carries_the_line_of_the_lane_that_waits_on_it(store: RedisStore) -> None:
    ledger = doc([task("t1"), task("t2", swarm_lane=2, depends_on=["t1"])])
    assert admitted(store, ledger, "t1")[lane_lines.WORK] == AGENT_LINE


@pytest.mark.feature("swarm-lane-intent-lines")
def test_an_admitted_task_of_a_lane_without_an_intent_carries_no_line(store: RedisStore) -> None:
    assert lane_lines.WORK not in admitted(store, lanes(t1=3), "t1")


@pytest.mark.feature("swarm-lane-intent-lines")
def test_an_admitted_lane_1_task_carries_no_line_beside_open_lanes(store: RedisStore) -> None:
    found = admitted(store, three(), "t1")
    assert lane_lines.WORK not in found
    assert "Swarm lane" not in prompt.build(SLUG, "/repo", "eng", found["claimed_by"], found)


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_claim_gate_verdict_names_only_a_lane_beyond_the_first() -> None:
    ledger = doc([task("t1"), task("t2", swarm_lane=2, depends_on=["t3"]), task("t3")])
    rows = focus_check.target("phases/p1", focus_check.view(ledger, ""))["tasks"]
    assert [row.get("swarm_lane") for row in rows] == [None, 2, 2]
    assert "swarm_lane" not in rows[0]


class Reached(Exception):
    """The launch reached the opening prompt."""


@pytest.mark.feature("swarm-lane-intent-lines")
@pytest.mark.parametrize(("lane", "carried"), [(MASTER, [LANE_1, LANE_2]), ("eng", None)])
def test_every_master_launch_carries_the_open_lanes_to_its_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, carried: list[str] | None
) -> None:
    def build(slug: str, repo: str, built: str, name: str, task: dict[str, Any], **_: Any) -> str:
        raise Reached(task.get(lane_lines.OPEN))

    monkeypatch.setattr(lane_lines, "read", lambda slug, settings, ledger=None: [LANE_1, LANE_2])
    monkeypatch.setattr(prompt, "build", build)
    herdr = runtime.HerdrRuntime(home=tmp_path, choose=lambda requested, environ: ("codex", "open"))
    config = SimpleNamespace(
        slug=SLUG,
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={lane: {"agent": "codex"}},
        autonomy="delegate",
        master_agent="codex",
        codex_inbox_transport="exec",
    )
    given = {"id": lane, "title": "Seat", "seat": f"{lane}@{SLUG}", "peer": "", "handoff": ""}
    with pytest.raises(Reached) as reached:
        herdr.spawn(config, lane, f"{lane}@a1b2c3-0001", given)
    assert reached.value.args == (carried,)


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_session_that_takes_the_master_seat_reads_the_open_lanes(
    taker: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(lane_lines, "read", lambda slug, settings, ledger=None: [LANE_1, LANE_2])
    assert run("sw", "take-master") == 0
    assert f"\n{lane_lines.NOW}\n{LANE_1}\n{LANE_2}\n" in capsys.readouterr().out


@pytest.mark.feature("swarm-lane-intent-lines")
def test_the_master_refocus_block_names_the_open_lanes_above_the_plan() -> None:
    ledger: dict[str, Any] = {"title": "T", "overview": "O"}
    plain = swarm_refocus.build_block(ledger, MASTER, 1500)
    block = swarm_refocus.build_block({**ledger, lane_lines.OPEN: [LANE_1, LANE_2]}, MASTER, 1500)
    named = f"Open swarm lanes: {LANE_1}; {LANE_2}\n"
    assert f"\n{named}Plan: O\n" in block
    assert block.replace(named, "") == plain
    clipped = swarm_refocus.build_block({**ledger, lane_lines.OPEN: ["x" * 1000]}, MASTER, 1500)
    assert f"Open swarm lanes: {'x' * 299}…\n" in clipped


@pytest.mark.feature("swarm-lane-intent-lines")
def test_the_refocus_reads_the_lanes_only_when_a_master_is_due_its_block(
    ledgers: Path, store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[str] = []
    whole = ledger_read.parts

    def counted(slug: str, *keys: str) -> dict[str, Any]:
        reads.append(slug)
        return whole(slug, *keys)

    legacy_page.store(ledgers, SLUG, three())
    monkeypatch.setattr(swarm_refocus, "STATE_DIR", ledgers / "refocus")
    monkeypatch.setattr(hook_redis, "client", lambda environ=None: store.redis)
    monkeypatch.setattr(ledger_read, "parts", counted)
    bound = {"AGENTIHOOKS_SWARM": SLUG, "LEDGER_DIR": str(ledgers)}
    master = {**bound, "AGENTIHOOKS_SWARM_TASK": MASTER}

    assert "Open swarm lanes" not in swarm_refocus.refocus_context(
        "s1", "prompt", {**bound, "AGENTIHOOKS_SWARM_TASK": "t3"}
    )
    assert reads == []
    assert f"Open swarm lanes: {LANE_1}; {LANE_2}; {LANE_3}\n" in swarm_refocus.refocus_context("s2", "prompt", master)
    assert swarm_refocus.refocus_context("s2", "prompt", master) == ""
    assert reads == [SLUG]


@pytest.mark.feature("swarm-lane-intent-lines")
def test_a_store_that_is_down_keeps_the_refocus_block_without_lanes(
    ledgers: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(environ: Any = None) -> Any:
        raise StoreGone("unreachable")

    legacy_page.store(ledgers, SLUG, three())
    monkeypatch.setattr(swarm_refocus, "STATE_DIR", ledgers / "refocus")
    monkeypatch.setattr(hook_redis, "client", down)
    master = {"AGENTIHOOKS_SWARM": SLUG, "LEDGER_DIR": str(ledgers), "AGENTIHOOKS_SWARM_TASK": MASTER}
    block = swarm_refocus.refocus_context("s1", "prompt", master)
    assert block.startswith("=== SWARM REFOCUS") and "Open swarm lanes" not in block


@pytest.mark.feature("swarm-lane-intent-lines")
@pytest.mark.parametrize(("broken", "answer"), [("", None), ("work", ""), ("lines", [])])
def test_a_fresh_session_check_tells_whether_the_lane_lines_reach_a_prompt_and_a_handoff(
    monkeypatch: pytest.MonkeyPatch, broken: str, answer: object
) -> None:
    assert fresh_proof.CHECKS["swarm-lane-intents"] is swarm_lane_intents.told
    if broken:
        monkeypatch.setattr(lane_lines, broken, lambda *_: answer)
    assert swarm_lane_intents.told() is (broken == "")
