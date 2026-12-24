import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import capacity, cli, commands, lease, quota_refresh, timer
from scripts.swarm.store import PREFIX, RedisStore, SwarmConfig, SwarmError


@pytest.fixture
def store():
    import fakeredis

    saved = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    saved.create(SwarmConfig("sw", ".", 0, 0, state="paused"))
    return saved


SIX = [
    ("claude", "alpha-one"),
    ("claude", "beta"),
    ("claude", "gamma"),
    ("claude", "delta"),
    ("claude", "epsilon"),
    ("codex", "zeta"),
]


def six_accounts(observed_at: float, week_left: float) -> list[capacity.Account]:
    """The six accounts of one capacity reading taken at ``observed_at``."""
    return [
        capacity.Account(harness, name, "OPEN", 1, None, week_left, 4, observed_at=observed_at) for harness, name in SIX
    ]


def decide(store: RedisStore, rows: list[capacity.Account], at: int | None = None) -> None:
    """Store ``rows`` as the capacity decision the last tick took, in a pass that started ``at`` when given."""
    client: Any = store.redis
    decision = {"accounts": [capacity.record(row) for row in rows]} | ({} if at is None else {"observed_at": at})
    client.set(store.key("sw", "quota-capacity"), json.dumps(decision))


NOW = 1000.0


def decided(week_left: float) -> list[capacity.Account]:
    """The six accounts as a hosted pass decides them: closed, and with no reading time."""
    return [capacity.Account(harness, name, "CLOSED", 1, None, week_left, 0) for harness, name in SIX]


def report_hive(store: RedisStore, used: int, observed_at: float) -> None:
    """Report every account's quota from one live hive, under the names a hive gives them."""
    from scripts.hive import registry

    client: Any = store.redis
    names = [(harness, name.replace("-", "_")) for harness, name in SIX]
    slots = [{"harness": harness, "account": name, "kind": "subscription"} for harness, name in names]
    quota = {
        "five_hour": {"used": used, "resets_at": NOW + 3600},
        "seven_day": {"used": used, "resets_at": NOW + 86400},
        "observed_at": observed_at,
    }
    registry.update(client, "remote", ["max-agents=8"])
    registry.beat(client, "remote", {"heartbeat_at": int(NOW * 1000), "slots": slots})
    client.set(f"{registry.key('remote')}:sessions", json.dumps({}), ex=45)
    client.set(
        f"{registry.key('remote')}:quota",
        json.dumps({f"{harness}:{name}": quota for harness, name in names}),
        ex=45,
    )


@pytest.fixture
def empty_pod(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[capacity.Account]]:
    """A process with no quota cache of its own; rows put under ``local`` become its own readings."""
    from scripts import claude_quota_balancer
    from scripts.routing import reservation

    own: dict[str, list[capacity.Account]] = {"local": []}
    monkeypatch.setattr(claude_quota_balancer, "cached_observations", lambda **kwargs: [])
    monkeypatch.setattr(reservation, "slot_gates", lambda harnesses, environ: [])
    monkeypatch.setattr(capacity, "_claude", lambda environ, now, refresh: own["local"])
    monkeypatch.setattr(capacity, "_codex", lambda environ, now, refresh: [])
    return own


def answered(store: RedisStore) -> list[tuple[str, float]]:
    """The account and week left of every row the stored answer page lists."""
    client: Any = store.redis
    page: dict[str, Any] = json.loads(client.get(quota_refresh.page_key(store, "sw")))
    return [(row["account"], row["seven_day_left"]) for row in page["rows"]]


def fake_quota(monkeypatch: pytest.MonkeyPatch, error: str = "") -> Mock:
    """Fake the refresh command, which answers ``error``, and return the faked account reader, which reads 40 left."""
    from scripts import agents_quota
    from scripts.swarm import command_runner

    monkeypatch.setattr(agents_quota, "refresh_page_quota", lambda probe: probe())
    monkeypatch.setattr(command_runner, "run", Mock(return_value=error))
    reader = Mock(return_value=six_accounts(200.0, 40.0))
    monkeypatch.setattr(capacity, "accounts", reader)
    return reader


