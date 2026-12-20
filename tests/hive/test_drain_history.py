from typing import Any

import pytest

from scripts.doctor import hive_pools
from scripts.hive import registry

pytestmark = pytest.mark.unit

NOW = 1_793_166_000_000
HIVE = "06db8fa06259f56a"


@pytest.fixture
def client(monkeypatch):
    import fakeredis

    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setattr(registry, "wall_ms", lambda: NOW)
    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def _live(client, hive_id=HIVE):
    registry.beat(client, hive_id, {"heartbeat_at": NOW - 1_000})


def _shown(client):
    record = registry.show(client, HIVE)
    assert record is not None
    return record


def test_a_drained_then_undrained_hive_still_names_who_drained_it_why_and_when(client):
    _live(client)
    registry.update(client, HIVE, ["draining=yes"], drain=registry.Drain("worker-0", "release roll", NOW + 600_000))
    registry.update(client, HIVE, ["draining=no"], drain=registry.Drain("worker-1", "hive start"))

    record = _shown(client)

    assert record["draining"] == "no"
    assert record["drains"] == [
        {
            "at": NOW,
            "draining": "yes",
            "owner": "worker-0",
            "reason": "release roll",
            "deadline_at": NOW + 600_000,
            "ready_before": True,
            "ready_after": False,
        },
        {
            "at": NOW,
            "draining": "no",
            "owner": "worker-1",
            "reason": "hive start",
            "deadline_at": 0,
            "ready_before": False,
            "ready_after": True,
        },
    ]


def test_a_setting_that_leaves_the_drain_flag_alone_records_nothing(client):
    _live(client)
    registry.update(client, HIVE, ["draining=no", "max-agents=4"])

    assert "drains" not in _shown(client)


def test_a_drain_without_a_named_owner_is_owned_by_the_agent_and_the_hive_set_command(client, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@1")
    _live(client)
    registry.update(client, HIVE, ["draining=yes"])

    [entry] = _shown(client)["drains"]
    assert (entry["owner"], entry["reason"], entry["deadline_at"]) == ("engineer@1", "hive set", 0)


def test_the_drain_history_keeps_only_the_newest_entries(client):
    _live(client)
    for turn in range(registry.DRAINS_KEPT + 3):
        flag = "yes" if turn % 2 == 0 else "no"
        registry.update(client, HIVE, [f"draining={flag}"], drain=registry.Drain(f"owner-{turn}", "roll"))

    drains = _shown(client)["drains"]
    assert len(drains) == registry.DRAINS_KEPT
    assert drains[-1]["owner"] == f"owner-{registry.DRAINS_KEPT + 2}"
    assert drains[0]["owner"] == "owner-3"


def test_a_down_pool_finding_names_who_drained_each_hive_why_and_by_when():
    reading = {"cpus": 16, "total_mb": 64000, "pod_total_mb": 19600}
    drain = {
        "at": NOW,
        "draining": "yes",
        "owner": "worker-0",
        "reason": "release roll",
        "deadline_at": NOW + 600_000,
        "ready_before": True,
        "ready_after": False,
    }
    hive = {"id": HIVE, "ui": "no", "draining": "yes", "heartbeat_at": NOW - 1_000, "drains": [drain]}

    state = hive_pools.observe({}, [hive], {HIVE: reading}, [], NOW)
    [found] = hive_pools.findings(state, NOW + 10 * 60_000)

    assert state["down"]["16cpu-19600mb"]["drains"] == {HIVE: drain}
    assert found.evidence[-1] == (
        f"hive {HIVE} draining yes by worker-0 at {NOW} for release roll, deadline {NOW + 600_000}"
    )


def test_a_stopping_hive_records_its_pod_as_owner_and_the_wait_as_deadline(client, monkeypatch):
    from types import SimpleNamespace
    from typing import cast

    from scripts.hive import remove
    from scripts.swarm.store import RedisStore

    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "agentihooks-hive-worker-0")
    _live(client)
    store = cast(RedisStore, SimpleNamespace(redis=client, slugs=lambda: []))
    host = remove.Host(wall=lambda: NOW / 1000, clock=lambda: 0.0, sleep=lambda seconds: None)

    remove.settle(store, HIVE, 600, host)

    [entry] = _shown(client)["drains"]
    assert (entry["owner"], entry["reason"], entry["deadline_at"]) == (
        "agentihooks-hive-worker-0",
        "the hive is stopping",
        NOW + 600_000,
    )
    assert (entry["ready_before"], entry["ready_after"]) == (True, False)


