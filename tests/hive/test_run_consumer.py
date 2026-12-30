from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

REPOSITORY = "github.com/owner/project"
WORKFLOW = (
    "workflow:\n"
    "  name: project-only\n"
    "  intent: Build it.\n"
    "  head: build\n"
    "  exit: build.pass\n"
    "stages:\n"
    "  build:\n"
    "    profile: engineer\n"
    "    next:\n"
    "      pass: exit\n"
)


class Start:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str, str, str, str]] = []

    def __call__(self, name: str, case: str, project: str, delivery_id: str, owner: str, *, hive: str = "") -> bool:
        self.calls.append((name, case, Path(case).read_text(), project, delivery_id, owner, hive))
        return True


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any, Start, Path]:
    from hooks import config
    from scripts.hive import run_consumer, run_orders
    from scripts.workflows import loader
    from tests.store_double import StoreDouble

    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "home")
    monkeypatch.setattr(loader.profile_chain, "read_state", lambda: {})
    root = tmp_path / "dev"
    project = root / "project"
    (project / ".git").mkdir(parents=True)
    (project / ".git" / "config").write_text('[remote "origin"]\n\turl = git@github.com:owner/project.git\n')
    (project / loader.PROJECT_WORKFLOWS).mkdir(parents=True)
    (project / loader.PROJECT_WORKFLOWS / "project-only.yaml").write_text(WORKFLOW)
    monkeypatch.setenv("HIVE_REPO_ROOT", str(root))
    monkeypatch.setattr(run_consumer.time, "time", lambda: 1000.0)
    start = Start()
    monkeypatch.setattr(run_consumer.scheduled, "start", start)
    redis = StoreDouble()
    return redis, run_consumer, run_orders, start, project


def order(run_orders: Any, **fields: Any) -> Any:
    chosen = {
        "run_id": "run-1",
        "workflow": "project-only",
        "case": "case text",
        "repository": REPOSITORY,
        "owner": "owner@fixture",
        "needs": ("build",),
        "hive": "host",
        "expires_at": 2_000_000,
        **fields,
    }
    return run_orders.RunOrder(**chosen)


@pytest.mark.feature("hive-headless-run-consumer")
def test_a_run_order_starts_one_detached_run_in_the_project_checkout(setup: tuple[Any, ...]) -> None:
    from scripts.hive.orders import Ack

    redis, run_consumer, run_orders, start, project = setup
    store = run_orders.RunOrders(redis)
    sent = order(run_orders)
    store.send("host", sent)
    assert run_consumer.RunConsumer(redis, "host").poll() == 1
    [(name, case, text, folder, run_id, owner, hive)] = start.calls
    assert (name, text, folder, run_id, owner, hive) == (
        "project-only",
        "case text",
        str(project),
        "run-1",
        "owner@fixture",
        "host",
    )
    assert Path(case) == run_consumer.case_file("run-1")
    assert store.ack(sent) == Ack("done", {"host_id": "host"})
    assert redis.hget(store.receipt(sent), "started") == "1000000"
    assert redis.xlen(store.stream("host")) == 0


@pytest.mark.feature("hive-headless-run-consumer")
def test_a_poll_starts_one_batch_of_run_orders(setup: tuple[Any, ...]) -> None:
    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    for index in range(run_consumer.BATCH + 1):
        store.send("host", order(run_orders, run_id=f"run-{index}"))
    assert run_consumer.RunConsumer(redis, "host").poll() == run_consumer.BATCH
    assert len(start.calls) == run_consumer.BATCH
    assert redis.xlen(store.stream("host")) == 1


@pytest.mark.feature("hive-headless-run-consumer")
def test_a_run_order_is_claimed_once_by_its_receipt(setup: tuple[Any, ...]) -> None:
    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    sent = order(run_orders)
    store.send("host", sent)
    redis.hset(store.receipt(sent), "started", "1")
    assert run_consumer.RunConsumer(redis, "host").poll() == 1
    assert start.calls == []
    assert store.ack(sent) is None
    assert redis.xlen(store.stream("host")) == 1
    redis.hdel(store.receipt(sent), "started")
    run_consumer.RunConsumer(redis, "host").poll()
    redis.xadd(store.stream("host"), {"order": sent.encode()})
    run_consumer.RunConsumer(redis, "host").poll()
    assert len(start.calls) == 1
    assert redis.xlen(store.stream("host")) == 0


