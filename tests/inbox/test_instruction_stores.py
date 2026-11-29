import json
from collections.abc import Callable, Sequence
from typing import Any

import pytest

from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatError, SeatMemory, SwarmCulture
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker
from scripts.instruction_register.model import Candidate, Instruction, Vector
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm import reindex_culture
from scripts.instruction_register.swarm_sources import CultureSource, NoteSource


@pytest.fixture
def client() -> Any:
    from fakeredis import FakeRedis

    return FakeRedis(decode_responses=True)


@pytest.fixture(autouse=True)
def gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    def embed(self: GatewayEmbedder, text: str) -> Vector:
        return (1.0, 0.0)

    def rerank(self: GatewayReranker, text: str, candidates: Sequence[Candidate], k: int) -> tuple[Candidate, ...]:
        return tuple(candidates[:k])

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        return tuple(item.instruction.ref for item in candidates if "old" in item.instruction.text)

    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "test-only")
    monkeypatch.setattr(GatewayEmbedder, "embed", embed)
    monkeypatch.setattr(GatewayReranker, "rerank", rerank)
    monkeypatch.setattr(ChatJudge, "judge", judge)


@pytest.mark.feature("swarm-instruction-register-stores")
def test_stored_note_fields_and_culture_bytes_remain_compatible(client: Any) -> None:
    memory = SeatMemory(client)
    memory.learn("eng-1@probe", "engineer", "keep because needed", 10)
    assert memory.learned("eng-1@probe") == [
        {"occupant": "engineer", "text": "keep because needed", "at": 10, "maturity": "note"}
    ]
    culture = SwarmCulture(client)
    text = "# Culture\n\n- Keep this.\n"
    culture.set("probe", text)
    assert culture.get("probe") == text


@pytest.mark.feature("swarm-instruction-register-stores")
def test_new_note_retires_judged_old_note_without_reusing_numbers(client: Any) -> None:
    memory = SeatMemory(client)
    assert memory.learn("eng-1@probe", "first", "old because replaced", 10) == (1, ())
    assert memory.learn("eng-1@probe", "second", "new because current", 20) == (2, (1,))
    notes = memory.learned("eng-1@probe")
    assert notes[0]["retired"] == {"by": "second", "reason": "superseded by learned note 2", "at": 20}
    assert notes[1]["text"] == "new because current"
    assert memory.learn("eng-1@probe", "third", "unrelated because needed", 30) == (3, ())


@pytest.mark.feature("swarm-instruction-register-stores")
def test_lower_note_preserves_canon_and_canon_can_replace_canon(client: Any) -> None:
    memory = SeatMemory(client)
    memory.learn("master@probe", "master", "old because canon", 10, "canon")
    assert memory.learn("master@probe", "master", "current because note", 20) == (2, ())
    assert "retired" not in memory.learned("master@probe")[0]
    assert memory.learn("master@probe", "master", "current because canon", 30, "canon") == (3, (1,))


