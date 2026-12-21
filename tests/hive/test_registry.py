import json
import re
import socket
from typing import TYPE_CHECKING

import pytest

from scripts.hive import cli, hive_state, registry
from scripts.hive.auth import HiveError
from scripts.swarm import commands, lease
from scripts.swarm.store import RedisStore
from scripts.swarm_v2.keyspace import installation

if TYPE_CHECKING:
    from fakeredis import FakeRedis

DEFAULT = {
    "id": "box",
    "name": "box",
    "ui": "no",
    "ephemeral": "no",
    "excluded": ["master"],
    "prefer": {},
    "max_agents": None,
    "harnesses": [],
    "slots": [],
    "interactive": {"claude": "", "codex": ""},
    "master_login": {"claude": ""},
    "master_logins": [],
    "master_login_enabled": "no",
    "repos": [],
    "capabilities": [],
    "heartbeat_at": 0,
    "version": "",
}
HEADED = {**DEFAULT, "name": registry.MASTER_NAME, "ui": "yes", "excluded": []}


@pytest.fixture
def redis():
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def _record(client, hive_id: str) -> dict | None:
    return hive_state.read(hive_state.records(client, hive_id), hive_id)


def _shown(client: "FakeRedis", hive_id: str) -> dict[str, object]:
    record = registry.show(client, hive_id)
    assert record is not None
    return record


def _live(client: "FakeRedis", *hive_ids: str, at: int | None = None) -> None:
    for hive_id in hive_ids:
        registry.beat(client, hive_id, {"heartbeat_at": registry.wall_ms() if at is None else at})


def test_a_new_hive_gets_every_field_and_joins_the_index(redis):
    assert registry.update(redis, "box", ["max-agents=3"]) == {**DEFAULT, "max_agents": 3}
    assert registry.show(redis, "box") == {**DEFAULT, "max_agents": 3}
    assert redis.smembers(f"{registry.ROOT}:hives") == {"box"}
    stored = _record(redis, "box")
    assert "roles" not in stored and "excluded" not in stored
    assert stored["interactive"] == {"claude": "", "codex": ""}
    assert stored["max_agents"] == 3


def test_hive_set_accepts_zero_max_agents_to_scale_a_hive_fully_down(redis):
    registry.update(redis, "box", ["max-agents=3"])
    assert registry.update(redis, "box", ["max-agents=0"]) == {**DEFAULT, "max_agents": 0}
    assert registry.show(redis, "box") == {**DEFAULT, "max_agents": 0}
    stored = _record(redis, "box")
    assert stored is not None and stored["max_agents"] == 0


def test_a_member_updates_its_settings_without_writing_the_controller_index(redis, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "box")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://localhost:6379/15")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://localhost:6379/15")
    assert registry.update(redis, "box", ["ui=no", "ephemeral=yes", "excluded=master,qa"]) == {
        **DEFAULT,
        "ui": "no",
        "ephemeral": "yes",
        "excluded": ["master", "qa"],
    }
    assert registry.show(redis, "box")["excluded"] == ["master", "qa"]
    assert not redis.exists(registry.INDEX)


@pytest.mark.feature("hub-admission-pinned-hive")
@pytest.mark.parametrize("pinned", ["yes", "no"])
def test_hive_set_records_whether_the_hive_is_pinned(redis: object, pinned: str) -> None:
    assert registry.update(redis, "box", [f"pinned={pinned}"]) == {**DEFAULT, "pinned": pinned}
    assert registry.show(redis, "box") == {**DEFAULT, "pinned": pinned}


def test_hive_set_refused_the_index_write_still_settles_the_record(redis, monkeypatch):
    from redis.exceptions import NoPermissionError

    def refuse(key, *members):
        raise NoPermissionError("No permissions to access a key")

    monkeypatch.setattr(redis, "sadd", refuse)

    assert registry.update(redis, "box", ["max-agents=3"]) == {**DEFAULT, "max_agents": 3}
    assert registry.show(redis, "box") == {**DEFAULT, "max_agents": 3}


