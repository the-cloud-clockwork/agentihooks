import importlib
from concurrent.futures import Future
from dataclasses import replace
from time import monotonic
from typing import Any, cast

import pytest
from nats import errors as nats_errors

from scripts.events import nats
from scripts.events.bus import PayloadTooLarge, StateConflict
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.events.subjects import subject
from scripts.hive import nats_grant
from tests.hive.test_nats_grant import _user_creds, _violations
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit
POLICY = QueuePolicy(max_deliver=1, ack_wait_ms=100)


def event(swarm="rig", identity="own"):
    return Envelope(identity, "execution.started", swarm, "execution", "work", 1, 0, "member", {})


@pytest.fixture
def hub(signer):
    bus = nats.open_bus(
        BusConfig(
            backend="nats", url=signer.url, scoped=True, credentials=_user_creds(signer.account, "hub"), queue=POLICY
        )
    )
    from tests.events.test_nats_state import guard_state_reads

    guard_state_reads(bus._js)
    try:
        yield bus
    finally:
        bus.close()


def member(signer, swarm="rig"):
    from tests.events.test_nats_state import guard_state_reads

    configured = replace(signer, member_swarms={"m1": (swarm,)})
    client = nats.open_bus(
        BusConfig(
            backend="nats",
            url=signer.url,
            scoped=True,
            provision=False,
            credentials=nats_grant.mint(configured, "m1"),
            queue=POLICY,
        )
    )
    guard_state_reads(client._js)
    return client


def test_member_scoped_bus_logs_queues_and_keeps_state(hub, signer):
    from scripts.events.nats_scope import NatsScopedBus
    from scripts.events.nats_state import ScopedStateStore

    own = hub.for_swarm("rig")
    assert isinstance(own, NatsScopedBus)
    assert hub.for_swarm("rig") is own
    own.queue("eng", POLICY)
    own.state("spoke-work")
    own.events.consumer("member-events", "swarm.rig.>")
    own.dead.consumer("member-dead", "dead.>")
    client = member(signer)
    try:
        scoped = client.for_swarm("rig")
        queue = scoped.queue("swarm.rig.ready.eng", POLICY)
        work = event()
        assert queue.offer(work)
        delivery = queue.take(1000)
        assert delivery.event == work
        delivery.ack()
        assert scoped.events.publish(subject("rig", "execution", "started"), work)
        [logged] = scoped.events.consumer("member-events", "swarm.rig.>").fetch(1, 1000)
        assert logged.event == work
        logged.ack()
        state = scoped.state("spoke-work")
        assert isinstance(state, ScopedStateStore)
        revision = state.create("key", b"first")
        updated = state.update("key", b"second", revision)
        assert state.get("key").value == b"second"
        assert state.get("key").revision == updated
        assert [(entry.value, entry.revision) for entry in state.watch("key")] == [
            (b"first", revision),
            (b"second", updated),
        ]
        with pytest.raises(StateConflict):
            state.update("key", b"stale", revision)
        assert scoped.dead.publish("dead.rig", work)
        [dead] = scoped.dead.consumer("member-dead", "dead.>").fetch(1, 1000)
        assert dead.event == work
        dead.ack()
    finally:
        client.close()


def test_scoped_queue_attempt_cap_moves_work_to_its_own_dead_stream(hub, signer):
    own = hub.for_swarm("rig")
    own.queue("eng", POLICY).offer(event())
    own.dead.consumer("attempts", "dead.>")
    client = member(signer)
    try:
        scoped = client.for_swarm("rig")
        queue = scoped.queue("eng", POLICY)
        delivery = queue.take(1000)
        assert delivery.attempt == 1
        delivery.nak()
        assert queue.take(1000) is None
        [dead] = scoped.dead.consumer("attempts", "dead.>").fetch(1, 1000)
        assert dead.event.cause == "own"
        assert dead.event.data["attempts"] == 1
        dead.ack()
    finally:
        client.close()


