from dataclasses import replace
from unittest.mock import Mock

import pytest

from scripts.swarm import idle, master_fallback, master_start
from scripts.swarm_v2 import stand_in
from tests.swarm.test_stand_in_round import FRONT, SECOND, Round, leaves, succeeds
from tests.swarm.test_stand_in_round import patient_steps as patient_steps
from tests.swarm.test_stand_in_round import play as play
from tests.swarm.test_stand_in_round import store as store

pytestmark = [pytest.mark.unit, pytest.mark.feature("front-seat-empty-passes-duties")]


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_an_empty_front_on_a_beating_hive_passes_duties_once_after_the_configured_grace(play: Round) -> None:
    play.store.update("sw", master_move_grace=17)
    question = play.open_mail(FRONT)
    leaves(play, play.front)
    play.fail_over()
    play.after(16_999)
    play.fail_over()
    assert play.record().epoch == 0
    play.after(1)
    play.fail_over()
    assert play.acting() == SECOND
    assert play.record().reason == "empty seat"
    epoch = play.record().epoch
    play.fail_over()
    assert play.record().epoch == epoch
    assert len(play.told(SECOND)) == 1
    note = play.told(SECOND)[0]
    assert note.index("repair") < note.index("crons")
    assert "next" in note and "login" in note and "run out" in note
    assert play.open_mail("operator") == []
    assert question == []
    play.nothing_moved()


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_one_launch_without_a_hook_passes_the_duties_at_its_deadline(play: Round) -> None:
    leaves(play, play.front)
    launched = succeeds(play, play.front, "starting")
    master_start.begin(play.store, "sw", launched.name, {}, play.now.ms)
    play.fail_over()
    play.after(master_start.DEADLINE_MS - 1)
    play.fail_over()
    assert play.record().epoch == 0
    play.after(1)
    play.fail_over()
    assert play.acting() == SECOND
    assert play.record().reason == "empty seat"
    assert play.open_mail("operator") == []


@pytest.mark.parametrize("wait", [30_000, 120_000, 300_000])
@pytest.mark.feature("front-seat-empty-passes-duties")
def test_a_first_hook_before_or_at_the_takeover_keeps_the_front_duties(play: Round, wait: int) -> None:
    leaves(play, play.front)
    play.fail_over()
    launched = succeeds(play, play.front, "starting")
    play.after(wait)
    play.on["root"].append(launched)
    play.beat()
    play.fail_over()
    assert play.acting() == FRONT
    assert play.record().epoch == 0
    assert play.told(SECOND) == []


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_the_first_returning_hook_returns_the_duties_without_waiting_for_a_second_hive_beat(play: Round) -> None:
    leaves(play, play.front)
    play.fail_over()
    play.after(300_000)
    play.fail_over()
    assert play.acting() == SECOND
    launched = succeeds(play, play.front, "starting")
    play.on["root"].append(launched)
    play.after(1)
    stand_in.give_back("sw", play.store.config("sw"), play.store, play.runtime, play.now.ms)
    play.one_acts()
    assert play.acting() == FRONT
    assert len(stand_in.history(play.store.redis, "sw")) == 2


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_a_handoff_inside_the_grace_resets_the_next_empty_interval(play: Round) -> None:
    leaves(play, play.front)
    play.fail_over()
    play.after(60_000)
    successor = succeeds(play, play.front)
    play.on["root"].append(successor)
    play.beat()
    play.fail_over()
    leaves(play, successor)
    play.fail_over()
    play.after(299_999)
    play.fail_over()
    assert play.record().epoch == 0
    play.after(1)
    play.fail_over()
    assert play.acting() == SECOND


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_with_no_second_live_master_the_automation_fallback_starts_after_the_same_grace(play: Round) -> None:
    leaves(play, play.front)
    leaves(play, play.second)
    play.store.update("sw", master_move_grace=17)
    down: dict[str, int] = {}
    starts: list[str] = []

    def launch(slug: str) -> int:
        starts.append(slug)
        return 42

    def check() -> list[str]:
        return master_fallback.check(
            play.store, {master_fallback.SWARMS: "sw"}, play.runtime.live_names, play.now.ms, down, launch
        )

    assert check() == []
    play.after(16_999)
    assert check() == []
    play.after(1)
    assert len(check()) == 1
    assert starts == ["sw"]
    assert check() == []
    assert play.record().epoch == 0


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_a_master_report_without_its_first_hook_does_not_hide_the_failed_launch(play: Round) -> None:
    leaves(play, play.front)
    launched = succeeds(play, play.front, "starting")
    play.on["root"].append(launched)
    play.after(master_start.DEADLINE_MS)
    play.store.redis.delete(idle.key("sw", "heartbeat", launched.name))
    play.store.put_agent("sw", replace(launched, state="working"))
    play.fail_over()
    assert play.acting() == SECOND


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_a_failed_launch_revokes_the_still_valid_cached_front_lease(play: Round) -> None:
    from scripts.swarm_v2 import lease_file

    leaves(play, play.front)
    launched = succeeds(play, play.front, "starting")
    play.on["root"].append(launched)
    play.fail_over()
    play.after(master_start.DEADLINE_MS)
    play.store.redis.delete(idle.key("sw", "heartbeat", launched.name))
    cached = lease_file.read("sw")
    assert cached is not None and cached.acting == FRONT and lease_file.holds(cached)
    play.fail_over()
    assert play.acting() == SECOND
    assert not stand_in.may_act_here("sw").may
    assert lease_file.read("sw") == cached