def test_settings_merge_onto_the_stored_record_and_keep_reported_fields(redis):
    registry.update(redis, "box", ["ui=yes", "excluded=qa", "prefer=master:1,eng:2"])
    registry.beat(redis, "box", {"heartbeat_at": 500, "slots": ["a"], "version": "2.4"})
    record = registry.update(redis, "box", ["name=Laptop", "ephemeral=yes", "max-agents=4"])
    expected = {
        **DEFAULT,
        "name": registry.MASTER_NAME,
        "ui": "yes",
        "ephemeral": "yes",
        "excluded": ["qa"],
        "prefer": {"master": 1, "eng": 2},
        "max_agents": 4,
        "slots": ["a"],
        "heartbeat_at": 500,
        "version": "2.4",
    }
    assert record == expected
    assert registry.show(redis, "box") == expected


def test_the_interface_hive_is_named_swarm_master_whatever_name_it_was_given(redis):
    registry.update(redis, "root", ["name=Laptop"])
    assert registry.show(redis, "root")["name"] == "Laptop"
    registry.update(redis, "root", ["ui=yes"])
    assert registry.show(redis, "root")["name"] == "swarm-master"
    assert registry.update(redis, "root", ["name=Desk"])["name"] == "swarm-master"
    assert [hive["name"] for hive in registry.hives(redis)] == ["swarm-master"]
    registry.update(redis, "root", ["ui=no"])
    assert registry.show(redis, "root")["name"] == "Desk"


def test_a_heartbeat_seeded_interface_hive_reads_as_swarm_master(redis):
    redis.hset(registry.key("root"), mapping={"ui": "yes", "heartbeat_at": "1"})
    assert registry.show(redis, "root")["name"] == "swarm-master"


@pytest.mark.feature("hive-registry-unique-name-suffix")
def test_two_headed_hives_joining_take_unique_names(redis):
    registry.update(redis, "root", ["ui=yes"])
    _live(redis, "root")
    joined = registry.update(redis, "vm", ["ui=yes", "name=swarm-master"])
    assert joined["name"] == "swarm-master-2"
    assert sorted(hive["name"] for hive in registry.hives(redis)) == ["swarm-master", "swarm-master-2"]
    assert registry.update(redis, "vm", ["max-agents=2"])["name"] == "swarm-master-2"
    assert registry.update(redis, "root", ["max-agents=3"])["name"] == "swarm-master"


@pytest.mark.feature("hive-registry-unique-name-suffix")
def test_a_restarted_headed_hive_keeps_its_derived_name(redis):
    registry.update(redis, "root", ["ui=yes"])
    _live(redis, "root")
    assert registry.update(redis, "vm", ["ui=yes"])["name"] == "swarm-master-2"
    assert registry.update(redis, "vm", ["ui=yes", "name=vm"], keep=True)["name"] == "swarm-master-2"
    assert registry.update(redis, "vm", ["name=Desk"])["name"] == "swarm-master-2"


@pytest.mark.feature("hive-registry-unique-name-suffix")
def test_a_headless_hive_renamed_to_a_held_name_takes_the_next_free_suffix(redis):
    registry.update(redis, "a", ["name=box"])
    registry.update(redis, "b", ["name=box-2"])
    _live(redis, "a", "b")
    assert registry.update(redis, "c", ["name=box"])["name"] == "box-3"
    assert registry.update(redis, "a", ["name=box"])["name"] == "box"
    assert sorted(hive["name"] for hive in registry.hives(redis)) == ["box", "box-2", "box-3"]


@pytest.mark.feature("hive-registry-unique-name-suffix")
def test_a_second_seeded_headed_hive_gets_a_unique_name_on_its_next_named_set(redis):
    registry.update(redis, "root", ["ui=yes"])
    _live(redis, "root")
    registry.beat(redis, "vm", {"ui": "yes", "heartbeat_at": 1})
    hive_state.indexed(redis, "vm", True)
    assert [hive["name"] for hive in registry.hives(redis)] == ["swarm-master", "swarm-master"]
    assert registry.update(redis, "vm", ["draining=yes"])["name"] == "swarm-master"
    assert registry.update(redis, "vm", ["name=swarm-master"])["name"] == "swarm-master-2"
    assert sorted(hive["name"] for hive in registry.hives(redis)) == ["swarm-master", "swarm-master-2"]