@pytest.mark.parametrize(
    "target",
    [
        "swarm.other.queue.eng.work",
        "swarm.other.dead.letter",
        "swarm.other.state.spoke-work.key",
        "$JS.API.STREAM.MSG.GET.AGENTIHOOKS_6f74686572_STATE_spoke-work",
        "$JS.API.CONSUMER.MSG.NEXT.AGENTIHOOKS_6f74686572_QUEUE_eng.eng",
    ],
)
def test_member_is_refused_foreign_resources_that_exist(hub, signer, target):
    foreign = hub.for_swarm("other")
    foreign.queue("eng", POLICY).offer(event("other", "foreign"))
    foreign.state("spoke-work").create("key", b"foreign")
    foreign.dead.publish("dead.other", event("other", "foreign"))
    configured = replace(signer, member_swarms={"m1": ("rig",)})

    async def act(nc):
        await nc.publish(target, b"{}")

    assert _violations(configured, nats_grant.mint(configured, "m1"), act, refused=True) == [
        f'nats: permissions violation for publish to "{target.lower()}"'
    ]


def test_legacy_bus_and_scoped_bus_keep_working_on_the_same_server(signer):
    legacy = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "legacy")))
    legacy_queue = legacy.queue("swarm.old.ready.eng", POLICY)
    old = event("old", "old")
    legacy_queue.offer(old)
    legacy.state("spoke-work").create("old", b"legacy")
    modern = nats.open_bus(
        BusConfig(backend="nats", url=signer.url, scoped=True, credentials=_user_creds(signer.account, "modern"))
    )
    try:
        modern.migrate_state("rig", "spoke-work", [])
        scoped = modern.for_swarm("rig")
        scoped.queue("eng", POLICY).offer(event())
        scoped.state("spoke-work").create("old", b"scoped")
        assert legacy.events.publish(subject("old", "task", "ready"), old)
        assert legacy_queue.take(1000).event == old
        assert legacy.state("spoke-work").get("old").value == b"legacy"
        assert scoped.state("spoke-work").get("old").value == b"scoped"
        assert scoped.queue("eng", POLICY).take(1000).event == event()
    finally:
        modern.close()
        legacy.close()


def test_hub_fans_in_scoped_event_streams_with_existing_reactor_filters(hub: Any) -> None:
    inventory = hub._js.streams_info_iterator

    async def bounded_inventory(*, offset: int) -> Any:
        assert isinstance(offset, int) and offset >= 0
        return await inventory(offset=offset)

    hub._js.streams_info_iterator = bounded_inventory
    consumer = hub.events.consumer("aggregate", "swarm.*.execution.started")
    assert hub.events.publish(subject("rig", "execution", "started"), event())
    assert hub.events.publish(subject("other", "execution", "started"), event("other", "second"))
    deadline = monotonic() + 1
    deliveries = []
    while len(deliveries) < 2 and (remaining := int((deadline - monotonic()) * 1000)) > 0:
        batch = consumer.fetch(10, remaining)
        deliveries.extend(batch)
        for delivery in batch:
            delivery.ack()
    assert {delivery.event.swarm for delivery in deliveries} == {"rig", "other"}


@pytest.mark.feature("hive-own-stop-consumer")
def test_hub_fans_in_scoped_stop_streams_and_the_legacy_events_stream(hub: Any) -> None:
    consumer = hub.stops.consumer("aggregate-stops", "swarm.*.execution.stop.*")
    assert hub.stops.consumer("aggregate-stops", "swarm.*.execution.stop.*", POLICY) is consumer
    assert hub.stops.publish(subject("rig", "execution", "stop", "h1"), event())
    assert hub.stops.publish(subject("other", "execution", "stop", "h2"), event("other", "second"))
    assert hub._legacy_stops.publish(subject("old", "execution", "stop", "h3"), event("old", "third"))
    deadline = monotonic() + 1
    deliveries = []
    while len(deliveries) < 3 and (remaining := int((deadline - monotonic()) * 1000)) > 0:
        batch = consumer.fetch(10, remaining)
        deliveries.extend(batch)
        for delivery in batch:
            delivery.ack()
    assert {delivery.event.swarm for delivery in deliveries} == {"rig", "other", "old"}


def test_member_state_exists_before_its_first_event(hub, signer):
    from scripts.hive import buckets

    hub.for_swarm("rig")
    client = member(signer)
    try:
        own = client.for_swarm("rig")
        for bucket in buckets.NAMES:
            assert own.state(bucket).get("missing") is None
        assert own.state("hive-presence").create("hive-a", b"present")
    finally:
        client.close()


def test_nats_aggregate_consumers_preserve_configured_policy(hub):
    consumer = hub.events.consumer("configured-events", "swarm.>")
    assert hub.events.consumer("configured-events", "swarm.>", POLICY) is consumer
    dead = hub.dead.consumer("configured-dead", "dead.>")
    assert hub.dead.consumer("configured-dead", "dead.>", POLICY) is dead


