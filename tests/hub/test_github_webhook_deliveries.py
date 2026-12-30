import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from typing import Any, cast

import pytest

from scripts.ci_lab.head_notice import signature
from scripts.events import memory, nats
from scripts.events.bus import Bus, StateConflict
from scripts.events.config import BusConfig
from scripts.hub import github_webhooks
from scripts.hub.webhook_deliveries import KEYS, MAX_AGE_S, MAX_RECORDS, OTHERS, RUNS, DeliveryLog, key
from tests.events.test_nats import url as url
from tests.hub.test_github_webhooks import request

pytestmark = pytest.mark.unit
SECRET = b"test-webhook-secret"
HEAD = "a" * 40
BODY = json.dumps({"repository": {"full_name": "o/r"}, "after": HEAD, "private": "do not retain"}).encode()


def headers(delivery: str) -> dict[str, str]:
    return {
        "X-GitHub-Delivery": delivery,
        "X-GitHub-Event": "push",
        "X-Hub-Signature-256": signature(SECRET, BODY),
    }


def deliver(bus: Bus, delivery: str, now: float = 100.0) -> list[Any]:
    audit = DeliveryLog(bus, clock=lambda: now)
    ingress = github_webhooks.Ingress(github_webhooks.LazyPulls(bus), SECRET)
    cls = github_webhooks.handler(ingress, audit)
    return request(ingress, body=BODY, headers=headers(delivery), cls=cls)


def unavailable(bucket: str, fleet: bool = False) -> Any:
    raise ConnectionError("store unavailable")


@pytest.mark.feature("github-webhook-delivery-audit")
def test_answer_and_time_survive_receiver_restart(url: str) -> None:
    provisioner = nats.open_bus(BusConfig(url=url))
    provisioner.state("hub-github")
    provisioner.close()
    receiver = cast(Bus, nats.open_bus(BusConfig(url=url, provision=False)))
    try:
        assert ("status", 200) in deliver(receiver, "before-restart")
    finally:
        receiver.close()
    restarted = cast(Bus, nats.open_bus(BusConfig(url=url, provision=False)))
    try:
        audit = DeliveryLog(restarted, clock=lambda: 101.0)
        assert audit.find("before-restart") == {
            "delivery": "before-restart",
            "event": "push",
            "repository": "o/r",
            "head": HEAD,
            "answer": 200,
            "time": 100.0,
        }
        raw = restarted.state("hub-github").get(key(OTHERS, "before-restart"))
        assert raw is not None
        assert b"do not retain" not in raw.value
        assert b"signature" not in raw.value
        assert b"payload" not in raw.value
    finally:
        restarted.close()


@pytest.mark.parametrize(("group", "event"), [(OTHERS, "push"), (RUNS, "check_run")])
@pytest.mark.feature("github-webhook-delivery-audit")
def test_records_expire_and_the_collection_is_bounded(group: str, event: str) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    now = [100.0]
    audit = DeliveryLog(bus, clock=lambda: now[0])

    def answered(delivery: str) -> None:
        audit.record({**headers(delivery), "X-GitHub-Event": event}, BODY, 200)

    answered("old")
    now[0] += MAX_AGE_S
    assert audit.find("old") is None
    place = key(group, "0")
    together = [name for name in map(str, range(KEYS[group] * MAX_RECORDS * 4)) if key(group, name) == place]
    first, *rest = together[: MAX_RECORDS + 1]
    assert len(rest) == MAX_RECORDS
    answered(first)
    assert audit.find(first) is not None
    for name in rest:
        answered(name)
    assert audit.find(first) is None
    assert all(audit.find(name) is not None for name in rest)
    raw = bus.state("hub-github").get(place)
    assert raw is not None
    assert len(json.loads(raw.value)) == MAX_RECORDS
    assert {key(group, name) for name in map(str, range(KEYS[group] * 20))} == {
        f"delivery-answers-{group}-{number}" for number in range(KEYS[group])
    }
    bus.close()


@pytest.mark.parametrize("answer,body", [(401, BODY), (400, b"not json"), (503, BODY)])
@pytest.mark.feature("github-webhook-delivery-audit")
def test_rejected_answers_retain_only_safe_metadata(answer: int, body: bytes) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    audit = DeliveryLog(bus, clock=lambda: 100.0)
    audit.record(headers("rejected"), body, answer)
    found = audit.find("rejected")
    assert found is not None
    assert found["answer"] == answer
    assert found["time"] == 100.0
    assert set(found) == {"delivery", "event", "repository", "head", "answer", "time"}
    bus.close()