@pytest.fixture
def quota_probe(monkeypatch: pytest.MonkeyPatch) -> Mock:
    return fake_quota(monkeypatch)


def prober_round(store: RedisStore) -> list[str]:
    from scripts.swarm import command_runner

    return quota_refresh.answer_all(store, lambda slug, row: command_runner.execute(store, slug, row))


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
def test_the_prober_stores_the_answer_of_the_quota_request_it_takes(store: RedisStore, quota_probe: Mock) -> None:
    decide(store, six_accounts(100.0, 60.0))
    quota_refresh.request(store, "sw")
    assert prober_round(store) == ["sw: control quota acknowledged"]
    assert answered(store) == [(name.replace("-", "_"), 40.0) for _, name in SIX]
    client: Any = store.redis
    assert quota_refresh.page_key(store, "sw") == f"{PREFIX}:sw:quota-page"
    assert 299 <= client.ttl(quota_refresh.page_key(store, "sw")) <= 300
    assert quota_probe.call_args.kwargs == {"refresh": False}


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
@pytest.mark.parametrize(
    "read", [[], six_accounts(200.0, 40.0)[5:], six_accounts(100.0, 40.0), six_accounts(99.0, 40.0)]
)
def test_an_answer_lists_every_decided_account_and_takes_only_newer_readings(
    store: RedisStore, quota_probe: Mock, read: list[capacity.Account]
) -> None:
    """A service that reads no account, one account or nothing newer never shrinks or ages the answer."""
    quota_probe.return_value = read
    decide(store, six_accounts(100.0, 60.0))
    quota_refresh.request(store, "sw")
    prober_round(store)
    newer = {row.name for row in read if row.observed_at == 200.0}
    assert answered(store) == [(name.replace("-", "_"), 40.0 if name in newer else 60.0) for _, name in SIX]


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
def test_a_decided_account_with_no_reading_time_takes_the_first_one(store: RedisStore, quota_probe: Mock) -> None:
    unread = [capacity.Account("claude", "beta", "UNKNOWN", 1, None, None)]
    decide(store, unread)
    quota_refresh.store_page(store, "sw", 300.0)
    assert answered(store) == [("beta", 40.0)]
    quota_probe.return_value = unread
    decide(store, [capacity.Account("claude", "beta", "OPEN", 1, None, 60.0)])
    quota_refresh.store_page(store, "sw", 300.0)
    assert answered(store) == [("beta", 60.0)]
    assert quota_probe.call_args.args[1] == 300.0


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
@pytest.mark.parametrize("spelling", ["-", "_"])
def test_a_press_in_a_process_with_no_cache_takes_the_hive_reports_of_the_store(
    store: RedisStore, empty_pod: dict[str, list[capacity.Account]], spelling: str
) -> None:
    """The figures are the reading's; the state, cap and sessions stay the decision's."""
    decide(store, [replace(row, name=row.name.replace("-", spelling)) for row in decided(60.0)])
    report_hive(store, 70, NOW - 5)
    quota_refresh.store_page(store, "sw", NOW)
    assert answered(store) == [(name.replace("-", "_"), 30.0) for _, name in SIX]
    client: Any = store.redis
    page: dict[str, Any] = json.loads(client.get(quota_refresh.page_key(store, "sw")))
    assert page["probed_at"] == NOW - 5
    assert {(row["state"], row["cap"], row["sessions"]) for row in page["rows"]} == {("CLOSED", 0, 1)}
    assert {row["seven_day_resets_at"] for row in page["rows"]} == {NOW + 86400}


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
@pytest.mark.parametrize(("local_at", "left"), [(NOW - 1, 25.0), (NOW - 9, 30.0)])
def test_a_press_takes_the_newest_of_the_hive_reading_and_its_own(
    store: RedisStore, empty_pod: dict[str, list[capacity.Account]], local_at: float, left: float
) -> None:
    decide(store, decided(60.0))
    report_hive(store, 70, NOW - 5)
    empty_pod["local"] = [capacity.Account("claude", "alpha_one", "OPEN", 1, None, 25.0, observed_at=local_at)]
    quota_refresh.store_page(store, "sw", NOW)
    assert answered(store) == [("alpha_one", left)] + [(name, 30.0) for _, name in SIX[1:]]