@pytest.mark.feature("hive-registry-name-returns-to-base")
def test_a_suffixed_master_name_returns_to_its_base_once_no_other_live_hive_holds_it(redis: "FakeRedis") -> None:
    registry.update(redis, "root", ["ui=yes"])
    _live(redis, "root")
    assert registry.update(redis, "vm", ["ui=yes"])["name"] == "swarm-master-2"
    _live(redis, "root", at=registry.wall_ms() - registry.LIVE_MS - 1)
    _live(redis, "vm")
    assert _shown(redis, "vm")["name"] == "swarm-master"
    assert "base" not in _shown(redis, "vm")


@pytest.mark.feature("hive-registry-name-returns-to-base")
def test_a_suffixed_headless_name_returns_to_its_base_once_its_holder_goes_stale(redis: "FakeRedis") -> None:
    registry.update(redis, "a", ["name=swarm-hive-003"])
    _live(redis, "a")
    assert registry.update(redis, "b", ["name=swarm-hive-003"])["name"] == "swarm-hive-003-2"
    _live(redis, "b")
    assert _shown(redis, "b")["name"] == "swarm-hive-003-2"
    _live(redis, "a", at=registry.wall_ms() - registry.LIVE_MS - 1)
    _live(redis, "b")
    assert _shown(redis, "b")["name"] == "swarm-hive-003"
    assert "base" not in _shown(redis, "b")


@pytest.mark.feature("hive-registry-name-returns-to-base")
def test_a_never_beaten_settings_record_holds_no_name(redis: "FakeRedis") -> None:
    registry.update(redis, "swarm-hive-003", ["draining=yes"])
    assert registry.update(redis, "pod", ["name=swarm-hive-003"])["name"] == "swarm-hive-003"


@pytest.mark.feature("hive-registry-name-returns-to-base")
def test_a_stored_master_suffix_with_no_live_holder_returns_on_the_next_heartbeat(redis: "FakeRedis") -> None:
    redis.hset(registry.key("root"), mapping={"ui": "yes", "name": "swarm-master-2", "heartbeat_at": "1"})
    hive_state.indexed(redis, "root", True)
    assert _shown(redis, "root")["name"] == "swarm-master-2"
    _live(redis, "root")
    assert _shown(redis, "root")["name"] == "swarm-master"
    assert [hive["name"] for hive in registry.hives(redis)] == ["swarm-master"]


@pytest.mark.feature("hive-registry-name-returns-to-base")
def test_an_interface_hive_turned_headless_keeps_its_name_and_chases_no_master_name(redis: "FakeRedis") -> None:
    registry.update(redis, "root", ["ui=yes"])
    _live(redis, "root")
    assert registry.update(redis, "vm", ["ui=yes"])["name"] == "swarm-master-2"
    assert "base" not in _shown(redis, "vm")
    assert registry.update(redis, "vm", ["ui=no"])["name"] == "swarm-master-2"
    _live(redis, "root", at=registry.wall_ms() - registry.LIVE_MS - 1)
    _live(redis, "vm")
    assert _shown(redis, "vm")["name"] == "swarm-master-2"


@pytest.mark.feature("hive-registry-name-returns-to-base")
def test_a_derived_name_stays_while_its_base_is_held_and_a_rename_drops_its_base(redis: "FakeRedis") -> None:
    stale = registry.wall_ms() - registry.LIVE_MS - 1
    registry.update(redis, "a", ["name=box"])
    _live(redis, "a")
    registry.update(redis, "b", ["name=box"])
    _live(redis, "b")
    assert registry.update(redis, "c", ["name=box"])["name"] == "box-3"
    _live(redis, "b", at=stale)
    _live(redis, "c")
    assert _shown(redis, "c")["name"] == "box-3"
    assert registry.update(redis, "c", ["max-agents=2"])["name"] == "box-3"
    _live(redis, "a", at=stale)
    assert registry.update(redis, "c", ["ui=no"])["name"] == "box"
    assert "base" not in _shown(redis, "c")
    assert registry.update(redis, "b", ["name=crate"])["name"] == "crate"
    assert "base" not in _shown(redis, "b")


