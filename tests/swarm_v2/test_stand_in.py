"""One record per swarm says which master seat acts as front door; with none open the front door itself acts."""

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm_v2 import front_door, masters, stand_in
from tests.swarm.test_master_hive_failover import NOW, SILENT, hive, seated
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit

FRONT, SECOND, THIRD = "master@sw", "master-2@sw", "master-3@sw"
TO_SECOND, TO_THIRD = stand_in.Candidate(SECOND, "spare"), stand_in.Candidate(THIRD, "third")


def opened(swarm: RedisStore, epoch: int = 0, to: stand_in.Candidate = TO_SECOND) -> bool:
    return stand_in.open_record(swarm.redis, "sw", epoch, to, "root", "root is silent", NOW)


def three_masters(swarm: RedisStore, second: str = "spare", third: str = "third") -> list[AgentRecord]:
    hive(swarm, "root", SILENT)
    hive(swarm, "spare")
    hive(swarm, "third")
    masters.MasterSeats(swarm.redis).set_count("sw", 3)
    return [seated(swarm, on="root"), seated(swarm, "master-2", on=second), seated(swarm, "master-3", on=third)]


def candidate(swarm: RedisStore, *listed: str) -> stand_in.Candidate | None:
    return stand_in.candidate(swarm, replace(swarm.config("sw"), master_hives=[*listed]), NOW)


@pytest.mark.feature("stand-in-record")
def test_with_no_record_the_front_door_acts_and_holds_keeps_its_meaning(store: RedisStore) -> None:  # noqa: F811
    assert stand_in.acting_seat(store.redis, "sw") == FRONT
    assert [stand_in.acts(store.redis, "sw", seat) for seat in ("", FRONT, SECOND)] == [True, True, False]
    assert stand_in.current(store.redis, "sw") == stand_in.StandIn()
    opened(store)
    assert [front_door.holds("sw", seat) for seat in ("", FRONT, SECOND)] == [True, True, False]


@pytest.mark.feature("stand-in-record")
def test_an_open_record_names_the_one_seat_that_acts(store: RedisStore) -> None:  # noqa: F811
    assert opened(store)
    assert stand_in.current(store.redis, "sw") == stand_in.StandIn(
        SECOND, "spare", "root", 1, stand_in.ACTING, NOW, NOW, "root is silent"
    )
    assert stand_in.acting_seat(store.redis, "sw") == SECOND
    acting = [seat for seat in ("", FRONT, SECOND, THIRD) if stand_in.acts(store.redis, "sw", seat)]
    assert acting == [SECOND]
    assert stand_in.acting_seat(store.redis, "other") == "master@other"


@pytest.mark.feature("stand-in-record")
def test_of_two_opens_at_one_epoch_one_wins(store: RedisStore) -> None:  # noqa: F811
    assert [opened(store), opened(store, to=TO_THIRD)] == [True, False]
    assert stand_in.acting_seat(store.redis, "sw") == SECOND
    assert not opened(store, 1, TO_THIRD)


@pytest.mark.feature("stand-in-record")
def test_openers_at_the_same_moment_leave_one_winner_and_one_line(store: RedisStore) -> None:  # noqa: F811
    with ThreadPoolExecutor(8) as pool:
        won = [*pool.map(lambda _: opened(store), range(8))]
    assert won.count(True) == 1
    assert stand_in.current(store.redis, "sw").epoch == 1
    assert len(stand_in.history(store.redis, "sw")) == 1


@pytest.mark.feature("stand-in-record")
def test_every_write_is_one_request_so_no_other_writer_fits_inside(store: RedisStore) -> None:  # noqa: F811
    server: Any = store.redis.server
    writes: list[Callable[[], bool]] = [
        lambda: opened(store),
        lambda: stand_in.pass_on(store.redis, "sw", 1, TO_THIRD, NOW),
        lambda: stand_in.mark_returning(store.redis, "sw", 2),
        lambda: stand_in.close_record(store.redis, "sw", 3, NOW),
    ]
    for write in writes:
        before = server.requests
        assert write()
        assert server.requests == before + 1


@pytest.mark.feature("stand-in-record")
def test_a_stale_epoch_changes_nothing(store: RedisStore) -> None:  # noqa: F811
    opened(store)
    stand_in.pass_on(store.redis, "sw", 1, TO_THIRD, NOW + 1)
    before = stand_in.current(store.redis, "sw"), stand_in.history(store.redis, "sw")
    assert not stand_in.close_record(store.redis, "sw", 1, NOW + 2)
    assert not stand_in.pass_on(store.redis, "sw", 1, TO_SECOND, NOW + 2)
    assert not stand_in.mark_returning(store.redis, "sw", 1)
    assert (stand_in.current(store.redis, "sw"), stand_in.history(store.redis, "sw")) == before