def test_scoped_nats_root_routes_queues_and_dead_letters(hub):
    own = hub.for_swarm("rig")
    queue = hub.queue("swarm.rig.ready.eng", POLICY)
    assert queue is own.queue("eng", POLICY)
    assert queue._subject == "swarm.rig.queue.eng.work"
    assert queue._filter == "swarm.rig.queue.eng.>"
    assert queue.policy == POLICY
    assert queue.offer(event())
    assert queue.take(1000).event == event()
    for name in ["eng", "swarm.rig.ready.eng.extra", "other.rig.ready.eng", "swarm.rig.other.eng"]:
        with pytest.raises(ValueError) as caught:
            hub.queue(name, POLICY)
        assert str(caught.value) == "select a swarm before opening a scoped queue"
    consumer = hub.dead.consumer("aggregate-dead", "dead.>")
    assert hub.dead.publish("dead.rig", event())
    [dead] = consumer.fetch(1, 1000)
    assert dead.event == event()
    dead.ack()


def test_scoped_member_refuses_root_state_and_pending_queue_import(hub, signer):
    from scripts.events.nats_state import IMPORT_PENDING
    from scripts.events.subjects import stream_name

    own = hub.for_swarm("rig")
    queue = own.queue("eng", POLICY)
    info = hub._loop.run(hub._js.stream_info(queue._stream))
    hub._loop.run(hub._js.update_stream(config=replace(info.config, metadata={IMPORT_PENDING: "queue"})))
    client = member(signer)
    try:
        with pytest.raises(PermissionError) as caught:
            client.state("spoke-work")
        assert str(caught.value) == "select a swarm before opening scoped state"
        with pytest.raises(RuntimeError) as caught:
            client.for_swarm("rig").queue("eng", POLICY)
        assert str(caught.value) == "scoped queue migration is incomplete"
        assert queue._stream == stream_name("rig", "QUEUE_eng")
    finally:
        client.close()
    client = member(signer)
    client.close()
    with pytest.raises(RuntimeError) as caught:
        client.for_swarm("rig")
    assert str(caught.value) == "bus is closed"


def test_scoped_event_consumers_dead_letter_within_their_own_swarm(hub, signer):
    own = hub.for_swarm("rig")
    own.events.consumer("capped-events", "swarm.rig.>", POLICY)
    own.dead.consumer("capped-dead", "dead.>", POLICY)
    client = member(signer)
    try:
        view = client.for_swarm("rig")
        consumer = view.events.consumer("capped-events", "swarm.rig.>", POLICY)
        assert view.events.publish("swarm.rig.ready", event())
        [delivery] = consumer.fetch(1, 1000)
        delivery.nak()
        assert consumer.fetch(1, 1000) == []
        [dead] = view.dead.consumer("capped-dead", "dead.>", POLICY).fetch(1, 1000)
        assert dead.event.cause == "own"
        dead.ack()
    finally:
        client.close()


def test_a_scoped_member_reaches_the_hub_slot_service_only_through_its_own_swarm(hub, signer):
    from scripts.hive import account_slots
    from scripts.hub import slots

    slots.serve(hub, clock=lambda: 1000)
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    client = member(signer)
    try:
        own = account_slots.Remote(account_slots.asker(client.for_swarm("rig"), "rig", "m1"), "m1", lambda: report)
        assert own.take("one", "claude") == "a"
        foreign = account_slots.Remote(account_slots.asker(client, "other", "m1", 500), "m1", lambda: report)
        with pytest.raises(TimeoutError, match="^request to 'slots.other.m1' timed out after 500 ms$"):
            foreign.take("two", "claude")
        posing = account_slots.Remote(account_slots.asker(client.for_swarm("rig"), "rig", "m2", 500), "m2")
        with pytest.raises(TimeoutError, match="^request to 'slots.rig.m2' timed out after 500 ms$"):
            posing.release("one", "claude", "a")
        own.release("one", "claude", "a")
        assert own.take("two", "claude") == "a"
    finally:
        client.close()