@pytest.mark.parametrize(
    ("fields", "failure"),
    [
        ({"expires_at": 1_000_000}, "expired"),
        ({"repository": "github.com/owner/missing"}, "unknown_repository"),
        ({"workflow": "absent"}, "missing_workflow"),
    ],
)
@pytest.mark.feature("hive-headless-run-consumer")
def test_a_run_order_that_cannot_start_acks_failed_with_its_reason(
    setup: tuple[Any, ...], fields: dict[str, Any], failure: str
) -> None:
    from scripts.hive.orders import Ack

    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    sent = order(run_orders, **fields)
    store.send("host", sent)
    run_consumer.RunConsumer(redis, "host").poll()
    assert start.calls == []
    assert store.ack(sent) == Ack("failed", {}, failure)
    assert redis.xlen(store.stream("host")) == 0


@pytest.mark.feature("hive-headless-run-consumer")
def test_a_claimed_run_order_past_its_expiry_acks_expired(setup: tuple[Any, ...]) -> None:
    from scripts.hive.orders import Ack

    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    sent = order(run_orders, expires_at=1_000_000)
    store.send("host", sent)
    redis.hset(store.receipt(sent), "started", "1")
    run_consumer.RunConsumer(redis, "host").poll()
    assert start.calls == []
    assert store.ack(sent) == Ack("failed", {}, "expired")