def test_a_restarted_registration_keeps_the_stored_settings(redis):
    pod = ["ui=no", "ephemeral=yes", "excluded=master", "max-agents=9"]
    first = registry.update(redis, "box", pod, keep=True)
    assert first == {**DEFAULT, "ephemeral": "yes", "max_agents": 9}
    registry.update(redis, "box", ["max-agents=3", "excluded=qa"])
    restarted = registry.update(redis, "box", [*pod, "name=Pod"], keep=True)
    expected = {**DEFAULT, "name": "Pod", "ephemeral": "yes", "excluded": ["qa"], "max_agents": 3}
    assert restarted == expected
    assert registry.show(redis, "box") == expected
    assert _record(redis, "box")["max_agents"] == 3


def test_a_restarted_registration_keeps_a_stored_ui_and_ephemeral(redis):
    registry.update(redis, "box", ["ui=yes", "ephemeral=no"])
    restarted = registry.update(redis, "box", ["ui=no", "ephemeral=yes", "name=Pod"], keep=True)
    assert restarted == HEADED
    stored = _record(redis, "box")
    assert (stored["ui"], stored["ephemeral"], stored["name"]) == ("yes", "no", "Pod")


def test_a_registration_after_a_heartbeat_seed_takes_the_advertised_ui_and_ephemeral(redis):
    registry.beat(redis, "box", {})
    assert not {"ui", "ephemeral", "max_agents", "excluded"} & set(_record(redis, "box"))
    registry.update(redis, "box", ["max-agents=3"])
    restarted = registry.update(redis, "box", ["ui=yes", "ephemeral=yes", "max-agents=9"], keep=True)
    assert restarted == {**HEADED, "ephemeral": "yes", "max_agents": 3}
    stored = _record(redis, "box")
    assert (stored["ui"], stored["ephemeral"], stored["max_agents"]) == ("yes", "yes", 3)


def test_a_restarted_registration_with_nothing_new_writes_nothing(redis):
    registry.update(redis, "box", ["max-agents=3"])
    stored = _record(redis, "box")
    assert registry.update(redis, "box", ["max-agents=9"], keep=True) == {**DEFAULT, "max_agents": 3}
    assert _record(redis, "box") == stored


def test_a_restarted_worker_adopts_the_charted_agent_cap(redis: "FakeRedis") -> None:
    start = ["ui=no", "ephemeral=yes", "excluded=master", "prefer="]
    registry.update(redis, "box", start, keep=True)
    registry.update(redis, "box", ["max-agents=3"])
    registry.update(redis, "box", ["max-agents=9"])
    registry.update(redis, "box", ["excluded=qa"])
    assert registry.update(redis, "box", start, keep=True)["max_agents"] == 9
    restarted = registry.update(redis, "box", ["max-agents=12"])
    assert restarted == {**DEFAULT, "ephemeral": "yes", "excluded": ["qa"], "max_agents": 12}
    assert _record(redis, "box") == restarted


def test_a_declared_name_lands_on_a_new_record_and_survives_reregistration(redis):
    first = registry.update(redis, "box", ["name=swarm-hive-002", "max-agents=9"], keep=True)
    assert first["name"] == "swarm-hive-002"
    restarted = registry.update(redis, "box", ["name=swarm-hive-002", "max-agents=9"], keep=True)
    assert restarted["name"] == "swarm-hive-002"
    registry.update(redis, "box", ["name=CustomDesk"])
    kept = registry.update(redis, "box", ["name=swarm-hive-002", "max-agents=9"], keep=True)
    assert kept["name"] == "CustomDesk"
    registry.update(redis, "pod", ["max-agents=9"])
    renamed = registry.update(redis, "pod", ["name=swarm-hive-003"], keep=True)
    assert renamed["name"] == "swarm-hive-003"


def test_empty_excluded_and_prefer_clear_them(redis):
    registry.update(redis, "box", ["excluded=eng,ci,", "prefer=plan:1,,dispatch:2"])
    assert registry.show(redis, "box")["prefer"] == {"plan": 1, "dispatch": 2}
    assert registry.show(redis, "box")["excluded"] == ["eng", "ci"]
    record = registry.update(redis, "box", ["prefer=", "excluded="])
    assert (record["excluded"], record["prefer"]) == ([], {})