@pytest.mark.feature("hub-slot-requests-answered-concurrently")
def test_a_slow_admission_does_not_delay_a_heartbeat_answer_on_the_same_hub(hub: Any, signer: Any) -> None:
    import threading

    from scripts.hive import account_slots
    from scripts.hub import slots

    entered, release = threading.Event(), threading.Event()

    class SlowAdmission:
        def admit(self, slug: str, request: dict[str, Any]) -> None:
            entered.set()
            release.wait(30)

    admitter: Any = SlowAdmission()
    slots.serve(hub, clock=lambda: 1000, admitter=admitter)
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    client = member(signer)
    admitted: list[Any] = []
    admit = account_slots.asker(client.for_swarm("rig"), "rig", "m1", 30_000)
    beat = account_slots.Remote(account_slots.asker(client.for_swarm("rig"), "rig", "m1", 3_000), "m1")
    admitting = threading.Thread(target=lambda: admitted.append(admit({"op": "admit", "hive": "m1", "task": "t"})))
    admitting.start()
    try:
        assert entered.wait(10)
        beat.heartbeat(report, {})
        assert admitting.is_alive()
    finally:
        release.set()
        admitting.join(30)
        client.close()
    assert admitted == [None]


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_claim_reaches_the_free_hub_with_the_hubs_own_login_and_the_busy_one_once_that_is_gone(signer: Any) -> None:
    from scripts.hive import account_slots
    from scripts.hub import slots
    from scripts.hub.free_hub import FreeHub

    class Answers:
        def __init__(self, name: str) -> None:
            self.name = name

        def admit(self, slug: str, request: dict[str, Any]) -> dict[str, str]:
            return {"name": self.name}

    def own(subject: str, data: bytes) -> bytes:
        return slots.handle(free, subject, data, admitter=cast(Any, Answers("free")))

    def refused(subject: str, data: bytes, error: PayloadTooLarge) -> bytes:
        return b""

    grants: Any = importlib.import_module("tests.hive.test_nats_grant")
    login: str = grants._signed(signer, "hub", nats_grant.controller_claims())
    config = BusConfig(backend="nats", url=signer.url, scoped=True, credentials=login, queue=POLICY)
    busy: Any = nats.open_bus(config)
    free: Any = nats.open_bus(config)
    client: Any = member(signer)
    try:
        at_work, at_rest = FreeHub(busy, "busy", 15_000), FreeHub(free, "free", 15_000)
        slots.serve(busy, admitter=cast(Any, Answers("busy")), free=at_work)
        at_rest.serve(own, refused)
        at_rest.settle(False)
        at_work.settle(True)
        claim = account_slots.asker(client.for_swarm("rig"), "rig", "m1")
        assert claim({"op": "admit", "hive": "m1", "task": "t"}) == {"name": "free"}
        free.close()
        assert claim({"op": "admit", "hive": "m1", "task": "t"}) == {"name": "busy"}
    finally:
        for bus in (client, busy, free):
            bus.close()


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_hive_may_not_hand_a_claim_to_a_hub_itself(signer: Any) -> None:
    grants: Any = importlib.import_module("tests.hive.test_nats_grant")

    refused: list[str] = grants._publish_refusals(signer, grants._member(signer, "scoped"), "_INBOX.hub-claims.free")

    assert [line.lower() for line in refused] == ['nats: permissions violation for publish to "_inbox.hub-claims.free"']


