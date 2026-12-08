import pytest

from scripts.inbox.seats import Occupancy, SeatRegistry, is_seat, seat_address


@pytest.fixture
def seats():
    import fakeredis

    return SeatRegistry(fakeredis.FakeRedis(decode_responses=True))


def test_a_seat_address_is_the_seat_at_the_swarm():
    assert seat_address("rig", "eng-1") == "eng-1@rig"
    assert is_seat("eng-1@rig")
    assert not is_seat("rig-eng-13")


def test_an_empty_seat_has_no_occupant_and_generation_zero(seats):
    assert seats.occupant("eng-1@rig") == Occupancy("", 0)


def test_each_new_occupant_bumps_the_generation(seats):
    assert seats.occupy("eng-1@rig", "rig-eng-1", at=10) == 1
    assert seats.occupy("eng-1@rig", "rig-eng-4", at=20) == 2
    assert seats.occupant("eng-1@rig") == Occupancy("rig-eng-4", 2)


def test_the_occupancy_history_keeps_every_generation(seats):
    for at, name in enumerate(("rig-eng-1", "rig-eng-4", "rig-eng-9")):
        seats.occupy("eng-1@rig", name, at=at)
    assert seats.history("eng-1@rig") == [
        {"generation": 1, "occupant": "rig-eng-1", "at": 0},
        {"generation": 2, "occupant": "rig-eng-4", "at": 1},
        {"generation": 3, "occupant": "rig-eng-9", "at": 2},
    ]


def test_a_note_joins_the_history_and_keeps_the_occupant(seats):
    seats.occupy("eng-1@rig", "rig-eng-1", at=1)
    seats.note("eng-1@rig", "promoted", "the master launch failed", 5)
    assert seats.history("eng-1@rig") == [
        {"generation": 1, "occupant": "rig-eng-1", "at": 1},
        {"generation": 1, "occupant": "rig-eng-1", "at": 5, "event": "promoted", "detail": "the master launch failed"},
    ]
    assert seats.occupant("eng-1@rig") == Occupancy("rig-eng-1", 1)


def test_seat_of_names_only_the_seat_a_session_still_holds(seats):
    seats.occupy("eng-1@rig", "rig-eng-1", at=1)
    assert seats.seat_of("rig-eng-1") == "eng-1@rig"
    seats.occupy("eng-1@rig", "rig-eng-4", at=2)
    assert seats.seat_of("rig-eng-1") == ""
    assert seats.seat_of("rig-eng-4") == "eng-1@rig"
    assert seats.seat_of("nobody") == ""


def test_a_seat_that_keeps_changing_refuses_after_bounded_attempts(seats):
    from scripts.inbox.seats import OCCUPY_ATTEMPTS, SeatError

    watch, calls = seats.watch, []

    def contended(pipe, address):
        seen = watch(pipe, address)
        calls.append(seen)
        seats.redis.hset(seats.key(address), "generation", seen.generation + 10)
        return seen

    seats.watch = contended
    with pytest.raises(SeatError):
        seats.occupy("eng-1@rig", "rig-eng-1", at=1)
    assert len(calls) == OCCUPY_ATTEMPTS and seats.history("eng-1@rig") == []


@pytest.mark.feature("inbox-addresses")
def test_occupy_indexes_each_seat_under_its_own_swarm(seats: SeatRegistry) -> None:
    from scripts.inbox.seats import PREFIX

    seats.occupy("master@rig", "rig-master-1", at=1)
    seats.occupy("eng-1@rig", "rig-eng-1", at=2)
    seats.occupy("eng-1@rig", "rig-eng-4", at=3)
    seats.occupy("eng-1@other", "other-eng-1", at=4)
    assert seats.swarm_seats("rig") == ["eng-1@rig", "master@rig"]
    assert seats.swarm_seats("other") == ["eng-1@other"]
    assert seats.swarm_seats("empty") == []
    assert seats.seat_index("rig") == f"{PREFIX}-index:rig"
    assert seats.redis.smembers(f"{PREFIX}-index:rig") == {"eng-1@rig", "master@rig"}


