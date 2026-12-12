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


@pytest.mark.feature("night-watch-decisions-deterministic")
@pytest.mark.parametrize("source", ["spawn", "merge"])
@pytest.mark.parametrize(
    "mode,episode,alerts",
    [
        ("enforce", {}, True),
        ("observe", {}, True),
        ("off", {}, False),
        ("enforce", {"raised": True}, False),
        ("observe", {"raised": True}, False),
        ("off", {"raised": True}, False),
        ("enforce", {"logged": True}, True),
        ("observe", {"logged": True}, False),
        ("off", {"logged": True}, False),
    ],
)
def test_decisions_preserve_alert_suppression_and_exact_mail_actions(
    source: str, mode: str, episode: dict[str, bool], alerts: bool
) -> None:
    from copy import deepcopy

    from scripts.tick import night_watch as decisions

    snapshot = {
        "slug": SLUG,
        "now_ms": NOW,
        "marks": {
            "at": NOW,
            "generation": 9,
            source: {"since": NOW - 30 * MINUTE, "launch": 0, "kinds": ["merge stall"], **episode},
        },
        "mode": mode,
        "running": True,
        "sleeping": False,
        "seat_clear": True,
        "seat_reason": "",
        "waiting": 1 if source == "spawn" else 0,
        "launch": 0,
        "hold": ("host room", "host full"),
        "merge": (
            [{"kind": "merge stall", "summary": "Queue is stalled", "evidence": ["Queue length: 3"]}]
            if source == "merge"
            else []
        ),
        "seats": [("boss", 4)],
    }
    original = deepcopy(snapshot)
    result = decisions.decide(snapshot)
    expected = []
    if alerts:
        text = (
            "Swarm sw has had 1 ready tasks and no agent launch for 30 minutes, held by host room: host full"
            if source == "spawn"
            else "Swarm sw dev merges are stuck: Queue is stalled. Queue length: 3"
        )
        expected = [("alert", source, text)]
        if source == "merge":
            expected.append(("mail", text, "Queue is stalled"))
    assert result["actions"] == expected
    assert result["generation"] == 9
    assert result["seats"] == [("boss", 4)]
    assert result["state"][source].items() >= episode.items()
    assert snapshot == original