@pytest.mark.parametrize(("hive", "state"), [("root", "working"), ("spare", "starting")])
@pytest.mark.feature("front-seat-empty-passes-duties")
def test_no_qualified_stand_in_starts_automation_after_the_grace(play: Round, hive: str, state: str) -> None:
    leaves(play, play.front)
    leaves(play, play.second)
    before = replace(play.second, hive=hive, runtime_target={**play.second.runtime_target, "host_id": hive})
    other = succeeds(play, before, state)
    play.on[hive].append(other)
    play.beat()
    play.store.update("sw", master_move_grace=17)
    down: dict[str, int] = {}
    launch = Mock(return_value=42)

    def check() -> list[str]:
        return master_fallback.check(
            play.store, {master_fallback.SWARMS: "sw"}, play.runtime.live_names, play.now.ms, down, launch
        )

    assert check() == []
    play.after(16_999)
    assert check() == []
    play.after(1)
    assert len(check()) == 1
    launch.assert_called_once_with("sw")
    assert check() == []


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_a_missed_front_hook_does_not_shorten_the_automation_grace(play: Round) -> None:
    leaves(play, play.front)
    leaves(play, play.second)
    launched = succeeds(play, play.front, "starting")
    play.on["root"].append(launched)
    down: dict[str, int] = {}
    launch = Mock(return_value=42)
    grace_ms = play.store.config("sw").master_move_grace * 1000

    def after(ms: int) -> None:
        play.after(ms)
        play.store.redis.delete(idle.key("sw", "heartbeat", launched.name))

    def check() -> list[str]:
        return master_fallback.check(
            play.store, {master_fallback.SWARMS: "sw"}, play.runtime.live_names, play.now.ms, down, launch
        )

    after(0)
    assert check() == []
    after(master_start.DEADLINE_MS)
    assert check() == []
    after(grace_ms - master_start.DEADLINE_MS - 1)
    assert check() == []
    after(1)
    assert len(check()) == 1
    launch.assert_called_once_with("sw")
    assert check() == []


@pytest.mark.parametrize("state", ["starting", "working"])
@pytest.mark.parametrize("reported", [False, True])
@pytest.mark.feature("front-seat-empty-passes-duties")
def test_a_front_launch_inside_its_deadline_prevents_a_second_fallback(play: Round, state: str, reported: bool) -> None:
    leaves(play, play.front)
    leaves(play, play.second)
    play.store.update("sw", master_move_grace=17)
    down: dict[str, int] = {}
    launch = Mock(return_value=42)

    def check() -> list[str]:
        return master_fallback.check(
            play.store, {master_fallback.SWARMS: "sw"}, play.runtime.live_names, play.now.ms, down, launch
        )

    assert check() == []
    play.after(17_000)
    assert len(check()) == 1
    front = succeeds(play, play.front, state)
    if reported:
        play.on["root"].append(front)

    for elapsed in (0, master_start.DEADLINE_MS - 1):
        play.after(elapsed)
        play.store.redis.delete(idle.key("sw", "heartbeat", front.name))
        assert check() == []
    launch.assert_called_once_with("sw")


@pytest.mark.feature("front-seat-empty-passes-duties")
def test_the_fresh_check_detects_an_empty_front_that_never_passes_duties(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import front_seat_empty_passes_duties

    assert front_seat_empty_passes_duties.checked()
    monkeypatch.setattr(stand_in, "candidate", lambda *_args, **_kwargs: None)
    assert not front_seat_empty_passes_duties.checked()