def publish_table(store: RedisStore, week_left: float, at: int) -> None:
    """Decide and publish the six accounts as a hosted pass started ``at`` does."""
    from scripts.swarm import quota_view

    decide(store, decided(week_left), at)
    quota = quota_view.legacy_page(capacity.read(store, "sw"))
    commands.publish(store, "sw", {"agents": [], "tasks": {}, "quota": quota}, {})


def shown(store: RedisStore) -> set[float]:
    """The week left the ledger page shows over its six rows."""
    rows = commands.view(store, "sw")["quota"]["rows"]
    assert len(rows) == 6
    return {row["seven_day_left"] for row in rows}


@pytest.mark.feature("quota-refresh-newest-table-wins")
@pytest.mark.parametrize("read", [False, True])
def test_a_table_built_after_a_press_replaces_the_answer_at_once(
    store: RedisStore, empty_pod: dict[str, list[capacity.Account]], read: bool
) -> None:
    """With and without a reading time on the answer, for as many rows and no reading time on the table."""
    publish_table(store, 60.0, 990_000)
    if read:
        report_hive(store, 70, NOW - 5)
    quota_refresh.store_page(store, "sw", NOW)
    assert shown(store) == {30.0 if read else 60.0}
    publish_table(store, 20.0, 1_010_000)
    assert shown(store) == {20.0}


@pytest.mark.feature("quota-refresh-newest-table-wins")
def test_a_table_built_before_a_press_never_replaces_the_answer(
    store: RedisStore, empty_pod: dict[str, list[capacity.Account]]
) -> None:
    decide(store, decided(60.0), 990_000)
    quota_refresh.store_page(store, "sw", NOW)
    publish_table(store, 20.0, 995_000)
    assert shown(store) == {60.0}


@pytest.mark.feature("quota-refresh-newest-table-wins")
def test_a_press_leaves_the_stored_decision_and_the_stale_notice_alone(
    store: RedisStore, empty_pod: dict[str, list[capacity.Account]]
) -> None:
    from scripts.swarm import quota_notice

    decide(store, decided(60.0), 990_000)
    report_hive(store, 70, NOW - 5)
    before = capacity.read(store, "sw")
    quota_refresh.store_page(store, "sw", NOW)
    after = capacity.read(store, "sw")
    assert after == before
    assert quota_notice.stale(after, 9_000_000) == []


def test_a_quota_request_before_the_first_decision_stores_no_page(store: RedisStore, quota_probe: Mock) -> None:
    quota_refresh.request(store, "sw")
    assert prober_round(store) == ["sw: control quota acknowledged"]
    client: Any = store.redis
    assert client.get(quota_refresh.page_key(store, "sw")) is None
    quota_probe.assert_not_called()


def test_the_wake_channel_and_page_lifetime():
    assert quota_refresh.WAKE == f"{PREFIX}:quota-refresh"
    assert (quota_refresh.COMMAND, quota_refresh.WAIT_S, quota_refresh.PAGE_TTL_S) == ("quota", 30, 300)


def test_a_request_queues_one_quota_row_and_wakes_the_prober_at_once(store):
    pubsub = store.redis.pubsub()
    pubsub.subscribe(quota_refresh.WAKE)
    assert pubsub.get_message(timeout=1)["type"] == "subscribe"
    row = quota_refresh.request(store, "sw")
    assert [(r["id"], r["command"], r["argv"], r["state"]) for r in commands.rows(store, "sw")] == [
        (row["id"], "quota", [], "pending")
    ]
    message = pubsub.get_message(timeout=1)
    assert (message["channel"], message["data"]) == (quota_refresh.WAKE, "sw")


