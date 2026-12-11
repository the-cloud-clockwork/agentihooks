"""The one time restore command: it lists the notes the register retired for a note they are unrelated to, writes
only with --apply, restores each note once with its vector, and answers only the operator or the master."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import Who
from scripts.instruction_register.model import Instruction
from scripts.instruction_register.ports import EmbeddingRefusal
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.swarm import learned_restore
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit

SEAT, OTHER = "eng-1@sw", "ci-1@sw"
WRITER = "engineer@a1b2c3-0001"
UNRELATED, RELATED, SUCCESSOR, BY_HAND, CAPPED = "first", "second", "third", "fourth", "fifth"
REFUSED, AFTER = "refused line", "its successor"
VECTORS = {
    UNRELATED: (3.0, 4.0),
    RELATED: (4.0, 3.0),
    SUCCESSOR: (1.0, 0.0),
    BY_HAND: (0.0, 1.0),
    AFTER: (1.0, 0.0),
}
SUPERSEDED = {"by": WRITER, "reason": "superseded by learned note 3", "at": 30}
STEP_REASON = "unrelated to learned note 3: cosine 0.6000 is under the similarity floor 0.7"


def _note(text: str, at: int, retired: dict[str, Any] | None = None) -> dict[str, Any]:
    note: dict[str, Any] = {"occupant": WRITER, "text": text, "at": at, "maturity": "note"}
    return note | ({} if retired is None else {"retired": retired})


class Embedder:
    """Answers the fixed vector of each text, refuses one line and keeps what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def embed(self, text: str) -> tuple[float, ...]:
        self.asked.append(text)
        if text == REFUSED:
            raise EmbeddingRefusal("instruction embedding refused this line")
        return VECTORS[text]


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> Embedder:
    found = Embedder()
    monkeypatch.setattr(learned_restore.gateway, "GatewayEmbedder", lambda: found)
    return found


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch, embedder: Embedder) -> RedisStore:
    import fakeredis

    connected = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(learned_restore.store, "connect", lambda: connected)
    monkeypatch.setattr(learned_restore, "Who", SimpleNamespace(from_env=lambda: Who()))
    monkeypatch.setattr(learned_restore, "time", lambda: 9.0)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "configured")
    seats = {
        SEAT: [
            _note(UNRELATED, 10, SUPERSEDED),
            _note(RELATED, 20, SUPERSEDED),
            _note(SUCCESSOR, 30),
            _note(BY_HAND, 40, {"by": "master@a1b2c3-0001", "reason": "superseded by learned note 3", "at": 50}),
            _note(CAPPED, 60, {"by": "cap", "reason": "AGENTIHOOKS_SEAT_LEARNED_CAP=200", "at": 70}),
            _note("sixth", 80, {"by": WRITER, "reason": "superseded by learned note 9", "at": 30}),
        ],
        OTHER: [
            _note(REFUSED, 10, {"by": WRITER, "reason": "superseded by learned note 2", "at": 20}),
            _note(AFTER, 20),
        ],
    }
    for seat, notes in seats.items():
        for note in notes:
            connected.memory.redis.rpush(connected.memory.key(seat, "learned"), json.dumps(note))
    return connected


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[list[str], dict[str, Any]]:
    assert learned_restore.main(list(argv)) == 0
    *rows, summary = capsys.readouterr().out.splitlines()
    return rows, json.loads(summary)


def _summary(restored: int) -> dict[str, Any]:
    return {"floor": 0.7, "superseded": 3, "unrelated": 1, "unjudged": 1, "restored": restored, "seats": {SEAT: 1}}


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_dry_run_lists_the_unrelated_note_and_writes_nothing(
    swarm: RedisStore, embedder: Embedder, capsys: pytest.CaptureFixture[str]
) -> None:
    before = {seat: swarm.memory.learned(seat) for seat in (SEAT, OTHER)}

    rows, summary = _run(capsys, "sw")

    assert rows == [f"{SEAT}\t1\t3\t0.6000"]
    assert summary == _summary(0)
    assert {seat: swarm.memory.learned(seat) for seat in (SEAT, OTHER)} == before
    assert RedisVectorStore(swarm.memory.redis).references(f"swarm:sw:seat:{SEAT}") == ()
    assert sorted(embedder.asked) == sorted([UNRELATED, RELATED, SUCCESSOR, REFUSED, AFTER])