@pytest.mark.feature("hive-headless-run-consumer")
def test_a_run_order_whose_start_fails_acks_start_failed(
    setup: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.orders import Ack

    redis, run_consumer, run_orders, _, _ = setup

    def broken(name: str, case: str, project: str, delivery_id: str, owner: str, *, hive: str = "") -> bool:
        raise OSError("spawn failed")

    monkeypatch.setattr(run_consumer.scheduled, "start", broken)
    store = run_orders.RunOrders(redis)
    sent = order(run_orders)
    store.send("host", sent)
    assert run_consumer.RunConsumer(redis, "host").poll() == 1
    assert store.ack(sent) == Ack("failed", {}, "start_failed")
    assert redis.xlen(store.stream("host")) == 0


@pytest.mark.parametrize(
    ("raw", "failure"),
    [
        ("not json", "invalid_order"),
        ('{"run_id": "run-1"}', "invalid_order"),
        ('"x"', "invalid_order"),
        ("null", "invalid_order"),
    ],
)
@pytest.mark.feature("hive-headless-run-consumer")
def test_an_unreadable_run_order_is_dropped_as_invalid(
    setup: tuple[Any, ...], raw: str, failure: str, capsys: pytest.CaptureFixture[str]
) -> None:
    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    item = redis.xadd(store.stream("host"), {"order": raw})
    run_consumer.RunConsumer(redis, "host").poll()
    assert start.calls == []
    assert capsys.readouterr().err == f"hive host dropped run order {item}: {failure}\n"
    assert not redis.exists(f"{store.stream('host')}:acks")
    assert redis.xlen(store.stream("host")) == 0


@pytest.mark.feature("hive-headless-run-consumer")
def test_a_run_order_naming_an_unsafe_run_id_is_dropped_as_invalid(
    setup: tuple[Any, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    item = redis.xadd(store.stream("host"), {"order": order(run_orders, run_id="../escape").encode()})
    run_consumer.RunConsumer(redis, "host").poll()
    assert start.calls == []
    assert capsys.readouterr().err == f"hive host dropped run order {item}: invalid_order\n"


@pytest.mark.feature("hive-headless-run-consumer")
def test_a_run_order_for_another_hive_starts_nothing(
    setup: tuple[Any, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    item = redis.xadd(store.stream("host"), {"order": order(run_orders, hive="other").encode()})
    run_consumer.RunConsumer(redis, "host").poll()
    assert start.calls == []
    assert capsys.readouterr().err == f"hive host dropped run order {item}: identity\n"
    assert redis.xlen(store.stream("host")) == 0


@pytest.mark.feature("hive-run-order-identity-refusal")
@pytest.mark.parametrize("finished", [False, True])
def test_a_foreign_order_has_a_sender_readable_identity_refusal_without_changing_its_receipt(
    setup: tuple[Any, ...], finished: bool
) -> None:
    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    foreign = order(run_orders, hive="other")
    intended = store.send("other", foreign)
    if finished:
        store.finish("other", intended, foreign, run_consumer.Ack(run_consumer.DONE, {"host_id": "other"}))
    before = redis.hgetall(store.receipt(foreign))
    item = redis.xadd(store.stream("host"), {"order": foreign.encode()})
    run_consumer.RunConsumer(redis, "host").poll()
    ack = store.refusal("host", item)
    assert ack is not None
    assert (ack.status, ack.failure) == (run_consumer.FAILED, run_consumer.IDENTITY)
    assert start.calls == []
    assert redis.xlen(store.stream("host")) == 0
    assert redis.hgetall(store.receipt(foreign)) == before
    assert store.refusal("other", item) is None


@pytest.mark.feature("hive-run-order-identity-refusal")
def test_an_identity_refusal_keeps_its_first_ack_and_expires(setup: tuple[Any, ...]) -> None:
    redis, run_consumer, run_orders, _, _ = setup
    store = run_orders.RunOrders(redis)
    assert store.refusal("host", "1-0") is None
    store.refuse("host", "1-0", run_consumer.IDENTITY)
    store.refuse("host", "1-0", run_consumer.INVALID)
    ack = store.refusal("host", "1-0")
    assert ack is not None
    assert (ack.status, ack.failure) == (run_consumer.FAILED, run_consumer.IDENTITY)
    assert 0 < redis.ttl(f"{store.stream('host')}:refusal:1-0") <= run_orders.RECEIPT_SECONDS


@pytest.mark.feature("hive-run-order-identity-refusal")
def test_a_failed_refusal_write_leaves_the_order_for_retry(
    setup: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    item = redis.xadd(store.stream("host"), {"order": order(run_orders, hive="other").encode()})

    def unavailable(*_args: Any) -> None:
        raise OSError("store unavailable")

    monkeypatch.setattr(run_orders.RunOrders, "refuse", unavailable)
    with pytest.raises(OSError, match="store unavailable"):
        run_consumer.RunConsumer(redis, "host").poll()
    assert start.calls == []
    assert redis.xrange(store.stream("host"))[0][0] == item


@pytest.mark.parametrize(("fenced", "draining", "polled"), [(False, False, 1), (True, False, 0), (False, True, 0)])
@pytest.mark.feature("hive-headless-run-consumer")
def test_a_daemon_beat_polls_run_orders_only_on_a_hive_neither_fenced_nor_draining(
    setup: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch, fenced: bool, draining: bool, polled: int
) -> None:
    from scripts.hive import daemon, registry

    redis, run_consumer, _, _, _ = setup
    polls: list[str] = []
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    monkeypatch.setattr(daemon, "fence", lambda redis, local_id, runtime: fenced)
    monkeypatch.setattr(registry, "member_draining", lambda client, hive_id, member: draining)
    monkeypatch.setattr(run_consumer.RunConsumer, "poll", lambda self: polls.append(self.hive) or 0)
    registry.update(redis, "machine", ["name=hive-ab23"])
    daemon.beat(redis, "machine")
    assert polls == ["machine"] * polled


@pytest.mark.feature("hive-run-order-receipt-outlives-order")
def test_a_run_order_outliving_its_receipt_starts_once_after_a_crash_before_its_ack(
    setup: tuple[Any, Any, Any, Start, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.orders import RECEIPT_SECONDS

    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    sent = order(run_orders, expires_at=1_000_000 + 2 * RECEIPT_SECONDS * 1000)
    store.send("host", sent)
    clock = [1000.0]
    monkeypatch.setattr(run_consumer.time, "time", lambda: clock[0])
    finish = run_orders.RunOrders.finish
    crashes = [RuntimeError("crash before the ack")]

    def crashing(self: Any, hive: str, item: str, chosen: Any, ack: Any) -> None:
        if crashes:
            raise crashes.pop()
        finish(self, hive, item, chosen, ack)

    monkeypatch.setattr(run_orders.RunOrders, "finish", crashing)
    with pytest.raises(RuntimeError):
        run_consumer.RunConsumer(redis, "host").poll()
    assert len(start.calls) == 1
    left = redis.pttl(store.receipt(sent))
    lifetime = sent.expires_at - 1_000_000 + RECEIPT_SECONDS * 1000
    assert lifetime - 1000 < left <= lifetime
    clock[0] += RECEIPT_SECONDS + 1
    assert clock[0] * 1000 < sent.expires_at
    if left < (RECEIPT_SECONDS + 1) * 1000:
        redis.delete(store.receipt(sent))
    run_consumer.RunConsumer(redis, "host").poll()
    assert len(start.calls) == 1
    assert redis.xlen(store.stream("host")) == 1


@pytest.mark.feature("hive-run-order-receipt-outlives-order")
def test_a_run_order_claimed_past_its_expiry_keeps_its_receipt_one_receipt_lifetime(
    setup: tuple[Any, Any, Any, Start, Path],
) -> None:
    from scripts.hive.orders import RECEIPT_SECONDS, Ack

    redis, run_consumer, run_orders, start, _ = setup
    store = run_orders.RunOrders(redis)
    sent = order(run_orders, expires_at=500_000)
    store.send("host", sent)
    redis.persist(store.receipt(sent))
    run_consumer.RunConsumer(redis, "host").poll()
    assert start.calls == []
    assert store.ack(sent) == Ack("failed", {}, "expired")
    assert RECEIPT_SECONDS * 1000 - 1000 < redis.pttl(store.receipt(sent)) <= RECEIPT_SECONDS * 1000