def test_answer_runs_only_the_quota_rows(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commands, "hive_id", lambda: "hive-a")
    commands.submit(store, "sw", "swarm", ["pause"])
    quota_refresh.request(store, "sw")
    ran: list[tuple[str, str]] = []
    actions = quota_refresh.answer(store, "sw", lambda slug, row: ran.append((slug, row["command"])) or "")
    assert actions == ["control quota acknowledged"]
    assert ran == [("sw", "quota")]
    assert [(r["command"], r["state"], r["owner"]) for r in commands.rows(store, "sw")] == [
        ("swarm", "pending", ""),
        ("quota", "acknowledged", "hive-a"),
    ]


def test_a_failed_probe_is_recorded(store: RedisStore) -> None:
    quota_refresh.request(store, "sw")
    assert quota_refresh.answer(store, "sw", lambda slug, row: "probe failed") == ["control quota failed"]
    assert commands.rows(store, "sw")[0]["error"] == "probe failed"


def test_answer_without_a_pending_quota_row_writes_nothing_and_takes_no_lease(store: RedisStore) -> None:
    commands.submit(store, "sw", "swarm", ["pause"])
    assert quota_refresh.answer(store, "sw", lambda slug, row: pytest.fail("ran a row")) == []
    client: Any = store.redis
    assert client.get(quota_refresh.page_key(store, "sw")) is None
    assert client.get(store.key("sw", "control-owner")) is None