def test_the_worker_start_undrain_through_hive_set_keeps_the_drain_and_names_its_own_reason(client, monkeypatch):
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: client)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "agentihooks-hive-worker-0")
    _live(client)
    registry.update(client, HIVE, ["draining=yes"], drain=registry.Drain("worker-0", "the hive is stopping", NOW + 1))

    assert cli.main(["set", "--keep", "--reason", "the worker started", HIVE, "draining=no"]) == 0

    drained, undrained = _shown(client)["drains"]
    assert (drained["owner"], drained["reason"], drained["at"], drained["deadline_at"]) == (
        "worker-0",
        "the hive is stopping",
        NOW,
        NOW + 1,
    )
    assert (undrained["draining"], undrained["owner"], undrained["reason"]) == (
        "no",
        "agentihooks-hive-worker-0",
        "the worker started",
    )


def test_a_pool_down_after_an_undrain_still_names_the_last_drain():
    reading = {"cpus": 16, "total_mb": 64000, "pod_total_mb": 19600}
    drained = {"at": NOW, "draining": "yes", "owner": "worker-0", "reason": "release roll", "deadline_at": NOW + 1}
    undrained = {**drained, "at": NOW + 2, "draining": "no", "owner": "worker-1", "reason": "the worker started"}
    hive = {"id": HIVE, "ui": "no", "draining": "no", "heartbeat_at": 0, "drains": [drained, undrained]}

    state = hive_pools.observe({}, [hive], {HIVE: reading}, [], NOW)

    assert state["down"]["16cpu-19600mb"]["drains"] == {HIVE: drained}


def test_the_drain_clock_reads_wall_time_in_milliseconds(monkeypatch):
    monkeypatch.setattr(registry.time, "time", lambda: 1_793_166.5)

    assert registry.wall_ms() == 1_793_166_500


def test_a_hive_that_never_beat_was_not_ready_before_its_drain(client):
    registry.update(client, HIVE, ["draining=yes"], drain=registry.Drain("worker-0", "release roll"))

    [entry] = _shown(client)["drains"]
    assert (entry["ready_before"], entry["ready_after"]) == (False, False)


def test_hive_set_without_a_reason_records_the_hive_set_command_and_its_help_names_the_history(
    client, monkeypatch, capsys
):
    from scripts.hive import cli

    monkeypatch.setenv("COLUMNS", "300")
    monkeypatch.setattr(cli, "redis_client", lambda: client)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@1")
    _live(client)

    assert cli.main(["set", HIVE, "draining=yes"]) == 0

    [entry] = _shown(client)["drains"]
    assert (entry["owner"], entry["reason"]) == ("engineer@1", "hive set")
    with pytest.raises(SystemExit):
        cli.main(["set", "--help"])
    assert "--reason REASON  Why the draining setting changes, kept in its history" in capsys.readouterr().out


@pytest.mark.feature("hive-set-refuses-another-hives-name")
def test_hive_set_refuses_the_name_another_hive_holds_and_still_sets_member_ids_and_new_ids(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import auth, cli, hive_state, machine, scope

    monkeypatch.setattr(cli, "redis_client", lambda: client)
    member = auth.mint(client, "swarm-hive-003", "redis://hive.example:6380/2")["id"]

    assert cli.main(["set", "--reason", "release roll", "swarm-hive-003", "draining=yes"]) == 1

    assert f"swarm-hive-003 is the name of hive {member}; pass that id" in capsys.readouterr().err
    assert registry.show(client, "swarm-hive-003") is None
    assert "swarm-hive-003" not in hive_state.index(client)
    assert cli.main(["set", "fresh-hive", "excluded=master"]) == 0
    monkeypatch.setattr(scope, "member", lambda environ=None: member)
    monkeypatch.setattr(machine, "named_member", lambda redis, label: pytest.fail("a member read the member records"))
    assert cli.main(["set", "--keep", "--reason", "the worker started", member, "draining=no"]) == 0
    assert [registry.show(client, hive_id) is not None for hive_id in (member, "fresh-hive")] == [True, True]


@pytest.mark.feature("hive-set-refuses-another-hives-name")
def test_a_hive_setting_its_own_record_without_the_hive_redis_url_never_reads_the_member_records(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import auth, cli, machine, scope

    monkeypatch.setattr(cli, "redis_client", lambda: client)
    member = auth.mint(client, "swarm-hive-004", "redis://hive.example:6380/2")["id"]
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", member)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_REDIS_URL", raising=False)
    monkeypatch.setattr(machine, "named_member", lambda redis, label: pytest.fail("a member read the member records"))

    assert scope.member() == ""
    assert cli.main(["set", "--keep", "--reason", "the worker started", member, "draining=no"]) == 0
    assert registry.show(client, member) is not None