def _race_once(monkeypatch, field, value):
    opened = hive_state.records
    pending = [{field: value}]

    class Racing:
        def __init__(self, store):
            self.store = store

        def get(self, key):
            entry = self.store.get(key)
            if pending:
                written = pending.pop()
                hive_state.amend(
                    self.store, key, lambda current: {**registry._seeded(key), **(current or {}), **written}
                )
            return entry

        def __getattr__(self, name):
            return getattr(self.store, name)

    monkeypatch.setattr(hive_state, "records", lambda client, hive_id: Racing(opened(client, hive_id)))


def test_a_setting_keeps_a_heartbeat_written_while_it_was_checked(redis, monkeypatch):
    registry.update(redis, "box", ["ui=yes"])
    _race_once(monkeypatch, "heartbeat_at", 900)
    registry.update(redis, "box", ["name=Laptop"])
    assert _record(redis, "box")["heartbeat_at"] == 900
    assert _record(redis, "box")["name"] == "Laptop"


def test_a_new_hive_keeps_a_heartbeat_written_while_it_was_checked(redis, monkeypatch):
    _race_once(monkeypatch, "heartbeat_at", 900)
    assert registry.update(redis, "box", ["ui=yes"]) == {**HEADED, "heartbeat_at": 900}
    assert registry.show(redis, "box") == {**HEADED, "heartbeat_at": 900}


@pytest.mark.feature("hive-sweep-keeps-a-returning-hive")
def test_undrain_claimed_rechecks_the_record_it_commits_and_a_winning_redrain_stays(redis, monkeypatch):
    """A redrain that lands between the read and the write is seen by the retried check, not the stale one."""
    registry.update(redis, "box", ["draining=yes"], drain=registry.Drain("tick", "quiet past the sweep window"))
    _race_once(
        monkeypatch,
        "drains",
        [{"at": 1, "draining": "yes", "owner": "operator", "reason": "release", "deadline_at": 0}],
    )

    def live(record: dict) -> bool:
        return record["draining"] == "yes" and record["drains"][-1]["owner"] == "tick"

    assert registry.undrain_claimed(redis, "box", "tick", "it beat again", live) is False
    record = _record(redis, "box")
    assert record is not None and record["draining"] == "yes"
    assert record["drains"][-1]["owner"] == "operator"


@pytest.mark.feature("hive-sweep-keeps-a-returning-hive")
def test_undrain_claimed_lifts_the_drain_and_records_who_lifted_it(redis):
    registry.update(redis, "box", ["draining=yes"], drain=registry.Drain("tick", "quiet past the sweep window"))
    assert registry.undrain_claimed(redis, "box", "tick", "it beat again", lambda record: True) is True
    record = _record(redis, "box")
    assert record is not None and record["draining"] == "no"
    assert record["drains"][-1]["owner"] == "tick" and record["drains"][-1]["reason"] == "it beat again"


@pytest.mark.feature("hive-sweep-keeps-a-returning-hive")
def test_undrain_claimed_does_nothing_to_a_hive_with_no_record(redis):
    assert registry.undrain_claimed(redis, "ghost", "tick", "it beat again", lambda record: True) is False
    assert _record(redis, "ghost") is None


def test_a_setting_is_checked_again_against_a_concurrent_change(redis, monkeypatch):
    registry.update(redis, "box", ["ui=yes"])
    _race_once(monkeypatch, "ui", "no")
    with pytest.raises(HiveError) as error:
        registry.update(redis, "box", ["prefer=master:1"])
    assert str(error.value) == "prefer names master, a role this hive excludes"
    assert _record(redis, "box")["prefer"] == {}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("excluded", "eng"),
        ("max_agents", "many"),
        ("excluded", "5"),
        ("prefer", "[]"),
        ("harnesses", "{}"),
        ("slots", '"a"'),
        ("interactive", "[]"),
        ("repos", "null"),
    ],
)
def test_an_unreadable_stored_field_is_refused_by_name(redis, field, value):
    redis.hset(registry.key("box"), field, value)
    with pytest.raises(HiveError) as error:
        registry.show(redis, "box")
    assert str(error.value) == f"hive box holds an unreadable {field}: {value!r}"


