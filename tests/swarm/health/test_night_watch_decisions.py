import pytest

from scripts.swarm.health import night_watch
from scripts.swarm.store import MANUAL_SCALING, RedisStore, SwarmConfig
from tests.swarm.test_night_watch import MINUTE, NOW, SLUG, STEP, Rig, enforce, run
from tests.swarm.test_night_watch import store as store

pytestmark = pytest.mark.unit


def _fresh(source: RedisStore) -> RedisStore:
    import fakeredis

    copy = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    copy.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, max_plan=0, scaling=MANUAL_SCALING))
    copy.update(SLUG, state="running", gates=source.config(SLUG).gates)
    return copy


def _passes(watched: RedisStore, stop: int) -> tuple[list[list[str]], list[dict]]:
    rig, actions, marks, at = Rig(), [], [], NOW
    while at <= stop:
        actions.append(run(watched, rig, at))
        marks.append(night_watch.read(watched, SLUG))
        at += STEP
    return actions, marks


@pytest.mark.feature("night-watch-decisions-deterministic")
def test_identical_snapshots_give_identical_watch_decisions_and_marks(store: RedisStore) -> None:
    enforce(store)
    first = _passes(store, NOW + 40 * MINUTE)
    second = _passes(_fresh(store), NOW + 40 * MINUTE)
    assert first == second
    assert any(first[0])


@pytest.mark.feature("night-watch-decisions-deterministic")
def test_an_empty_seat_leaves_respawn_and_alert_marks_capped_at_three_an_hour(store: RedisStore) -> None:
    enforce(store)
    _, marks = _passes(store, NOW + 40 * MINUTE)
    last = marks[-1]
    seat = last[night_watch.SEAT]
    assert last["at"] == NOW + 40 * MINUTE
    assert last["respawns"] == [NOW + 10 * MINUTE, NOW + 20 * MINUTE, NOW + 30 * MINUTE]
    assert (seat["since"], seat["respawned"], seat["raised"], seat["minutes"]) == (
        NOW,
        NOW + 30 * MINUTE,
        NOW + 10 * MINUTE,
        40,
    )
    assert night_watch.SPAWN not in last and night_watch.MERGE not in last


@pytest.mark.feature("night-watch-mark-generation")
def test_every_saved_pass_advances_the_mark_generation(store: RedisStore) -> None:
    enforce(store)
    _, marks = _passes(store, NOW + 4 * MINUTE)
    assert [mark["generation"] for mark in marks] == [1, 2, 3]
