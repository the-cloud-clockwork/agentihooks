import json
from typing import Any

import pytest

from scripts.inbox.seats import SCAN_PAGE, SeatMemory
from scripts.swarm import cli
from tests.helpers.seat import seat_agent
from tests.swarm.test_cli import env as env


def run(*argv: str) -> int:
    return cli.main(list(argv))


def seed(store: Any, seat: str, notes: list[dict[str, Any]]) -> None:
    memory = SeatMemory(store.redis)
    store.redis.rpush(memory.key(seat, "learned"), *(json.dumps(note) for note in notes))


@pytest.mark.feature("swarm-learned-cap")
def test_below_cap_preserves_history_and_source_numbers(env: tuple[Any, Any, Any]) -> None:
    store, _, _ = env
    seat = "eng-1@sw"
    SeatMemory(store.redis).learn(seat, "old", "first", 1, "data")
    SeatMemory(store.redis).learn(seat, "old", "canon", 2, "canon")
    store.memory.retire(seat, 1, "master", "obsolete", 3)
    before = store.memory.learned(seat)
    SeatMemory(store.redis).learn(seat, "new", "newest", 4, "insight")
    assert store.memory.learned(seat) == [
        *before,
        {"occupant": "new", "text": "newest", "at": 4, "maturity": "insight", "ends_at": 4 + 7 * 86_400_000},
    ]
    assert [(note["number"], note["text"]) for note in store.memory.scoped("sw", seat)] == [
        (2, "canon"),
        (3, "newest"),
    ]


@pytest.mark.feature("swarm-learned-cap")
def test_default_cap_retires_the_first_of_201_notes(env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, _ = env
    monkeypatch.delenv("AGENTIHOOKS_SEAT_LEARNED_CAP", raising=False)
    seat = "eng-1@sw"
    seed(store, seat, [{"occupant": "old", "text": str(i), "at": i} for i in range(200)])
    SeatMemory(store.redis).learn(seat, "new", "newest", 300)
    notes = store.memory.learned(seat)
    assert len(notes) == 201
    assert notes[0]["retired"]["by"] == "cap"
    assert "200" in notes[0]["retired"]["reason"]
    assert notes[0]["retired"]["at"] == 300
    assert all("retired" not in note for note in notes[1:])


@pytest.mark.feature("swarm-learned-cap")
def test_cap_counts_only_active_non_canon_and_keeps_ordinals(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "2")
    seat = "eng-1@sw"
    retired = {"by": "master", "reason": "obsolete", "at": 9}
    original = [
        {"text": "legacy", "at": 90},
        {"text": "canon one", "maturity": "canon", "at": 1},
        {"text": "retired", "retired": retired},
        {"text": "insight", "maturity": "insight", "at": 0},
        {"text": "canon two", "maturity": "canon"},
        {"text": "data", "maturity": "data"},
    ]
    seed(store, seat, original)
    SeatMemory(store.redis).learn(seat, "new", "newest", 100)
    notes = store.memory.learned(seat)
    assert [i for i, note in enumerate(notes, 1) if "retired" in note] == [1, 3, 4]
    assert notes[2]["retired"] == retired
    for index in (0, 3):
        assert notes[index]["retired"]["by"] == "cap"
        assert "2" in notes[index]["retired"]["reason"]
        assert notes[index]["retired"]["at"] == 100
    assert [(note["number"], note["text"]) for note in store.memory.scoped("sw", seat)] == [
        (2, "canon one"),
        (5, "canon two"),
        (6, "data"),
        (7, "newest"),
    ]


@pytest.mark.feature("swarm-learned-cap")
def test_zero_cap_retires_the_incoming_note_but_keeps_canon(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "0")
    SeatMemory(store.redis).learn("eng-1@sw", "old", "canon", 1, "canon")
    SeatMemory(store.redis).learn("eng-1@sw", "new", "data", 2, "data")
    notes = store.memory.learned("eng-1@sw")
    assert "retired" not in notes[0]
    assert notes[1]["retired"]["at"] == 2
    assert [(note["number"], note["text"]) for note in store.memory.scoped("sw", "eng-1@sw")] == [(1, "canon")]


@pytest.mark.feature("swarm-learned-cap")
@pytest.mark.parametrize("caller", ["master@a1b2c3-0001", "operator"])
def test_prune_covers_historical_seats_once_without_touching_other_swarms(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], caller: str
) -> None:
    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    notes = [{"text": "old"}, {"text": "canon", "maturity": "canon"}, {"text": "new"}]
    for seat in ("eng-9@sw", "master@sw", "ci-1@other"):
        seed(store, seat, notes)
    monkeypatch.setattr(cli, "now_ms", lambda: 1234)
    capsys.readouterr()
    assert run("sw", "--as", caller, "learned", "--prune") == 0
    assert json.loads(capsys.readouterr().out) == {"retired": {"eng-9@sw": 1, "master@sw": 1}}
    for seat in ("eng-9@sw", "master@sw"):
        kept = store.memory.learned(seat)
        assert kept[0]["retired"] == {"by": "cap", "reason": "AGENTIHOOKS_SEAT_LEARNED_CAP=1", "at": 1234}
        assert "retired" not in kept[1] and "retired" not in kept[2]
    assert all("retired" not in note for note in store.memory.learned("ci-1@other"))
    before = {seat: store.memory.learned(seat) for seat in ("eng-9@sw", "master@sw")}
    assert run("sw", "--as", caller, "learned", "--prune", "--maturity", "note") == 0
    assert json.loads(capsys.readouterr().out) == {"retired": {"eng-9@sw": 0, "master@sw": 0}}
    assert {seat: store.memory.learned(seat) for seat in before} == before