@pytest.mark.feature("hub-slot-serve-drops-abandoned-requests")
def test_a_slot_take_the_hive_stopped_waiting_for_never_claims_the_slot(
    hub: Any, signer: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Thirty three held admissions fill every hub serve thread, so a take sent after them waits in the hub queue
    past the hive's wait; one freed thread then drains the queue in order, and the next execution's take finds the
    slot free."""
    import re
    import threading
    import time

    from scripts.hive import account_slots
    from scripts.hub import slots

    monkeypatch.setattr(account_slots, "REQUEST_TIMEOUT_MS", 500)
    gates = {f"held-{n}": threading.Event() for n in range(33)}
    entered: list[str] = []

    class HeldAdmission:
        def admit(self, slug: str, request: dict[str, Any]) -> None:
            entered.append(request["task"])
            gates[request["task"]].wait(30)

    admitter: Any = HeldAdmission()
    slots.serve(hub, clock=lambda: 1000, admitter=admitter)
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    client = member(signer)
    rig = client.for_swarm("rig")
    try:
        hold = account_slots.asker(rig, "rig", "m1", 20)
        for task in gates:
            with pytest.raises(TimeoutError):
                hold({"op": "admit", "hive": "m1", "task": task})
        lost = account_slots.Remote(account_slots.asker(rig, "rig", "m1", 500), "m1", lambda: report)
        with pytest.raises(TimeoutError):
            lost.take("lost", "claude")
        time.sleep(0.2)
        queued = gates.keys() - set(entered)
        for task in (entered[0], *queued):
            gates[task].set()
        after = account_slots.Remote(account_slots.asker(rig, "rig", "m1", 5_000), "m1", lambda: report)
        assert after.take("next", "claude") == "a"
    finally:
        for gate in gates.values():
            gate.set()
        client.close()
    dropped = (
        r"^bus: dropped a request on 'slots\.rig\.m1' after it waited \d+ ms in the serve queue, "
        r"past its requester's 500 ms wait$"
    )
    assert re.search(dropped, capsys.readouterr().err, re.MULTILINE)


@pytest.mark.feature("hub-slot-serve-drops-abandoned-requests")
def test_a_bus_serves_eight_requests_at_once_and_closing_it_never_starts_the_queued_ones(hub: Any) -> None:
    """Nine held requests leave one queued behind the bus's eight serve threads; closing the bus returns while all eight
    are held and cancels the queued one, so freeing the threads afterwards starts nothing more."""
    import threading
    import time

    gate = threading.Event()
    entered: list[bytes] = []

    def held(subject: str, data: bytes) -> bytes:
        entered.append(data)
        gate.wait(30)
        return data

    hub.serve("swarm.rig.held", "workers", held)
    try:
        for n in range(9):
            with pytest.raises(TimeoutError):
                hub.request("swarm.rig.held", str(n).encode(), 20)
        time.sleep(0.1)
        closing = threading.Thread(target=hub.close)
        closing.start()
        closing.join(5)
        assert not closing.is_alive()
    finally:
        gate.set()
    hub._serving.shutdown(wait=True)
    assert sorted(entered) == [str(n).encode() for n in range(8)]


@pytest.mark.feature("hub-slot-request-queue-timing")
def test_every_slot_request_reports_queue_wait_and_shared_running_handlers(
    hub: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio
    import threading
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    queued: list[tuple[Any, ...]] = []
    entered = threading.Event()
    release = threading.Event()
    handled: list[bytes] = []

    def held(subject: str, data: bytes) -> bytes:
        entered.set()
        assert release.wait(5)
        return data

    def slot(subject: str, data: bytes) -> bytes:
        handled.append(data)
        if data == b"fail":
            raise ValueError("handler failed")
        return data

    with monkeypatch.context() as patch:
        patch.setattr(hub, "_nc", SimpleNamespace(max_payload=100, subscribe=AsyncMock(), flush=AsyncMock()))
        patch.setattr(hub, "_loop", SimpleNamespace(run=asyncio.run))
        patch.setattr(hub, "_serving", SimpleNamespace(submit=lambda *call: queued.append(call) or Future()))
        patch.setattr(nats, "time", SimpleNamespace(monotonic_ns=lambda: 20_000_000_000))
        hub.serve("exits.rig.m1", "exits", held)
        exit_callback = hub._nc.subscribe.await_args.kwargs["cb"]
        hub.serve("slots.rig.m1", "slots", slot, wait_ms=10000)
        slot_callback = hub._nc.subscribe.await_args.kwargs["cb"]
        message = SimpleNamespace(subject="exits.rig.m1", data=b"exit", reply="r", respond=AsyncMock())
        asyncio.run(exit_callback(message))
        answer_exit, exit_message, received = queued.pop()
        assert received == 20_000_000_000
        thread = threading.Thread(target=answer_exit, args=(exit_message, received))
        thread.start()
        try:
            assert entered.wait(5)
            message = SimpleNamespace(subject="slots.rig.m1", data=b"slot", reply="r", respond=AsyncMock())
            asyncio.run(slot_callback(message))
            answer_slot, slot_message, received = queued.pop()
            assert received == 20_000_000_000
            answer_slot(slot_message, 19_250_000_000)
            slot_message.respond.assert_awaited_once_with(b"slot")
        finally:
            release.set()
            thread.join(5)
        assert not thread.is_alive()
        failed = SimpleNamespace(subject="slots.rig.m1", data=b"fail", reply="r", respond=AsyncMock())
        answer_slot(failed, 19_998_000_000)
        failed.respond.assert_not_awaited()
        expired = SimpleNamespace(subject="slots.rig.m1", data=b"expired", reply="r", respond=AsyncMock())
        answer_slot(expired, 10_000_000_000)
        expired.respond.assert_not_awaited()
        answer_slot(slot_message, 19_999_000_000)
    assert handled == [b"slot", b"fail", b"slot"]
    records = [line for line in capsys.readouterr().err.splitlines() if line.startswith("bus: serve ")]
    assert records == [
        "bus: serve subject=exits.rig.m1 waited_ms=0 running=1 workers=8",
        "bus: serve subject=slots.rig.m1 waited_ms=750 running=2 workers=8",
        "bus: serve subject=slots.rig.m1 waited_ms=2 running=1 workers=8",
        "bus: serve subject=slots.rig.m1 waited_ms=10000 running=1 workers=8",
        "bus: serve subject=slots.rig.m1 waited_ms=1 running=1 workers=8",
    ]


def test_a_scoped_member_view_refuses_a_request_outside_its_swarm(hub, signer):
    client = member(signer)
    try:
        with pytest.raises(ValueError) as caught:
            client.for_swarm("rig").request("swarm.other.slots", b"{}", 500)
        assert str(caught.value) == "a scoped bus cannot request outside swarm 'rig'"
    finally:
        client.close()


def test_nats_requests_wait_their_timeout_and_reach_one_replica_of_a_queue_group(hub):
    import time

    calls = []

    def slow(subject, data):
        calls.append(subject)
        time.sleep(1)
        return data

    hub.serve("swarm.rig.slow", "replicas", slow)
    hub.serve("swarm.rig.slow", "replicas", slow)
    assert hub.request("swarm.rig.slow", b"echo", 5000) == b"echo"
    assert hub.request("swarm.rig.slow", b"again", 5000) == b"again"
    assert calls == ["swarm.rig.slow", "swarm.rig.slow"]


@pytest.mark.feature("bus-request-error-text")
@pytest.mark.parametrize(
    ("error", "text"),
    [
        (nats_errors.TimeoutError, "^request to 'swarm.rig.silent' timed out after 300 ms$"),
        (nats_errors.NoRespondersError, "^no responders for 'swarm.rig.silent'$"),
    ],
    ids=["late answer", "missing responder"],
)
def test_a_nats_request_passes_its_timeout_and_tells_a_late_answer_from_a_missing_responder(
    error: type[nats_errors.Error], text: str
) -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    bus = object.__new__(nats.NatsBus)
    silent = AsyncMock(side_effect=error)
    bus._loop = SimpleNamespace(run=asyncio.run)
    bus._nc = SimpleNamespace(request=silent, max_payload=1048576)
    with pytest.raises(TimeoutError, match=text):
        bus.request("swarm.rig.silent", b"", 300)
    silent.assert_awaited_once_with("swarm.rig.silent", b"", timeout=0.3)


def test_scoped_members_open_no_root_state_including_the_hub_owned_account_buckets(hub, signer):
    from scripts.hub import slots

    first = member(signer, "rig")
    try:
        for bucket in (
            "spoke-work",
            "spoke-pending",
            "hive-presence",
            "hive-executions",
            "execution-starts",
            *slots.BUCKETS,
            "unlisted",
        ):
            with pytest.raises(PermissionError) as caught:
                first.state(bucket)
            assert str(caught.value) == "select a swarm before opening scoped state"
    finally:
        first.close()


def test_hive_heartbeat_keeps_beating_on_a_fresh_bus_until_the_hub_serves_account_slots(
    hub, signer, monkeypatch, capsys
):
    from scripts.hive import account_slots, daemon
    from scripts.hub import slots
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    report = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    hosted = {"executions": {}, "names": []}
    client, beats = member(signer), []

    def publish(hive, beat_report, beat_hosted):
        ask = account_slots.asker(client.for_swarm("rig"), "rig", hive, 500)
        account_slots.Remote(ask, hive, lambda: beat_report).heartbeat(beat_report, beat_hosted["executions"])
        beats.append(hive)

    monkeypatch.setattr(daemon, "observe", lambda **kwargs: report)
    monkeypatch.setattr(daemon, "execution_report", lambda *args: hosted)
    monkeypatch.setattr(account_slots, "publish", publish)
    try:
        daemon.beat(redis, "m1")
        assert "account slot heartbeat failed (TimeoutError" in capsys.readouterr().err
        assert beats == []
        slots.serve(hub, clock=lambda: 1000)
        daemon.beat(redis, "m1")
        assert beats == ["m1"]
        assert "account slot heartbeat failed" not in capsys.readouterr().err
    finally:
        client.close()