def test_a_value_may_hold_an_equals_sign(redis):
    assert registry.update(redis, "box", ["name=a=b"])["name"] == "a=b"


def test_repeated_excluded_names_are_kept_once(redis):
    assert registry.update(redis, "box", ["excluded=eng,ci,eng"])["excluded"] == ["eng", "ci"]


def test_a_record_written_by_another_writer_shows_with_defaults(redis):
    redis.hset(f"{registry.ROOT}:hive:pod", mapping={"id": "pod", "heartbeat_at": "7"})
    assert registry.show(redis, "pod") == {**DEFAULT, "id": "pod", "name": "pod", "heartbeat_at": 7}
    assert registry.show(redis, "absent") is None


@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ([], "hive set needs at least one setting"),
        (
            ["colour=red"],
            "unknown setting 'colour=red'; settings are name, ui, ephemeral, draining, pinned, excluded, master-swarms, prefer, max-agents, capabilities",
        ),
        (
            ["ui"],
            "unknown setting 'ui'; settings are name, ui, ephemeral, draining, pinned, excluded, master-swarms, prefer, max-agents, capabilities",
        ),
        (["ui=maybe"], "ui must be yes or no, not 'maybe'"),
        (["ephemeral=true"], "ephemeral must be yes or no, not 'true'"),
        (["pinned=true"], "pinned must be yes or no, not 'true'"),
        (["name="], "name must not be empty"),
        (["excluded=eng,a:b"], "excluded takes lane roles or profiles, not 'a:b'"),
        (["max-agents="], "max-agents must be a whole number, not ''"),
        (["max-agents=two"], "max-agents must be a whole number, not 'two'"),
        (["max-agents=-1"], "max-agents must be a whole number, not '-1'"),
        (["max-agents=²"], "max-agents must be a whole number, not '²'"),
        (["prefer=eng"], "prefer takes role:rank, not 'eng'"),
        (["prefer=eng:0"], "the rank of eng must be a positive whole number, not '0'"),
        (["prefer=eng:1:2"], "the rank of eng must be a positive whole number, not '1:2'"),
        (["prefer=master:1"], "prefer names master, a role this hive excludes"),
    ],
)
def test_invalid_settings_are_refused_and_nothing_is_written(redis, settings, reason):
    with pytest.raises(HiveError) as error:
        registry.update(redis, "box", settings)
    assert str(error.value) == reason
    assert redis.keys("*") == []


@pytest.mark.parametrize("hive_id", ["", "-box", "a:b", "a b", "x" * 64])
def test_a_malformed_hive_id_is_refused(redis, hive_id):
    with pytest.raises(HiveError) as error:
        registry.update(redis, hive_id, ["ui=yes"])
    assert str(error.value) == f"hive id {hive_id!r} must be letters, digits, dots, dashes or underscores"
    assert redis.keys("*") == []


def test_the_longest_hive_id_is_accepted(redis):
    assert registry.update(redis, "a._-" + "x" * 59, ["ui=yes"])["ui"] == "yes"


def test_liveness_follows_the_heartbeat_window():
    beat = {"heartbeat_at": 1_000}
    assert registry.live(beat, 1_000) is True
    assert registry.live(beat, 1_000 + registry.LIVE_MS) is True
    assert registry.live(beat, 1_001 + registry.LIVE_MS) is False
    assert registry.live({"heartbeat_at": 0}, 5) is False
    assert registry.live({"heartbeat_at": 1}, 5) is True
    assert registry.LIVE_MS == 90_000


def test_a_stalled_beat_turns_the_hive_not_ready_while_the_headroom_heartbeat_stays_fresh(redis):
    registry.update(redis, "box", ["max-agents=2"])
    registry.beat(redis, "box", {"heartbeat_at": 1_000})
    registry.finished(redis, "box", 1_000)
    stalled = 1_000 + registry.BEAT_WINDOW_MS + 1
    registry.touch(redis, "box", stalled)
    record = registry.show(redis, "box")
    assert record is not None
    assert record["heartbeat_at"] == stalled
    assert record["beat_at"] == 1_000
    assert registry.live(record, stalled) is False
    assert registry.live(record, stalled - 1) is True
    registry.finished(redis, "box", stalled)
    resumed = registry.show(redis, "box")
    assert resumed is not None
    assert resumed["beat_at"] == stalled
    assert registry.live(resumed, stalled) is True
    assert registry.BEAT_WINDOW_MS == 300_000