@pytest.mark.feature("inbox-addresses")
def test_occupy_indexes_a_seat_under_the_swarm_after_its_last_at_sign(seats: SeatRegistry) -> None:
    seats.occupy("lane@a@rig", "rig-lane-1", at=1)
    assert seats.swarm_seats("rig") == ["lane@a@rig"]
    assert seats.swarm_seats("a@rig") == []


def test_agent_seats_read_every_seat_at_once_and_page_the_legacy_scan(
    seats: SeatRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.seats import PREFIX
    from scripts.swarm.naming import NameRegistry

    names = NameRegistry(seats.redis)
    names.mint_code("rig", "rig", "/repo")
    minted = [names.next("rig", "eng") for _ in range(3)]
    seats.occupy("eng-1@rig", minted[0], at=1)
    seats.occupy("eng-2@rig", minted[2], at=2)
    seats.occupy("eng-3@rig", "rig-eng-9", at=3)
    scans, scan = [], seats.redis.scan_iter
    monkeypatch.setattr(seats.redis, "scan_iter", lambda **kw: scans.append(kw) or scan(**kw))
    get, mget, reads = seats.redis.get, seats.redis.mget, []
    monkeypatch.setattr(seats.redis, "get", lambda key: pytest.fail(key) if f"{PREFIX}-of:" in key else get(key))
    monkeypatch.setattr(seats.redis, "mget", lambda keys: reads.append(len(keys)) or mget(keys))
    assert seats.agent_seats("rig") == [("rig-eng-9", "eng-3@rig"), (minted[0], "eng-1@rig"), (minted[2], "eng-2@rig")]
    assert reads == [3, 4]
    assert seats.agent_names("rig") == ["rig-eng-9", minted[0], minted[2]]
    assert scans == [{"match": f"{PREFIX}-of:rig-*", "count": 1000}]


def test_the_legacy_names_are_scanned_once_and_seating_keeps_them_current(
    seats: SeatRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.seats import PREFIX

    seats.occupy("eng-1@rig", "rig-eng-1", at=1)
    seats.occupy("eng-1@other", "other-eng-1", at=1)
    assert seats.agent_seats("rig") == [("rig-eng-1", "eng-1@rig")]
    assert seats.agent_seats("other") == [("other-eng-1", "eng-1@other")]
    monkeypatch.setattr(seats.redis, "scan_iter", lambda **kw: pytest.fail(f"a second keyspace scan: {kw}"))
    seats.occupy("eng-2@rig", "rig-eng-2", at=2)
    seats.occupy("eng-1@rig", "rig-eng-1", at=3)
    assert seats.agent_seats("rig") == [("rig-eng-1", "eng-1@rig"), ("rig-eng-2", "eng-2@rig")]
    assert seats.agent_names("other") == ["other-eng-1"]
    assert seats.redis.get(f"{PREFIX}-legacy:rig:listed") == "1"
    assert seats.redis.smembers(f"{PREFIX}-legacy:rig") == {"rig-eng-1", "rig-eng-2"}


def test_a_legacy_name_whose_pointer_is_gone_leaves_the_listing(seats: SeatRegistry) -> None:
    from scripts.inbox.seats import PREFIX

    seats.occupy("eng-1@rig", "rig-eng-1", at=1)
    seats.occupy("eng-2@rig", "rig-eng-2", at=1)
    assert seats.agent_names("rig") == ["rig-eng-1", "rig-eng-2"]
    seats.redis.delete(f"{PREFIX}-of:rig-eng-2")
    assert seats.agent_seats("rig") == [("rig-eng-1", "eng-1@rig")]


@pytest.mark.feature("exits-sweep-unsettled-records")
def test_agent_seats_leave_out_matches_the_full_read_and_held_seats_its_seat_set(seats: SeatRegistry) -> None:
    from scripts.swarm.naming import NameRegistry

    names = NameRegistry(seats.redis)
    names.mint_code("rig", "rig", "/repo")
    eng = [names.next("rig", "eng", at=n) for n in range(1, 5)]
    ci, master = names.next("rig", "ci", at=5), names.next("rig", "master", at=6)
    seats.occupy("eng-1@rig", eng[0], at=1)
    seats.occupy("eng-2@rig", eng[1], at=2)
    seats.occupy("eng-5@rig", eng[1], at=3)
    seats.occupy("ci-1@rig", ci, at=4)
    seats.occupy("master@rig", master, at=5)
    seats.occupy("eng-3@rig", "rig-eng-9", at=6)
    seats.occupy("eng-4@rig", "rig-eng-7", at=7)
    names.alias("rig-eng-7", eng[2])
    seats.occupy("eng-4@rig", eng[2], at=8)
    names.retire(eng[0], at=9)
    full = seats.agent_seats("rig")
    assert {seat for _, seat in full} == {"eng-1@rig", "eng-3@rig", "eng-4@rig", "eng-5@rig", "ci-1@rig", "master@rig"}
    for leave_out in (set(), {eng[0]}, {"rig-eng-9", ci}, {"rig-eng-7", eng[3]}, {name for name, _ in full}):
        assert seats.agent_seats("rig", leave_out) == [pair for pair in full if pair[0] not in leave_out]
    assert seats.held_seats("rig") == {seat for _, seat in full}
    assert seats.held_seats("nobody") == set()


@pytest.mark.feature("exits-sweep-unsettled-records")
def test_agent_seats_skips_a_listed_name_without_a_record(seats: SeatRegistry) -> None:
    from scripts.swarm.naming import NameRegistry

    names = NameRegistry(seats.redis)
    code = names.mint_code("rig", "rig", "/repo")
    minted = names.next("rig", "eng", at=1)
    lost = f"engineer@{code}-0009"
    seats.redis.rpush(NameRegistry.key("names", code), lost)
    seats.occupy("eng-1@rig", minted, at=1)
    seats.occupy("eng-2@rig", lost, at=2)
    assert seats.agent_seats("rig") == [(minted, "eng-1@rig")]
    assert seats.agent_seats("rig", {minted}) == []


def test_exits_reads_every_recorded_exit_at_once(seats, monkeypatch):
    seats.record_exit("rig-eng-1", "eng-1@rig", "exited")
    mget = seats.redis.mget
    monkeypatch.setattr(seats.redis, "get", lambda key: pytest.fail(f"a read per exit: {key}"))
    monkeypatch.setattr(seats.redis, "mget", lambda keys: mget(keys) if keys else pytest.fail("an empty MGET"))
    assert seats.exits(["rig-eng-1", "rig-eng-2"]) == {
        "rig-eng-1": {"seat": "eng-1@rig", "reason": "exited", "generation": 0},
        "rig-eng-2": {},
    }
    assert seats.exits([]) == {}
    assert seats.agent_seats("nobody") == []


def test_the_first_exit_of_an_occupancy_stands_and_a_new_occupancy_records_its_own(seats):
    seats.occupy("eng-1@rig", "rig-eng-1", 1)
    seats.record_exit("rig-eng-1", "eng-1@rig", "stopped")
    seats.record_exit("rig-eng-1", "", "exited")
    assert seats.exit_of("rig-eng-1") == {"seat": "eng-1@rig", "reason": "stopped", "generation": 1}
    seats.occupy("eng-1@rig", "rig-eng-1", 2)
    seats.record_exit("rig-eng-1", "", "finished its task and exited")
    assert seats.exit_of("rig-eng-1") == {"seat": "", "reason": "finished its task and exited", "generation": 2}


def test_a_life_has_left_its_seat_only_for_the_occupancy_it_exited(seats):
    seats.occupy("eng-1@rig", "rig-eng-1", 1)
    assert not seats.left("rig-eng-1", "eng-1@rig")
    seats.record_exit("rig-eng-1", "eng-1@rig", "stopped")
    assert seats.left("rig-eng-1", "eng-1@rig")
    seats.occupy("eng-1@rig", "rig-eng-1", 2)
    assert not seats.left("rig-eng-1", "eng-1@rig")