@pytest.mark.feature("swarm-learned-cap")
@pytest.mark.parametrize("caller", ["engineer@a1b2c3-0001", "engineer@unknown-0001"])
def test_prune_refuses_workers_and_unknown_callers_before_writes(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], caller: str
) -> None:
    store, ledger, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    seat_agent(store, ledger, "sw", "t1")
    seed(store, "eng-1@sw", [{"text": "old"}, {"text": "new"}])
    before = store.memory.learned("eng-1@sw")
    capsys.readouterr()
    assert run("sw", "--as", caller, "learned", "--prune") == 1
    assert capsys.readouterr().err == "swarm: only the master or the operator prunes learned notes\n"
    assert store.memory.learned("eng-1@sw") == before


@pytest.mark.feature("swarm-learned-cap")
def test_learning_retries_concurrent_promotion_and_append(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    seat = "eng-1@sw"
    seed(store, seat, [{"text": "promoted"}, {"text": "old"}])
    factory = store.redis.pipeline
    attempts = []

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = factory(*args, **kwargs)
        original_execute = pipe.execute

        def execute(*values: Any, **options: Any) -> Any:
            attempts.append(1)
            if len(attempts) == 1:
                store.memory.promote(seat, 1, "canon", "master", "still applies", 2)
                seed(store, seat, [{"text": "concurrent"}])
            return original_execute(*values, **options)

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", pipeline)
    SeatMemory(store.redis).learn(seat, "new", "newest", 3)
    assert len(attempts) == 2
    notes = store.memory.learned(seat)
    assert len(notes) == 4
    assert notes[0]["maturity"] == "canon" and "retired" not in notes[0]
    assert "retired" in notes[1] and "retired" in notes[2]
    assert notes[3]["text"] == "newest" and "retired" not in notes[3]
    assert store.redis.smembers(store.memory.learned_index("sw")) == {seat}


@pytest.mark.feature("swarm-learned-cap")
def test_prune_rejects_note_text_without_writing(env: tuple[Any, Any, Any], capsys: pytest.CaptureFixture[str]) -> None:
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    seed(store, "master@sw", [{"text": "kept"}])
    before = store.memory.learned("master@sw")
    capsys.readouterr()
    assert run("sw", "--as", "master@a1b2c3-0001", "learned", "unexpected note", "--prune") == 1
    assert capsys.readouterr().err == "swarm: learned --prune does not take a note\n"
    assert store.memory.learned("master@sw") == before


@pytest.mark.feature("swarm-learned-cap")
@pytest.mark.parametrize("discovery_state", ["listed", "claim"])
def test_prune_discovers_unindexed_seats_despite_cached_or_claimed_scans(
    env: tuple[Any, Any, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    discovery_state: str,
) -> None:
    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    index = store.memory.learned_index("sw")
    store.redis.set(f"{index}:{discovery_state}", 1, ex=30)
    seed(store, "eng-9@sw", [{"text": "old"}, {"text": "new"}])
    seed(store, "invalid:nested@sw", [{"text": "unrelated"}, {"text": "unrelated"}])
    capsys.readouterr()
    assert run("sw", "--as", "master@a1b2c3-0001", "learned", "--prune") == 0
    assert json.loads(capsys.readouterr().out) == {"retired": {"eng-9@sw": 1}}
    assert "retired" in store.memory.learned("eng-9@sw")[0]
    assert all("retired" not in note for note in store.memory.learned("invalid:nested@sw"))


@pytest.mark.feature("swarm-learned-cap")
def test_prune_claim_refuses_concurrent_maintenance_without_changes(
    env: tuple[Any, Any, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    seed(store, "eng-9@sw", [{"text": "kept"}])
    claim = f"{store.memory.learned_index('sw')}:prune"
    store.redis.set(claim, "busy", ex=30)
    before = store.memory.learned("eng-9@sw")
    capsys.readouterr()
    assert run("sw", "--as", "master@a1b2c3-0001", "learned", "--prune") == 1
    assert capsys.readouterr().err == "swarm: learned note pruning is already running for this swarm\n"
    assert store.redis.get(claim) == "busy"
    assert store.memory.learned("eng-9@sw") == before


@pytest.mark.feature("swarm-learned-cap")
def test_prune_claim_is_held_for_scan_and_released_after_failure(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    memory = SeatMemory(store.redis)
    claim = f"{memory.learned_index('sw')}:prune"

    def fail(*args: Any, **kwargs: Any) -> Any:
        assert store.redis.get(claim)
        assert 0 < store.redis.ttl(claim) <= 60
        raise RuntimeError("scan failed")

    monkeypatch.setattr(store.redis, "scan_iter", fail)
    with pytest.raises(RuntimeError, match="^scan failed$"):
        memory.prune("sw", 1234)
    assert not store.redis.exists(claim)


@pytest.mark.feature("swarm-learned-cap")
def test_direct_prune_retires_oldest_with_timestamp_and_releases_claim(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    memory = SeatMemory(store.redis)
    seed(store, "eng-9@sw", [{"text": "old"}, {"text": "new"}])
    original_scan = store.redis.scan_iter

    def scan(*, match: str, count: int) -> Any:
        assert match == memory.key("*@sw", "learned")
        assert count == SCAN_PAGE
        return original_scan(match=match, count=count)

    monkeypatch.setattr(store.redis, "scan_iter", scan)
    assert memory.prune("sw", 1234) == {"eng-9@sw": 1}
    assert memory.learned("eng-9@sw")[0]["retired"] == {
        "by": "cap",
        "reason": "AGENTIHOOKS_SEAT_LEARNED_CAP=1",
        "at": 1234,
    }
    assert not store.redis.exists(f"{memory.learned_index('sw')}:prune")
    assert memory.prune("sw", 1235) == {"eng-9@sw": 0}


@pytest.mark.feature("swarm-learned-cap")
def test_expired_prune_owner_keeps_a_replacement_claim(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    memory = SeatMemory(store.redis)
    claim = f"{memory.learned_index('sw')}:prune"

    def replaced(*args: Any, **kwargs: Any) -> list[str]:
        assert store.redis.get(claim) != "replacement"
        store.redis.set(claim, "replacement", ex=30)
        return []

    monkeypatch.setattr(store.redis, "scan_iter", replaced)
    assert memory.prune("sw", 1234) == {}
    assert store.redis.get(claim) == "replacement"
    from scripts.inbox.seats import SeatError

    with pytest.raises(SeatError, match="^learned note pruning is already running for this swarm$"):
        memory.prune("sw", 1235)


@pytest.mark.feature("swarm-learned-cap")
def test_prune_command_helper_preserves_counts_and_refusals(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm.learned_cli import prune
    from scripts.swarm.store import SwarmError

    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    seed(store, "eng-9@sw", [{"text": "old"}, {"text": "new"}])
    before = store.memory.learned("eng-9@sw")
    args = cli.build_parser().parse_args(["sw", "learned", "unexpected note", "--prune"])
    with pytest.raises(SwarmError, match="^learned --prune does not take a note$"):
        prune(store, args, 1234)
    assert store.memory.learned("eng-9@sw") == before
    args.text = ""
    prune(store, args, 1234)
    assert json.loads(capsys.readouterr().out) == {"retired": {"eng-9@sw": 1}}
    assert store.memory.learned("eng-9@sw")[0]["retired"]["at"] == 1234
    claim = f"{store.memory.learned_index('sw')}:prune"
    store.redis.set(claim, "busy", ex=30)
    before = store.memory.learned("eng-9@sw")
    with pytest.raises(SwarmError, match="^learned note pruning is already running for this swarm$"):
        prune(store, args, 1235)
    assert store.memory.learned("eng-9@sw") == before
    assert store.redis.get(claim) == "busy"


@pytest.mark.feature("swarm-learned-cap")
@pytest.mark.parametrize("value", ["", "invalid", "-1"], ids=["blank", "noninteger", "negative"])
@pytest.mark.parametrize("operation", ["learn", "prune"])
def test_invalid_cap_is_refused_before_writes(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, value: str, operation: str
) -> None:
    from scripts.inbox.seats import SeatError

    store, _, _ = env
    memory = SeatMemory(store.redis)
    seat = "eng-9@sw"
    seed(store, seat, [{"text": "old"}, {"text": "new"}])
    before = memory.learned(seat)
    writes = []
    original_set = store.redis.set

    def set_value(*args: Any, **kwargs: Any) -> Any:
        writes.append(args)
        return original_set(*args, **kwargs)

    monkeypatch.setattr(store.redis, "set", set_value)
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", value)
    with pytest.raises(SeatError, match="^AGENTIHOOKS_SEAT_LEARNED_CAP must be a non negative integer$"):
        if operation == "learn":
            memory.learn(seat, "new", "newest", 1234)
        else:
            memory.prune("sw", 1234)
    assert writes == []
    assert memory.learned(seat) == before
    assert not store.redis.smembers(memory.learned_index("sw"))


@pytest.mark.feature("swarm-learned-cap")
def test_learning_refuses_after_bounded_watch_conflicts(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from redis.exceptions import WatchError

    from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatError

    store, _, _ = env
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "1")
    seat = "eng-9@sw"
    seed(store, seat, [{"text": "old"}, {"text": "new"}])
    before = store.memory.learned(seat)
    factory = store.redis.pipeline
    attempts = []

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = factory(*args, **kwargs)

        def execute(*values: Any, **options: Any) -> Any:
            attempts.append(1)
            raise WatchError("forced conflict")

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", pipeline)
    with pytest.raises(SeatError, match="^seat eng-9@sw kept changing; learned notes could not be written$"):
        SeatMemory(store.redis).learn(seat, "new", "newest", 1234)
    assert len(attempts) == LEARNED_WRITE_ATTEMPTS == 5
    assert store.memory.learned(seat) == before
    assert not store.redis.smembers(store.memory.learned_index("sw"))


@pytest.mark.feature("swarm-learned-cap")
@pytest.mark.parametrize(
    "flags", [("--all",), ("--maturity", "data"), ("--maturity", "insight"), ("--maturity", "canon")]
)
def test_prune_refuses_listing_and_nondefault_maturity(
    env: tuple[Any, Any, Any], capsys: pytest.CaptureFixture[str], flags: tuple[str, ...]
) -> None:
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    seed(store, "eng-9@sw", [{"text": "kept"}])
    before = store.memory.learned("eng-9@sw")
    capsys.readouterr()
    assert run("sw", "--as", "master@a1b2c3-0001", "learned", "--prune", *flags) == 1
    assert capsys.readouterr().err == "swarm: learned --prune does not take --all or a non default --maturity\n"
    assert store.memory.learned("eng-9@sw") == before
    assert not store.redis.exists(f"{store.memory.learned_index('sw')}:prune")


@pytest.mark.feature("swarm-learned-cap")
def test_learned_command_reports_invalid_cap(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "invalid")
    before = store.memory.learned("master@sw")
    capsys.readouterr()
    assert (
        run("sw", "--as", "master@a1b2c3-0001", "learned", "kept because merged pull request 15790 showed it useful")
        == 1
    )
    assert capsys.readouterr().err == "swarm: AGENTIHOOKS_SEAT_LEARNED_CAP must be a non negative integer\n"
    assert store.memory.learned("master@sw") == before


@pytest.mark.feature("swarm-learned-cap")
def test_learned_command_helper_preserves_note_fields_and_output(
    env: tuple[Any, Any, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm.learned_cli import learn

    store, _, _ = env
    args = cli.build_parser().parse_args(
        ["sw", "learned", "kept because merged pull request 15790 showed it useful", "--maturity", "insight"]
    )
    learn(store, "eng-9@sw", "engineer@a1b2c3-0009", args, 1234)
    assert json.loads(capsys.readouterr().out) == {
        "seat": "eng-9@sw",
        "learned": "kept because merged pull request 15790 showed it useful",
        "maturity": "insight",
        "failed": [
            {
                "ref": "1",
                "text": "kept because merged pull request 15790 showed it useful",
                "reason": "instruction gateway is not configured",
            }
        ],
    }
    assert store.memory.learned("eng-9@sw") == [
        {
            "occupant": "engineer@a1b2c3-0009",
            "text": "kept because merged pull request 15790 showed it useful",
            "at": 1234,
            "maturity": "insight",
            "ends_at": 1234 + 7 * 86_400_000,
        }
    ]
    assert store.redis.smembers(store.memory.learned_index("sw")) == {"eng-9@sw"}


@pytest.mark.feature("swarm-learned-cap")
def test_learned_command_preserves_occupant_timestamp_and_output(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, _ = env
    assert run("sw", "create", "--repo", "/repo") == 0
    assert run("sw", "start") == 0
    monkeypatch.setattr(cli, "now_ms", lambda: 1234)
    capsys.readouterr()
    assert (
        run(
            "sw",
            "--as",
            "master@a1b2c3-0001",
            "learned",
            "kept because merged pull request 15790 showed it useful",
            "--maturity",
            "insight",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "seat": "master@sw",
        "learned": "kept because merged pull request 15790 showed it useful",
        "maturity": "insight",
        "failed": [
            {
                "ref": "1",
                "text": "kept because merged pull request 15790 showed it useful",
                "reason": "instruction gateway is not configured",
            }
        ],
    }
    assert store.memory.learned("master@sw") == [
        {
            "occupant": "master@a1b2c3-0001",
            "text": "kept because merged pull request 15790 showed it useful",
            "at": 1234,
            "maturity": "insight",
            "ends_at": 1234 + 7 * 86_400_000,
        }
    ]
    assert store.redis.smembers(store.memory.learned_index("sw")) == {"master@sw"}