def test_a_finished_beat_never_creates_a_missing_hive(redis):
    registry.finished(redis, "ghost", 5)
    assert registry.show(redis, "ghost") is None


def test_a_first_beat_that_never_finishes_ages_out_under_the_headroom_heartbeat(redis):
    registry.update(redis, "box", ["max-agents=2"])
    registry.beat(redis, "box", {"heartbeat_at": 1_000})
    registry.touch(redis, "box", 2_000)
    seeded = registry.show(redis, "box")
    assert seeded is not None
    assert seeded["beat_at"] == 2_000
    later = 2_001 + registry.BEAT_WINDOW_MS
    registry.touch(redis, "box", later)
    record = registry.show(redis, "box")
    assert record is not None
    assert record["beat_at"] == 2_000
    assert record["heartbeat_at"] == later
    assert registry.live(record, later) is False


def test_a_record_without_a_finished_beat_keeps_the_heartbeat_rule():
    assert registry.live({"heartbeat_at": 1_000}, 1_000 + registry.LIVE_MS) is True
    assert registry.live({"heartbeat_at": 1_000, "beat_at": 1_000}, 1_000 + registry.LIVE_MS) is True
    assert registry.live({"heartbeat_at": 0, "beat_at": 5}, 5) is False


def test_hives_lists_indexed_records_sorted_and_skips_missing(redis):
    names = ["zeta", "alpha", "mu", "kappa", "omega", "beta", "delta", "sigma"]
    for name in names:
        registry.update(redis, name, ["ui=yes"])
    redis.sadd(f"{registry.ROOT}:hives", "gone")
    assert [record["id"] for record in registry.hives(redis)] == sorted(names)