@pytest.mark.feature("swarm-instruction-register-stores")
def test_registration_failure_keeps_new_note_and_existing_guidance(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = SeatMemory(client)
    memory.learn("eng-1@probe", "first", "old because needed", 10)

    def fail(self: GatewayEmbedder, text: str) -> Vector:
        raise OSError("gateway unavailable")

    monkeypatch.setattr(GatewayEmbedder, "embed", fail)
    assert memory.learn("eng-1@probe", "second", "new because current", 20) == (2, ())
    assert all("retired" not in note for note in memory.learned("eng-1@probe"))


@pytest.mark.feature("swarm-instruction-register-stores")
def test_registration_keeps_changed_judged_text(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    memory = SeatMemory(client)
    address = "eng-1@probe"
    memory.learn(address, "first", "old because needed", 10)

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        note = memory.learned(address)[0]
        client.lset(memory.key(address, "learned"), 0, json.dumps({**note, "text": "changed because current"}))
        return tuple(item.instruction.ref for item in candidates)

    monkeypatch.setattr(ChatJudge, "judge", judge)
    assert memory.learn(address, "second", "new because current", 20) == (2, ())
    assert memory.learned(address)[0]["text"] == "changed because current"
    assert "retired" not in memory.learned(address)[0]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_registration_keeps_concurrently_promoted_canon(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    memory = SeatMemory(client)
    address = "eng-1@probe"
    memory.learn(address, "first", "old because needed", 10)

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        memory.promote(address, 1, "canon", "master", "because retained", 21)
        return tuple(item.instruction.ref for item in candidates)

    monkeypatch.setattr(ChatJudge, "judge", judge)
    assert memory.learn(address, "second", "new because current", 20) == (2, ())
    assert memory.learned(address)[0]["maturity"] == "canon"
    assert "retired" not in memory.learned(address)[0]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_notes_and_culture_are_isolated_between_swarms(client: Any) -> None:
    memory = SeatMemory(client)
    memory.learn("eng-1@other", "first", "old because retained", 10)
    memory.learn("eng-1@probe", "second", "new because current", 20)
    assert "retired" not in memory.learned("eng-1@other")[0]
    culture = SwarmCulture(client)
    culture.set("other", "- old guidance\n")
    assert getattr(culture, "add")("probe", "new guidance") == "- new guidance\n"
    assert culture.get("other") == "- old guidance\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_add_removes_only_judged_lines_preserving_format(client: Any) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "# Culture\n\n- old guidance\n  - independent guidance\n")
    assert getattr(culture, "add")("probe", "new guidance") == (
        "# Culture\n\n  - independent guidance\n- new guidance\n"
    )


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_add_keeps_new_line_when_gateway_fails(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "- old guidance\n")

    def fail(self: GatewayEmbedder, text: str) -> Vector:
        raise OSError("gateway unavailable")

    monkeypatch.setattr(GatewayEmbedder, "embed", fail)
    assert getattr(culture, "add")("probe", "new guidance") == "- old guidance\n- new guidance\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_registration_preserves_concurrent_replacement(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "- old guidance\n")

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        client.set(culture.key("probe"), "# Replacement\n- old guidance\n- newest guidance\n")
        return tuple(item.instruction.ref for item in candidates)

    monkeypatch.setattr(ChatJudge, "judge", judge)
    assert getattr(culture, "add")("probe", "new guidance") == ("# Replacement\n- old guidance\n- newest guidance\n")


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_supersession_keeps_an_unrelated_concurrent_addition(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "- old guidance\n")

    def judge(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        if text == "- new guidance":
            culture.add("probe", "independent addition")
            return tuple(item.instruction.ref for item in candidates if "old" in item.instruction.text)
        return ()

    monkeypatch.setattr(ChatJudge, "judge", judge)
    assert culture.add("probe", "new guidance") == "- new guidance\n- independent addition\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_newer_note_supersedes_an_older_note_whose_registration_is_delayed(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.instruction_register import swarm

    memory = SeatMemory(client)
    original = swarm.register_note
    delayed: list[tuple[SeatMemory, str, int]] = []

    def pause(memory: SeatMemory, address: str, number: int) -> tuple[int, ...]:
        if number == 1:
            delayed.append((memory, address, number))
            return ()
        return original(memory, address, number)

    monkeypatch.setattr(swarm, "register_note", pause)
    memory.learn("eng-1@probe", "first", "old because delayed", 10)
    assert memory.learn("eng-1@probe", "second", "new because current", 20) == (2, (1,))
    assert original(*delayed[0]) == ()
    assert [note["text"] for note in memory.learned("eng-1@probe") if "retired" not in note] == ["new because current"]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_newer_culture_supersedes_an_older_line_whose_registration_is_delayed(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.instruction_register import swarm

    culture = SwarmCulture(client)
    original = swarm.register_culture
    delayed: list[tuple[SwarmCulture, str, str]] = []

    def pause(culture: SwarmCulture, slug: str, line: str) -> None:
        if line == "- old guidance":
            delayed.append((culture, slug, line))
        else:
            original(culture, slug, line)

    monkeypatch.setattr(swarm, "register_culture", pause)
    culture.add("probe", "old guidance")
    assert culture.add("probe", "new guidance") == "- new guidance\n"
    original(*delayed[0])
    assert culture.get("probe") == "- new guidance\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_readding_an_existing_culture_line_selects_again_as_the_newest_instruction(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    culture = SwarmCulture(client)
    monkeypatch.setattr(ChatJudge, "judge", lambda self, text, candidates: ())
    culture.add("probe", "old guidance")
    culture.add("probe", "new guidance")
    monkeypatch.setattr(
        ChatJudge, "judge", lambda self, text, candidates: tuple(item.instruction.ref for item in candidates)
    )
    assert culture.add("probe", "old guidance") == "- old guidance\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_source_keeps_a_later_occurrence_of_the_judged_instruction(client: Any) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "- old guidance\n- incoming guidance\n- old guidance\n")
    old, incoming, _ = tuple(CultureSource(culture, "probe").entries(""))
    source = CultureSource(culture, "probe", incoming)
    assert source.remove(source.namespace, old) is False
    assert culture.get("probe") == "- old guidance\n- incoming guidance\n- old guidance\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_note_source_refuses_a_newer_note_and_preserves_other_seats(client: Any) -> None:
    memory = SeatMemory(client)
    memory.learn("eng-1@probe", "first", "keep because current", 10)
    memory.learn("eng-1@probe", "second", "old because later", 20)
    source = NoteSource(memory, "eng-1@probe", 1)
    assert source.remove(source.namespace, Instruction("2", "old because later")) is False
    assert "retired" not in memory.learned("eng-1@probe")[1]
    memory.learn("eng-2@probe", "third", "new because independent seat", 30)
    assert "retired" not in memory.learned("eng-1@probe")[1]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_reindex_indexes_active_notes_and_removes_obsolete_vectors(client: Any) -> None:
    memory = SeatMemory(client)
    address = "eng-1@probe"
    client.rpush(
        memory.key(address, "learned"),
        json.dumps({"occupant": "earlier", "text": "current because imported", "at": 10, "maturity": "note"}),
    )
    source = NoteSource(memory, address)
    vectors = RedisVectorStore(client)
    vectors.put(source.namespace, Instruction("999", "stale"), (1.0, 0.0))
    outcomes = memory.reindex("probe")
    assert set(outcomes) == {address}
    assert [outcome.instruction for outcome in outcomes[address]] == [Instruction("1", "current because imported")]
    assert all(outcome.stored for outcome in outcomes[address])
    assert [item.instruction.ref for item in vectors.nearest(source.namespace, (1.0, 0.0), 10)] == ["1"]
    memory.retire(address, 1, "master", "because retired", 20)
    assert memory.reindex("probe") == {address: ()}
    assert vectors.nearest(source.namespace, (1.0, 0.0), 10) == ()


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_set_reindexes_current_lines_and_removes_stale_vectors(client: Any) -> None:
    culture = SwarmCulture(client)
    source = CultureSource(culture, "probe")
    vectors = RedisVectorStore(client)
    vectors.put(source.namespace, Instruction("orphan", "stale"), (1.0, 0.0))
    culture.set("probe", "# Culture\n\n- current guidance\n")
    assert [item.instruction.text for item in vectors.nearest(source.namespace, (1.0, 0.0), 10)] == [
        "- current guidance"
    ]
    assert all(outcome.stored for outcome in reindex_culture(culture, "probe"))
    culture.set("probe", "")
    assert vectors.nearest(source.namespace, (1.0, 0.0), 10) == ()


@pytest.mark.feature("swarm-instruction-register-stores")
def test_missing_gateway_configuration_preserves_content_and_reports_reindex_failure(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY")
    memory = SeatMemory(client)
    assert memory.learn("eng-1@probe", "engineer", "keep because needed", 10) == (1, ())
    culture = SwarmCulture(client)
    culture.set("probe", "- keep guidance\n")
    assert getattr(culture, "add")("probe", "current guidance") == "- keep guidance\n- current guidance\n"
    outcomes = reindex_culture(culture, "probe")
    assert len(outcomes) == 2
    assert all(not outcome.stored and outcome.reason == "instruction gateway is not configured" for outcome in outcomes)


def _removal_case(client: Any, kind: str) -> tuple[Any, Instruction, Callable[[], None]]:
    if kind == "note":
        memory = SeatMemory(client)
        address = "eng-1@probe"
        key = memory.key(address, "learned")
        old = {"occupant": "first", "text": "old because needed", "at": 10, "maturity": "note"}
        current = {"occupant": "second", "text": "current because needed", "at": 20, "maturity": "note"}
        client.rpush(key, json.dumps(old), json.dumps(current))

        def change() -> None:
            client.lset(key, 0, json.dumps({**old, "text": "changed because current"}))

        return NoteSource(memory, address, 2), Instruction("1", old["text"]), change
    culture = SwarmCulture(client)
    culture.set("probe", "- old guidance\n- current guidance\n")
    old_line, current_line = CultureSource(culture, "probe").entries("")

    def change_culture() -> None:
        client.set(culture.key("probe"), "- changed guidance\n")

    return CultureSource(culture, "probe", current_line), old_line, change_culture


@pytest.mark.parametrize("kind", ["note", "culture"])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_source_watch_retries_before_preserving_a_concurrent_change(
    client: Any, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, old, change = _removal_case(client, kind)
    original = client.pipeline
    changed = False

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = original(*args, **kwargs)
        execute = pipe.execute

        def interleave() -> Any:
            nonlocal changed
            if not changed:
                changed = True
                change()
            return execute()

        monkeypatch.setattr(pipe, "execute", interleave)
        return pipe

    monkeypatch.setattr(client, "pipeline", pipeline)
    assert source.remove(source.namespace, old) is (kind == "culture")
    assert changed
    assert old not in source.entries(source.namespace)
    if kind == "culture":
        assert source.culture.get(source.slug) == "- changed guidance\n"


@pytest.mark.parametrize("kind", ["note", "culture"])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_source_watch_conflicts_are_bounded(client: Any, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from redis.exceptions import WatchError

    source, old, _ = _removal_case(client, kind)
    original = client.pipeline
    attempts = 0

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = original(*args, **kwargs)

        def refuse() -> None:
            nonlocal attempts
            attempts += 1
            raise WatchError("changed")

        monkeypatch.setattr(pipe, "execute", refuse)
        return pipe

    monkeypatch.setattr(client, "pipeline", pipeline)
    with pytest.raises(SeatError, match="kept changing; supersession could not be written"):
        source.remove(source.namespace, old)
    assert attempts == LEARNED_WRITE_ATTEMPTS
    assert old in source.entries(source.namespace)


@pytest.mark.parametrize("kind", ["note", "culture"])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_source_acknowledges_an_already_absent_instruction(client: Any, kind: str) -> None:
    source, old, change = _removal_case(client, kind)
    change()
    assert source.remove(source.namespace, old) is (kind == "culture")
    if kind == "note":
        note = source.memory.learned(source.address)[0]
        client.lset(source.memory.key(source.address, "learned"), 0, json.dumps({**note, "retired": {"by": "master"}}))
        assert source.remove(source.namespace, old) is True


@pytest.mark.feature("swarm-instruction-register-stores")
def test_note_source_acknowledges_a_missing_slot(client: Any) -> None:
    source = NoteSource(SeatMemory(client), "eng-1@probe", 2)
    assert source.remove(source.namespace, Instruction("1", "old because missing")) is True