def led_elsewhere(store: RedisStore) -> lease.Lease:
    """Record another host as the controller of the swarm and give it the lease."""
    client: Any = store.redis
    client.set(store.key("sw", "controller-host"), "cluster")
    held = lease.acquire(store, "sw", "cluster")
    assert held is not None
    return held


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_a_request_is_answered_while_another_host_holds_the_lease(
    store: RedisStore, quota_probe: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(commands, "hive_id", lambda: "hive-a")
    held = led_elsewhere(store)
    decide(store, six_accounts(100.0, 60.0))
    assert quota_refresh.request(store, "sw")["owner"] == "cluster"
    assert prober_round(store) == ["sw: control quota acknowledged"]
    assert answered(store) == [(name.replace("-", "_"), 40.0) for _, name in SIX]
    assert [(row["state"], row["owner"]) for row in commands.rows(store, "sw")] == [("acknowledged", "hive-a")]
    assert lease.current(store, "sw") == held


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_a_request_is_run_once_whoever_else_reads_the_queue(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commands, "hive_id", lambda: "hive-a")
    led_elsewhere(store)
    request = quota_refresh.request(store, "sw")
    ran: list[str] = []

    def others() -> None:
        assert quota_refresh.answer(store, "sw", execute) == []
        assert commands.consume(store, "sw", "cluster", lambda row: pytest.fail("the pass ran it again")) == []

    def execute(slug: str, row: dict[str, Any]) -> str:
        ran.append(row["id"])
        others()
        return ""

    assert quota_refresh.answer(store, "sw", execute) == ["control quota acknowledged"]
    others()
    assert ran == [request["id"]]
    client: Any = store.redis
    assert client.lrange(store.key("sw", "command-pending"), 0, -1) == []


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_a_refresh_that_raises_fails_its_request_and_the_next_one_still_runs(store: RedisStore) -> None:
    quota_refresh.request(store, "sw")
    quota_refresh.request(store, "sw")
    execute = Mock(side_effect=[ValueError("unreadable account"), ""])
    assert quota_refresh.answer(store, "sw", execute) == ["control quota failed", "control quota acknowledged"]
    assert [row["error"] for row in commands.rows(store, "sw")] == ["unreadable account", ""]


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_every_other_command_still_needs_the_lease(store: RedisStore) -> None:
    held = led_elsewhere(store)
    commands.submit(store, "sw", "swarm", ["pause"])
    assert commands.consume(store, "sw", "hive-a", lambda row: pytest.fail("ran without the lease")) == []
    assert quota_refresh.answer(store, "sw", lambda slug, row: pytest.fail("ran another command")) == []
    assert [(row["state"], row["owner"]) for row in commands.rows(store, "sw")] == [("pending", "cluster")]
    assert commands.consume(store, "sw", held.owner, lambda row: "") == ["control swarm acknowledged"]


def test_the_newer_probe_wins_and_a_missing_side_yields_the_other():
    old, new, bare = {"probed_at": 10}, {"probed_at": 20}, {}
    assert quota_refresh.fresher(old, None) is old
    assert quota_refresh.fresher(None, new) is new
    assert quota_refresh.fresher(None, None) is None
    assert quota_refresh.fresher(old, new) is new
    assert quota_refresh.fresher(new, old) is new
    assert quota_refresh.fresher(new, {"probed_at": 20}) == {"probed_at": 20}
    assert quota_refresh.fresher(new, {"probed_at": 20}) is not new
    assert quota_refresh.fresher(bare, {"probed_at": None}) == {"probed_at": None}
    assert quota_refresh.fresher(new, bare) is new
    assert quota_refresh.fresher({"probed_at": None}, {"probed_at": 1}) == {"probed_at": 1}
    unread, probe = {"probed_at": None}, {"probed_at": None, "rows": ["probe"]}
    assert quota_refresh.fresher(unread, probe) is probe
    assert quota_refresh.fresher({"probed_at": 1}, unread) == {"probed_at": 1}


@pytest.mark.feature("quota-refresh-never-empties-the-page")
def test_an_empty_probe_never_drops_a_published_pages_accounts_on_a_timestamp_tie():
    """A broken probe that observed nothing still reports ``probed_at: None``, the same as a published page no
    account has an observed_at reading for; the tie must not let it empty what the page already shows."""
    published = {"probed_at": None, "rows": [{"account": "a"}, {"account": "b"}, {"account": "c"}]}
    broken = {"probed_at": None, "rows": []}
    assert quota_refresh.fresher(published, broken) is published
    assert quota_refresh.fresher(published, {"probed_at": None, "rows": [{"account": "d"}]}) is published
    fuller = {"probed_at": None, "rows": [{"account": "d"}] * 4}
    assert quota_refresh.fresher(published, fuller) is fuller


@pytest.mark.feature("quota-refresh-never-empties-the-page")
def test_a_page_with_no_rows_never_replaces_one_with_rows_however_new() -> None:
    full = {"built_at": 1, "probed_at": None, "rows": [{"account": "a"}]}
    empty = {"built_at": 2, "probed_at": None, "rows": []}
    assert quota_refresh.fresher(full, empty) is full
    assert quota_refresh.fresher(empty, full) is full


def test_the_status_view_carries_the_newer_of_the_published_and_the_probed_quota(store):
    commands.publish(store, "sw", {"agents": [], "tasks": {}, "quota": {"probed_at": 10, "rows": ["tick"]}}, {})
    assert commands.view(store, "sw")["quota"]["rows"] == ["tick"]
    store.redis.set(quota_refresh.page_key(store, "sw"), json.dumps({"probed_at": 20, "rows": ["probe"]}))
    assert commands.view(store, "sw")["quota"]["rows"] == ["probe"]
    commands.publish(store, "sw", {"agents": [], "tasks": {}, "quota": {"probed_at": 30, "rows": ["later"]}}, {})
    assert commands.view(store, "sw")["quota"]["rows"] == ["later"]


def test_the_status_view_without_any_quota_adds_none(store):
    commands.publish(store, "sw", {"agents": [], "tasks": {}}, {})
    assert "quota" not in commands.view(store, "sw")


def test_a_page_request_reaches_the_status_view_after_one_prober_round(store: RedisStore, quota_probe: Mock) -> None:
    commands.publish(store, "sw", {"agents": [], "tasks": {}, "quota": {"probed_at": 10, "rows": ["tick"]}}, {})
    decide(store, six_accounts(100.0, 60.0))
    quota_refresh.request(store, "sw")
    assert prober_round(store) == ["sw: control quota acknowledged"]
    assert [row["seven_day_left"] for row in commands.view(store, "sw")["quota"]["rows"]] == [40.0] * 6


def test_claim_accepts_a_pending_row_once(store):
    row = quota_refresh.request(store, "sw")
    records = store.key("sw", "commands")
    claimed = commands.claim(store, records, row["id"], "hive-a", 3)
    assert (claimed["state"], claimed["owner"], claimed["epoch"]) == ("accepted", "hive-a", 3)
    assert json.loads(store.redis.hget(records, row["id"])) == claimed
    assert commands.claim(store, records, row["id"], "hive-b", 3) is None


def test_a_row_another_process_accepts_mid_claim_is_left_to_it(store, monkeypatch):
    row = quota_refresh.request(store, "sw")
    records = store.key("sw", "commands")
    real, fired = store.redis.pipeline, []

    def pipeline(*args, **kwargs):
        pipe = real(*args, **kwargs)
        read = pipe.hget

        def racing(name, key):
            value = read(name, key)
            if not fired:
                fired.append(key)
                store.redis.hset(records, key, json.dumps({**json.loads(value), "state": "accepted"}))
            return value

        pipe.hget = racing
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", pipeline)
    assert commands.claim(store, records, row["id"], "hive-a", 1) is None
    assert fired == [row["id"]]
    assert json.loads(store.redis.hget(records, row["id"]))["owner"] == ""


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_a_claim_that_meets_an_unrelated_write_still_takes_its_row(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = quota_refresh.request(store, "sw")
    records = store.key("sw", "commands")
    client: Any = store.redis
    real, written = client.pipeline, []

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = real(*args, **kwargs)
        read = pipe.hget

        def racing(name: str, key: str) -> Any:
            value = read(name, key)
            if not written:
                written.append(client.hset(records, "other", json.dumps({"id": "other", "state": "failed"})))
            return value

        pipe.hget = racing
        return pipe

    monkeypatch.setattr(client, "pipeline", pipeline)
    claimed = commands.claim(store, records, row["id"], "hive-a", 1)
    assert claimed is not None
    assert (claimed["state"], claimed["owner"], written) == ("accepted", "hive-a", [1])


def test_consume_moves_past_a_row_another_process_claimed_to_the_next_one(store, monkeypatch):
    lost, kept = quota_refresh.request(store, "sw"), quota_refresh.request(store, "sw")
    real = commands.claim
    monkeypatch.setattr(
        commands,
        "claim",
        lambda store_, records, key, owner, epoch: (
            None if key == lost["id"] else real(store_, records, key, owner, epoch)
        ),
    )
    ran = []
    assert commands.consume(store, "sw", "hive-a", lambda row: ran.append(row["id"]) or "") == [
        "control quota acknowledged"
    ]
    assert ran == [kept["id"]]


def test_answer_all_reports_every_swarm_and_carries_on_past_a_refused_one(store, monkeypatch, capsys):
    store.create(SwarmConfig("two", ".", 0, 0, state="paused"))

    def answer(store, slug, execute):
        if slug == "sw":
            raise SwarmError("the controller lease is stale")
        return ["control quota acknowledged"]

    monkeypatch.setattr(quota_refresh, "answer", answer)
    lines = quota_refresh.answer_all(store, lambda slug, row: "")
    assert lines == ["sw: the controller lease is stale", "two: control quota acknowledged"]
    assert capsys.readouterr().out == "sw: the controller lease is stale\ntwo: control quota acknowledged\n"


def test_answer_all_flushes_each_line_so_the_service_journal_shows_it_at_once(store, monkeypatch):
    printed = []
    monkeypatch.setattr(quota_refresh, "answer", lambda store, slug, execute: ["control quota acknowledged"])
    monkeypatch.setattr(quota_refresh, "print", lambda *args, **kwargs: printed.append((args, kwargs)), raising=False)
    quota_refresh.answer_all(store, lambda slug, row: "")
    assert printed == [(("sw: control quota acknowledged",), {"flush": True})]


class Stop(Exception):
    pass


def test_run_listens_on_the_wake_channel_and_answers_every_swarm_on_each_wake(store, monkeypatch):
    seen, rounds = [], []

    class PubSub:
        def subscribe(self, channel):
            seen.append(("subscribe", channel))

        def get_message(self, timeout):
            seen.append(("wait", timeout))

    def answer_all(store_, execute):
        rounds.append((store_, execute))
        if len(rounds) == 2:
            raise Stop

    def execute(slug, row):
        return ""

    monkeypatch.setattr(store.redis, "pubsub", PubSub)
    monkeypatch.setattr(quota_refresh, "answer_all", answer_all)
    monkeypatch.setattr(quota_refresh, "time", SimpleNamespace(monotonic=lambda: 0.5))
    with pytest.raises(Stop):
        quota_refresh.run(store, execute, 7, lambda: seen.append("probe"))
    assert seen == [("subscribe", quota_refresh.WAKE), "probe", ("wait", 7), ("wait", 7)]
    assert rounds == [(store, execute), (store, execute)]


def test_run_wakes_for_the_next_probe_a_minute_after_the_last_one_started(store, monkeypatch):
    seen, rounds = [], []
    clock = iter([0.5, 50.5, 60.5, 190.5])

    class PubSub:
        def subscribe(self, channel):
            seen.append(("subscribe", channel))

        def get_message(self, timeout):
            seen.append(("wait", timeout))

    def answer_all(store_, execute):
        rounds.append(store_)
        if len(rounds) == 2:
            raise Stop

    monkeypatch.setattr(store.redis, "pubsub", PubSub)
    monkeypatch.setattr(quota_refresh, "answer_all", answer_all)
    monkeypatch.setattr(quota_refresh, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    with pytest.raises(Stop):
        quota_refresh.run(store, lambda slug, row: "", 30, lambda: seen.append("probe"))
    assert seen == [("subscribe", quota_refresh.WAKE), "probe", ("wait", 10.0), "probe", ("wait", 0.0)]


@pytest.mark.feature("quota-refresh-answered-on-its-wake")
def test_the_prober_ends_once_its_checkout_moved_and_not_before(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    readings = iter(["loaded", "loaded", "", "moved"])
    rounds: list[int] = []

    def answer_all(store_: RedisStore, execute: Any) -> None:
        rounds.append(len(rounds))
        if len(rounds) > 2:
            raise Stop

    monkeypatch.setattr(quota_refresh, "revision", lambda root: next(readings))
    monkeypatch.setattr(quota_refresh, "answer_all", answer_all)
    quota_refresh.run(store, lambda slug, row: "", 0, lambda: None)
    assert rounds == [0, 1]
    assert (
        "the quota prober restarts on the new code: the checkout moved from loaded to moved" in capsys.readouterr().err
    )


def test_timer_ensure_also_runs_the_quota_prober_service(tmp_path):
    calls = []
    timer.ensure(
        "/bin/agentihooks",
        tmp_path,
        run=lambda argv, **kw: calls.append((argv, kw)) or subprocess.CompletedProcess(argv, 0),
    )
    assert (tmp_path / "agentihooks-quota-prober.service").read_text() == (
        "[Unit]\nDescription=agentihooks quota prober for the ledger page refresh\n\n"
        "[Service]\nType=simple\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        'ExecStart="/bin/agentihooks" swarm prober\n'
        "Restart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    enable = ["systemctl", "--user", "enable", "--now", "agentihooks-quota-prober.service"]
    assert (enable, {"capture_output": True, "text": True, "timeout": 30}) in calls


def test_main_runs_the_quota_prober_without_a_slug_on_the_hive_command_runner(monkeypatch):
    from scripts.swarm import command_runner

    ran, executed, probed = [], [], []
    monkeypatch.setattr(cli, "connect", lambda: "store")
    monkeypatch.setattr(
        quota_refresh, "run", lambda store, execute, wait_s, probe: ran.append((store, wait_s, execute, probe))
    )
    monkeypatch.setattr(command_runner, "execute", lambda store, slug, row: executed.append((store, slug, row)) or "")
    monkeypatch.setattr(quota_refresh, "probe", lambda environ, now: probed.append((environ, now)) or ["probed"])
    monkeypatch.setattr(cli.time, "time", lambda: 123.0)
    monkeypatch.setenv("QUOTA_PROBE_MARK", "seen")
    assert cli.main(["prober"]) == 0
    [(store, wait_s, execute, probe)] = ran
    assert (store, wait_s) == ("store", 30)
    assert execute("sw", {"command": "quota"}) == ""
    assert executed == [("store", "sw", {"command": "quota"})]
    assert probe() == ["probed"]
    [(environ, now)] = probed
    assert (environ["QUOTA_PROBE_MARK"], now, type(environ)) == ("seen", 123.0, dict)


def test_the_prober_probes_once_a_minute_between_wakes():
    probes = []
    due = 0.0
    for now in (0.0, 30.0, 59.9, 60.0, 61.0, 125.0):
        due = quota_refresh.probe_due(lambda: probes.append(now), due, now)
    assert probes == [0.0, 60.0, 125.0]
    assert due == 185.0
    assert quota_refresh.PROBE_S == 60


def test_a_probe_reads_every_account_with_refresh_and_logs_one_flushed_line(monkeypatch):
    from scripts.swarm import capacity

    seen, printed = [], []
    monkeypatch.setattr(capacity, "probe", lambda environ, now: seen.append((environ, now)) or ["a", "b"])
    monkeypatch.setattr(quota_refresh, "print", lambda *args, **kwargs: printed.append((args, kwargs)), raising=False)
    assert quota_refresh.probe({"K": "v"}, 5.0) == ["quota probe read 2 accounts"]
    assert seen == [({"K": "v"}, 5.0)]
    assert printed == [(("quota probe read 2 accounts",), {"flush": True})]


def test_the_quota_notice_names_a_reading_over_three_minutes_old():
    from scripts.swarm import quota_notice

    def decision(*seen):
        return {"accounts": [{"name": "x"}] + [{"name": str(at), "observed_at": at} for at in seen]}

    assert quota_notice.STALE_S == 180
    assert quota_notice.stale({}, 500_000) == []
    assert quota_notice.stale(decision(), 500_000) == []
    assert quota_notice.stale(decision(100, 320), 500_000) == []
    assert quota_notice.stale(decision(100, 319), 500_000) == [
        "quota readings are 181 seconds old; the quota prober has not refreshed them"
    ]


def test_the_quota_notice_step_adds_the_reading_age(monkeypatch):
    from scripts.swarm import capacity, quota_handoff, quota_notice

    monkeypatch.setattr(capacity, "apply", lambda *args: ["capacity"])
    monkeypatch.setattr(quota_handoff, "warn", lambda *args: ["warn"])
    monkeypatch.setattr(capacity, "read", lambda store, slug: {"accounts": [{"name": "a", "observed_at": 1.0}]})
    monkeypatch.setattr(quota_notice, "apply", lambda slug, store, decision: ["notice"])
    stub: Any = None
    assert quota_notice.refresh("sw", stub, stub, stub, stub, 1_000_000) == [
        "capacity",
        "warn",
        "notice",
        "quota readings are 999 seconds old; the quota prober has not refreshed them",
    ]