def test_cli_set_show_and_list(redis, monkeypatch, capsys):
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "now_ms", lambda: 100_000)
    assert cli.main(["set", "box", "ui=yes", "excluded=qa", "prefer=master:1", "max-agents=3"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["excluded"] == ["qa"]
    assert printed["max_agents"] == 3
    registry.update(redis, "pod", ["excluded=eng"])
    registry.beat(redis, "box", {"heartbeat_at": 50_000})
    assert cli.main(["show", "box"]) == 0
    assert json.loads(capsys.readouterr().out)["heartbeat_at"] == 50_000
    assert cli.main(["list"]) == 0
    assert capsys.readouterr().out == (
        "box\tname=swarm-master\tlive\tui=yes\tworkers=0 of 3 (cap 3)\texcluded=qa\theadroom=missing\trelease=unknown\n"
        "pod\tstale\tui=no\tworkers=0 of unknown (auto)\texcluded=eng\theadroom=missing\trelease=unknown\n"
    )


def test_cli_set_keep_leaves_stored_settings(redis, monkeypatch, capsys):
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    registry.update(redis, "box", ["max-agents=3"])
    assert cli.main(["set", "--keep", "box", "max-agents=9", "name=Pod"]) == 0
    assert json.loads(capsys.readouterr().out) == {**DEFAULT, "max_agents": 3, "name": "Pod"}
    assert cli.main(["set", "box", "max-agents=9"]) == 0
    assert json.loads(capsys.readouterr().out) == {**DEFAULT, "max_agents": 9, "name": "Pod"}


def test_cli_refusals_exit_one_with_the_reason(redis, monkeypatch, capsys):
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    assert cli.main(["set", "box", "prefer=master:1"]) == 1
    assert capsys.readouterr().err == "hive set refused: prefer names master, a role this hive excludes\n"
    assert cli.main(["show", "box"]) == 1
    assert capsys.readouterr().err == "hive show refused: no hive box\n"


def test_cli_now_ms_reads_the_wall_clock(monkeypatch):
    monkeypatch.setattr(cli.time, "time_ns", lambda: 7_000_000_999_999)
    assert cli.now_ms() == 7_000_000


def test_cli_set_takes_any_number_of_key_value_settings(redis, monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "300")
    parser = cli._parser()._subparsers._group_actions[0].choices["set"]
    assert parser.format_usage() == "usage: agentihooks hive set [-h] [--keep] [--reason REASON] id [key=value ...]\n"
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    assert cli.main(["set", "box"]) == 1
    assert capsys.readouterr().err == "hive set refused: hive set needs at least one setting\n"


def test_cli_set_keep_help_names_the_kept_settings(monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    parser = cli._parser()._subparsers._group_actions[0].choices["set"]
    keep = r"(?m)^  --keep +Leave max-agents, excluded, ui and ephemeral as stored$"
    assert re.search(keep, parser.format_help())


def test_cli_list_joins_excluded_with_commas(redis, monkeypatch, capsys):
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "now_ms", lambda: 0)
    registry.update(redis, "box", ["excluded=eng,ci"])
    assert cli.main(["list"]) == 0
    assert (
        capsys.readouterr().out
        == "box\tstale\tui=no\tworkers=0 of unknown (auto)\texcluded=eng,ci\theadroom=missing\trelease=unknown\n"
    )


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("SWARM_HIVE_ID", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    return tmp_path


def test_hive_id_prefers_the_environment(home, monkeypatch):
    (home / "installation.json").write_text(json.dumps({"hive_id": "seeded"}))
    monkeypatch.setenv("SWARM_HIVE_ID", "env-box")
    assert commands.hive_id() == "env-box"


def test_hive_id_is_seeded_from_the_installation_record(home):
    (home / "installation.json").write_text(json.dumps({"installation_id": "x", "hive_id": "seeded.box"}))
    assert commands.hive_id() == "seeded.box"


def test_hive_id_reads_the_default_home(tmp_path, monkeypatch):
    monkeypatch.delenv("SWARM_HIVE_ID", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_HOME", raising=False)
    monkeypatch.setattr(registry.Path, "home", lambda: tmp_path)
    (tmp_path / ".agentihooks").mkdir()
    (tmp_path / ".agentihooks" / "installation.json").write_text(json.dumps({"hive_id": "home-box"}))
    assert commands.hive_id() == "home-box"


@pytest.mark.parametrize(
    "content",
    [None, "not json", "[]", json.dumps({"installation_id": "x"}), json.dumps({"hive_id": 5}), '{"hive_id": "a:b"}'],
)
def test_hive_id_falls_back_to_the_hostname_without_a_seed(home, content):
    if content is not None:
        (home / "installation.json").write_text(content)
    assert commands.hive_id() == socket.gethostname()
    assert (home / "installation.json").exists() is (content is not None)


def test_an_existing_swarm_keeps_its_owner(home, monkeypatch):
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    installation(home)
    monkeypatch.setattr(lease, "now_ms", lambda saved: 1000)
    held = lease.acquire(store, "sw", socket.gethostname())
    assert lease.acquire(store, "sw", commands.hive_id()) == lease.Lease(held.owner, held.epoch, held.expires_at)
    assert lease.current(store, "sw").owner == socket.gethostname()


@pytest.mark.feature("hive-create-registers-name-and-repos")
def test_a_heartbeat_keeps_the_registered_repos_beside_the_reported_ones() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    registry.register(redis, "member-1", "swarm-hive-007", ["o/antoncore"])
    registered = registry.show(redis, "member-1")
    assert registered is not None
    assert (registered["id"], registered["name"], registered["repos"]) == (
        "member-1",
        "swarm-hive-007",
        ["o/antoncore"],
    )
    registry.beat(redis, "member-1", {"repos": ["/home/worker/dev/x", "o/x"], "heartbeat_at": 5})

    record = registry.show(redis, "member-1")
    assert record is not None
    assert (record["name"], record["repos"]) == ("swarm-hive-007", ["/home/worker/dev/x", "o/antoncore", "o/x"])
    assert [found["id"] for found in registry.hives(redis)] == ["member-1"]


def test_a_heartbeat_without_registered_repos_writes_the_reported_repos_as_given() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    registry.beat(redis, "member-2", {"repos": ["o/z", "o/a"], "heartbeat_at": 5})

    record = registry.show(redis, "member-2")
    assert record is not None and record["repos"] == ["o/z", "o/a"]