@pytest.mark.feature("stand-in-record")
def test_the_epoch_outlives_a_close_so_an_old_writer_never_wins(store: RedisStore) -> None:  # noqa: F811
    opened(store)
    assert stand_in.close_record(store.redis, "sw", 1, NOW + 5)
    assert stand_in.current(store.redis, "sw") == stand_in.StandIn(epoch=2, since=NOW + 5)
    assert stand_in.acting_seat(store.redis, "sw") == FRONT
    assert not opened(store, 0)
    assert opened(store, 2)
    assert not stand_in.close_record(store.redis, "sw", 1, NOW + 6)
    assert stand_in.current(store.redis, "sw").epoch == 3


@pytest.mark.feature("stand-in-record")
def test_only_an_open_record_is_passed_marked_or_closed(store: RedisStore) -> None:  # noqa: F811
    assert not stand_in.pass_on(store.redis, "sw", 0, TO_SECOND, NOW)
    assert not stand_in.mark_returning(store.redis, "sw", 0)
    assert not stand_in.close_record(store.redis, "sw", 0, NOW)
    assert stand_in.history(store.redis, "sw") == []


@pytest.mark.feature("stand-in-record")
def test_the_stand_in_acts_until_the_close_while_the_duties_return(store: RedisStore) -> None:  # noqa: F811
    opened(store)
    assert stand_in.mark_returning(store.redis, "sw", 1)
    assert not stand_in.mark_returning(store.redis, "sw", 2)
    record = stand_in.current(store.redis, "sw")
    assert (record.state, record.epoch, stand_in.acting_seat(store.redis, "sw")) == (stand_in.RETURNING, 2, SECOND)
    assert stand_in.pass_on(store.redis, "sw", 2, TO_THIRD, NOW + 9)
    assert stand_in.current(store.redis, "sw") == stand_in.StandIn(
        THIRD, "third", "root", 3, stand_in.ACTING, NOW, NOW + 9, "root is silent"
    )


@pytest.mark.feature("stand-in-record")
def test_the_history_says_who_acted_from_when_and_where(store: RedisStore) -> None:  # noqa: F811
    opened(store)
    stand_in.pass_on(store.redis, "sw", 1, TO_THIRD, NOW + 1)
    stand_in.mark_returning(store.redis, "sw", 2)
    stand_in.close_record(store.redis, "sw", 3, NOW + 2)
    assert stand_in.history(store.redis, "sw") == [
        {"seat": SECOND, "hive": "spare", "epoch": 1, "at": NOW},
        {"seat": THIRD, "hive": "third", "epoch": 2, "at": NOW + 1},
        {"seat": FRONT, "hive": "root", "epoch": 4, "at": NOW + 2},
    ]


@pytest.mark.feature("stand-in-record")
def test_the_history_keeps_its_newest_lines(  # noqa: F811
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stand_in, "HISTORY_KEPT", 3)
    opened(store)
    for epoch in range(1, 6):
        stand_in.pass_on(store.redis, "sw", epoch, TO_THIRD, NOW + epoch)
    assert [line["epoch"] for line in stand_in.history(store.redis, "sw")] == [4, 5, 6]


@pytest.mark.feature("stand-in-record")
def test_the_lowest_numbered_live_master_on_another_beating_hive_stands_in(store: RedisStore) -> None:  # noqa: F811
    three_masters(store)
    assert candidate(store, "root", "spare") == TO_SECOND
    assert candidate(store) == TO_SECOND


@pytest.mark.feature("stand-in-record")
@pytest.mark.parametrize("second", ["root", "quiet", "unknown", ""])
def test_a_seat_on_the_silent_hive_or_on_none_that_beats_is_skipped(store: RedisStore, second: str) -> None:  # noqa: F811
    hive(store, "quiet", SILENT)
    three_masters(store, second=second)
    assert candidate(store, "root") == TO_THIRD


@pytest.mark.feature("stand-in-record")
def test_a_seat_on_the_home_hive_is_skipped_while_that_hive_beats(store: RedisStore) -> None:  # noqa: F811
    three_masters(store, second="root")
    hive(store, "root")
    assert candidate(store, "root") == TO_THIRD


@pytest.mark.feature("stand-in-record")
@pytest.mark.parametrize("change", [{"state": "finished"}, {"state": "starting"}, {"input_prompt": "login"}])
def test_a_seat_with_no_working_master_is_skipped(store: RedisStore, change: dict[str, str]) -> None:  # noqa: F811
    second = three_masters(store)[1]
    store.put_agent("sw", replace(second, **change))
    assert candidate(store, "root") == TO_THIRD