@pytest.mark.parametrize(
    ("path", "changed", "length", "answer"),
    [
        ("/github", {"X-Hub-Signature-256": ""}, None, 401),
        ("/github", {"X-Hub-Signature-256": signature(b"another secret", BODY)}, None, 401),
        ("/other", {}, None, 404),
        (github_webhooks.NOTICE_PATH, {}, None, 404),
        ("/github", {}, "", 411),
        ("/github", {}, str(github_webhooks.MAX_BODY + 1), 413),
    ],
    ids=["unsigned", "wrong secret", "wrong path", "no lab", "no length", "too long"],
)
@pytest.mark.parametrize("down", [False, True], ids=["store up", "store down"])
@pytest.mark.feature("github-webhook-delivery-audit")
def test_a_request_without_a_verified_signature_is_answered_and_stores_nothing(
    path: str, changed: dict[str, str], length: str | None, answer: int, down: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    assert ("status", 200) in deliver(bus, "authentic")
    places = [key(group, name) for group in KEYS for name in ("authentic", "stranger")]
    before = bus.state("hub-github").get_many(places)
    assert [entry is not None for entry in before] == [place == key(OTHERS, "authentic") for place in places]
    ingress = github_webhooks.Ingress(github_webhooks.LazyPulls(bus), SECRET)
    cls = github_webhooks.handler(ingress, DeliveryLog(bus, clock=lambda: 100.0))
    with monkeypatch.context() as patched:
        if down:
            patched.setattr(bus, "state", unavailable)
        sent = request(ingress, path, BODY, length, cls, {**headers("stranger"), **changed})
    assert sent[0] == ("status", answer)
    assert bus.state("hub-github").get_many(places) == before
    bus.close()


@pytest.mark.parametrize("respelled", [str.title, str.lower], ids=["go proxy", "http 2 proxy"])
@pytest.mark.feature("github-webhook-delivery-audit")
def test_an_answer_is_kept_when_a_proxy_respells_the_header_names(respelled: Callable[[str], str]) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    audit = DeliveryLog(bus, clock=lambda: 100.0)
    ingress = github_webhooks.Ingress(github_webhooks.LazyPulls(bus), SECRET)
    received = Message()
    for name, value in headers("proxied").items():
        received[respelled(name)] = value
    sent = request(ingress, body=BODY, cls=github_webhooks.handler(ingress, audit), headers=received)
    assert sent[0] == ("status", 200)
    found = audit.find("proxied")
    assert found is not None
    assert (found["event"], found["answer"], found["time"]) == ("push", 200, 100.0)
    bus.close()


@pytest.mark.feature("github-webhook-delivery-audit")
def test_compare_and_swap_retries_without_losing_another_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    store = bus.state("hub-github")
    audit = DeliveryLog(bus, clock=lambda: 100.0)
    create = store.create

    def raced(key: str, value: bytes) -> int:
        monkeypatch.setattr(store, "create", create)
        audit.record(headers("other"), BODY, 200)
        raise StateConflict("another receiver won")

    monkeypatch.setattr(store, "create", raced)
    audit.record(headers("first"), BODY, 200)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda number: audit.record(headers(str(number)), BODY, 200), range(8)))
    assert all(audit.find(name) is not None for name in ["other", "first", *map(str, range(8))])
    bus.close()


@pytest.mark.feature("github-webhook-delivery-audit")
def test_a_store_outage_leaves_the_answer_as_it_was(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    with monkeypatch.context() as patched:
        patched.setattr(bus, "state", unavailable)
        assert ("status", 200) in deliver(bus, "not-kept")
    assert "could not retain delivery answer" in capsys.readouterr().err
    assert DeliveryLog(bus, clock=lambda: 100.0).find("not-kept") is None
    bus.close()


@pytest.mark.feature("github-webhook-delivery-audit")
def test_a_flood_of_check_runs_pushes_no_other_answer_out_and_each_write_stays_small(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    store = bus.state("hub-github")
    written: list[int] = []
    for name in ("create", "update"):
        write = getattr(store, name)

        def measured(key: str, value: bytes, *revision: int, write: Callable[..., int] = write) -> int:
            written.append(len(value))
            return write(key, value, *revision)

        monkeypatch.setattr(store, name, measured)
    audit = DeliveryLog(bus, clock=lambda: 100.0)
    audit.record(headers("push"), BODY, 200)
    for number in range(1100):
        audit.record({**headers(f"run-{number}"), "X-GitHub-Event": "check_run"}, BODY, 200)
    assert audit.find("push") is not None
    assert audit.find("run-1099") is not None
    assert max(written) < 4096
    bus.close()


@pytest.mark.feature("github-webhook-delivery-audit")
def test_delivery_lookup_does_not_start_a_receiver(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    DeliveryLog(bus).record(headers("lookup"), BODY, 200)
    monkeypatch.setattr(github_webhooks, "open_bus", lambda config: bus)
    monkeypatch.delenv(github_webhooks.SECRET_ENV, raising=False)

    def listening(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("lookup must not listen")

    monkeypatch.setattr(github_webhooks, "ThreadingHTTPServer", listening)
    assert github_webhooks.main(["--delivery", "lookup"]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["delivery"] == "lookup"
    assert record["answer"] == 200
    assert isinstance(record["time"], float)