@pytest.mark.feature("instruction-register-similarity-floor")
def test_apply_restores_the_unrelated_note_with_its_vector_and_only_it(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    before = swarm.memory.learned(SEAT)

    rows, summary = _run(capsys, "sw", "--apply")

    step = {"by": "operator", "reason": STEP_REASON, "at": 9000, "retired": SUPERSEDED}
    assert rows == [f"{SEAT}\t1\t3\t0.6000"]
    assert summary == _summary(1)
    assert swarm.memory.learned(SEAT) == [_note(UNRELATED, 10) | {"restorations": [step]}, *before[1:]]
    assert "retired" in swarm.memory.learned(OTHER)[0]
    store = RedisVectorStore(swarm.memory.redis)
    assert store.references(f"swarm:sw:seat:{SEAT}") == ("1",)
    assert store.nearest(f"swarm:sw:seat:{SEAT}", (3.0, 4.0), 1)[0].instruction == Instruction("1", UNRELATED)


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_second_apply_restores_nothing(swarm: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    _run(capsys, "sw", "--apply")
    after = swarm.memory.learned(SEAT)

    rows, summary = _run(capsys, "sw", "--apply")

    assert rows == []
    assert summary == {"floor": 0.7, "superseded": 2, "unrelated": 0, "unjudged": 1, "restored": 0, "seats": {}}
    assert swarm.memory.learned(SEAT) == after


@pytest.mark.feature("instruction-register-similarity-floor")
def test_the_configured_floor_decides_what_is_unrelated(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR", "0.6")

    rows, summary = _run(capsys, "sw")

    assert rows == []
    assert summary == {"floor": 0.6, "superseded": 3, "unrelated": 0, "unjudged": 1, "restored": 0, "seats": {}}


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_note_changed_since_it_was_read_is_not_counted_as_restored(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = learned_restore.unrelated

    def changed(*given: Any) -> Any:
        answer = found(*given)
        key = swarm.memory.key(SEAT, "learned")
        swarm.memory.redis.lset(key, 0, json.dumps(_note(UNRELATED, 10, {**SUPERSEDED, "at": 31})))
        return answer

    monkeypatch.setattr(learned_restore, "unrelated", changed)

    rows, summary = _run(capsys, "sw", "--apply")

    assert rows == [f"{SEAT}\t1\t3\t0.6000"]
    assert summary == _summary(0)
    assert swarm.memory.learned(SEAT)[0]["retired"] == {**SUPERSEDED, "at": 31}
    assert RedisVectorStore(swarm.memory.redis).references(f"swarm:sw:seat:{SEAT}") == ()


@pytest.mark.feature("instruction-register-similarity-floor")
@pytest.mark.parametrize(
    ("caller", "key", "refusal"),
    [
        (WRITER, "configured", "only the operator or the master of the swarm restores learned notes"),
        ("", "", "instruction gateway is not configured"),
    ],
    ids=["an-engineer", "no-gateway"],
)
def test_the_command_refuses_before_it_reads_a_note(
    swarm: RedisStore,
    embedder: Embedder,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caller: str,
    key: str,
    refusal: str,
) -> None:
    monkeypatch.setattr(learned_restore, "Who", SimpleNamespace(from_env=lambda: Who(name=caller)))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", caller)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", key)

    with pytest.raises(SystemExit) as stopped:
        learned_restore.main(["sw", "--apply"])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.rstrip().endswith(f": error: {refusal}")
    assert embedder.asked == []
    assert "retired" in swarm.memory.learned(SEAT)[0]


@pytest.mark.feature("instruction-register-similarity-floor")
def test_a_failing_gateway_stops_the_command_before_any_write(
    swarm: RedisStore, embedder: Embedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(text: str) -> tuple[float, ...]:
        raise ValueError("instruction embedding request failed")

    monkeypatch.setattr(embedder, "embed", failing)

    with pytest.raises(ValueError, match="^instruction embedding request failed$"):
        learned_restore.main(["sw", "--apply"])

    assert "retired" in swarm.memory.learned(SEAT)[0]