@pytest.mark.feature("stand-in-record")
def test_a_seat_whose_session_its_hive_no_longer_reports_is_skipped(store: RedisStore) -> None:  # noqa: F811
    from scripts.hive import reports

    _, second, third = three_masters(store)
    store.put_agent("sw", replace(second, launched_at=1))
    for name, listed in (("spare", ["another"]), ("third", [third.name])):
        store.redis.set(reports.key(name), json.dumps({"names": listed, "observed_at": NOW}))
    assert candidate(store, "root") == TO_THIRD


@pytest.mark.feature("stand-in-record")
def test_nobody_stands_in_for_a_front_door_that_works_on_another_hive(store: RedisStore) -> None:  # noqa: F811
    hive(store, "root", SILENT)
    hive(store, "spare")
    hive(store, "third")
    masters.MasterSeats(store.redis).set_count("sw", 2)
    seated(store, on="spare")
    seated(store, "master-2", on="third")
    assert candidate(store, "root") is None


@pytest.mark.feature("stand-in-record")
def test_nobody_stands_in_with_no_live_master_or_no_known_home(store: RedisStore) -> None:  # noqa: F811
    assert candidate(store) is None
    three_masters(store, second="root", third="root")
    assert candidate(store, "root") is None


@pytest.mark.feature("stand-in-record")
def test_home_is_the_first_listed_hive_else_the_last_hive_of_the_front_door(store: RedisStore) -> None:  # noqa: F811
    config = store.config("sw")
    assert stand_in.home(store, config) == ""
    front = three_masters(store)[0]
    assert stand_in.home(store, replace(config, master_hives=["vm", "root"])) == "vm"
    assert stand_in.home(store, config) == "root"
    store.put_agent("sw", replace(front, state="finished"))
    assert stand_in.home(store, config) == "root"


@pytest.mark.feature("stand-in-record")
def test_an_open_record_keeps_its_home_when_the_list_changes(store: RedisStore) -> None:  # noqa: F811
    three_masters(store)
    opened(store)
    assert stand_in.home(store, replace(store.config("sw"), master_hives=["third"])) == "root"


@pytest.mark.feature("stand-in-record")
def test_the_command_prints_the_acting_seat_its_epoch_and_since_when(
    store: RedisStore,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = cli.build_parser().parse_args(["sw", "acting"])

    def said() -> str:
        args.handler(store, args)
        return capsys.readouterr().out

    assert said() == "acting seat  master@sw  epoch 0  no stand in was ever open\n"
    opened(store)
    assert said() == "acting seat  master-2@sw  epoch 1  since 1970-01-01 02:46 UTC  stands in for hive root\n"
    stand_in.mark_returning(store.redis, "sw", 1)
    assert said().endswith("stands in for hive root, the duties are returning\n")
    stand_in.close_record(store.redis, "sw", 2, NOW + 60_000)
    assert said() == "acting seat  master@sw  epoch 3  since 1970-01-01 02:47 UTC\n"


@pytest.mark.feature("stand-in-record")
def test_swarm_status_shows_the_line_only_while_a_record_is_open(
    store: RedisStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.swarm.test_status_member_reads import swarm

    shown = swarm(monkeypatch, 3)

    def lines() -> list[str]:
        capsys.readouterr()
        cli.cmd_status(shown, SimpleNamespace(slug="sw", json=False))
        return [line for line in capsys.readouterr().out.splitlines() if line.startswith("acting seat")]

    assert lines() == []
    opened(shown)
    assert lines() == [stand_in.line(shown.redis, "sw")]
    stand_in.close_record(shown.redis, "sw", 1, NOW)
    assert lines() == []


@pytest.mark.feature("stand-in-record")
def test_the_record_leaves_with_its_swarm(store: RedisStore) -> None:  # noqa: F811
    opened(store)
    store.remove("sw")
    assert stand_in.current(store.redis, "sw") == stand_in.StandIn()
    assert stand_in.history(store.redis, "sw") == []


@pytest.mark.feature("stand-in-record")
def test_the_live_check_plays_a_stand_in_and_fails_once_an_old_epoch_wins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.feature_checks import stand_in_record
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["stand-in-record"] is stand_in_record.one_acts
    assert stand_in_record.main() == 0
    write = stand_in._write

    def blind(redis: Any, slug: str, epoch: int, states: tuple[str, ...], change: Any) -> bool:
        return write(redis, slug, stand_in.current(redis, slug).epoch, ("", *states), change)

    monkeypatch.setattr(stand_in, "_write", blind)
    assert stand_in_record.main() == 1
    assert "FAIL" in capsys.readouterr().out
