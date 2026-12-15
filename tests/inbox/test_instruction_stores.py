import json
from collections.abc import Callable, Sequence
from typing import Any

import pytest

from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatError, SeatMemory, SwarmCulture
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker
from scripts.instruction_register.model import Candidate, Instruction, Outcome, Vector
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm import reindex_culture
from scripts.instruction_register.swarm_sources import CultureSource, NoteSource, culture_entries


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
        {"occupant": "engineer", "text": "keep because needed", "at": 10, "maturity": "note", "ends_at": 604_800_010}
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
    assert notes[0]["retired"] == {
        "by": "second",
        "reason": "superseded by learned note 2",
        "at": 20,
        "successor": 2,
    }
    assert notes[1]["text"] == "new because current"
    assert memory.learn("eng-1@probe", "third", "unrelated because needed", 30) == (3, ())


@pytest.mark.feature("swarm-instruction-register-stores")
def test_lower_note_preserves_canon_and_canon_can_replace_canon(client: Any) -> None:
    memory = SeatMemory(client)
    memory.learn("master@probe", "master", "old because canon", 10, "canon")
    assert memory.learn("master@probe", "master", "current because note", 20) == (2, ())
    assert "retired" not in memory.learned("master@probe")[0]
    assert memory.learn("master@probe", "master", "current because canon", 30, "canon") == (3, (1,))


@pytest.mark.feature("loud-demotion")
def test_a_plain_note_supersedes_canon_only_once_it_is_demoted(client: Any) -> None:
    memory = SeatMemory(client)
    memory.learn("master@probe", "master", "old because canon", 10, "canon")
    assert memory.learn("master@probe", "master", "current because note", 20) == (2, ())
    memory.demote("master@probe", 1, "note", "operator", "one incident, never an order", 25)
    assert memory.learn("master@probe", "master", "newer because note", 30) == (3, (1,))
    assert memory.learned("master@probe")[0]["retired"] == {
        "by": "master",
        "reason": "superseded by learned note 3",
        "at": 30,
        "successor": 3,
    }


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

    def pause(memory: SeatMemory, address: str, number: int, failed: list[Outcome] | None = None) -> tuple[int, ...]:
        if number == 1:
            delayed.append((memory, address, number))
            return ()
        return original(memory, address, number, failed)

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

    def pause(culture: SwarmCulture, slug: str, line: str, failed: list[Outcome] | None = None) -> None:
        if line == "- old guidance":
            delayed.append((culture, slug, line))
        else:
            original(culture, slug, line, failed)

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
    assert [outcome.instruction for outcome in outcomes] == list(CultureSource(culture, "probe").entries(""))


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


@pytest.mark.parametrize(
    ("previous", "line", "expected"),
    [
        ("", "- guidance", "- guidance\n"),
        ("", "  - guidance", "  - guidance\n"),
        ("independent", "guidance", "independent\n- guidance\n"),
        ("independent\r", "guidance", "independent\r- guidance\n"),
        ("- keepX\n", "- keepX", "- keepX\n"),
        ("- keep \n", "- keep ", "- keep \n"),
    ],
)
@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_append_preserves_existing_prefixes_spacing_and_line_endings(
    client: Any, previous: str, line: str, expected: str
) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", previous)
    assert culture.add("probe", line) == expected


@pytest.mark.parametrize("text", ["", "  # heading", "one\ntwo", "one\n"])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_append_reports_the_exact_invalid_line_error(client: Any, text: str) -> None:
    culture = SwarmCulture(client)
    with pytest.raises(SeatError) as caught:
        culture.add("probe", text)
    assert str(caught.value) == "culture add needs one instruction line"
    assert culture.get("probe") == ""


@pytest.mark.parametrize("conflicts", [1, LEARNED_WRITE_ATTEMPTS])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_append_retries_and_registers_only_a_committed_line(
    client: Any, monkeypatch: pytest.MonkeyPatch, conflicts: int
) -> None:
    from redis.exceptions import WatchError

    from scripts.instruction_register import swarm

    culture = SwarmCulture(client)
    client.set(culture.key("probe"), "- retained\n")
    original = client.pipeline
    attempts = 0
    registered: list[tuple[str, str]] = []

    def register(culture: SwarmCulture, slug: str, line: str, failed: list[Outcome] | None = None) -> None:
        assert culture.get(slug) == "- retained\n- guidance\n"
        registered.append((slug, line))

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = original(*args, **kwargs)
        execute = pipe.execute

        def interleave() -> Any:
            nonlocal attempts
            attempts += 1
            if attempts <= conflicts:
                raise WatchError("changed")
            return execute()

        monkeypatch.setattr(pipe, "execute", interleave)
        return pipe

    monkeypatch.setattr(swarm, "register_culture", register)
    monkeypatch.setattr(client, "pipeline", pipeline)
    if conflicts == LEARNED_WRITE_ATTEMPTS:
        with pytest.raises(SeatError) as caught:
            culture.add("probe", "guidance")
        assert str(caught.value) == "swarm probe culture kept changing; instruction could not be added"
        assert attempts == LEARNED_WRITE_ATTEMPTS
        assert registered == []
        assert culture.get("probe") == "- retained\n"
    else:
        assert culture.add("probe", "guidance") == "- retained\n- guidance\n"
        assert attempts == conflicts + 1
        assert registered == [("probe", "- guidance")]


@pytest.mark.parametrize("number", [0, 2])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_note_source_refuses_zero_and_its_own_slot(client: Any, number: int) -> None:
    source, _, _ = _removal_case(client, "note")
    notes = source.memory.learned(source.address)
    assert source.remove(source.namespace, Instruction(str(number), notes[-1]["text"])) is False
    assert source.memory.learned(source.address) == notes


@pytest.mark.feature("swarm-instruction-register-stores")
def test_a_retired_incoming_note_cannot_retire_an_older_note(client: Any) -> None:
    source, old, _ = _removal_case(client, "note")
    notes = source.memory.learned(source.address)
    notes[1]["retired"] = {"by": "master"}
    client.lset(source.memory.key(source.address, "learned"), 1, json.dumps(notes[1]))
    assert source.remove(source.namespace, old) is False
    assert source.memory.learned(source.address) == notes


@pytest.mark.parametrize("old_text", ["- oldX", "- old "])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_removal_confirms_exact_text_and_success(client: Any, old_text: str) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", f"{old_text}\n- incoming\n")
    old, incoming = CultureSource(culture, "probe").entries("")
    source = CultureSource(culture, "probe", incoming)
    assert source.remove(source.namespace, old) is True
    assert culture.get("probe") == "- incoming\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_removal_refuses_itself_and_a_missing_incoming_line(client: Any) -> None:
    source, old, _ = _removal_case(client, "culture")
    before = source.culture.get(source.slug)
    assert source.remove(source.namespace, source.incoming) is False
    assert source.culture.get(source.slug) == before
    client.set(source.culture.key(source.slug), f"{old.text}\n")
    assert source.remove(source.namespace, old) is False
    assert source.culture.get(source.slug) == f"{old.text}\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_an_empty_culture_does_not_fabricate_an_absent_instruction(client: Any) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "XXXX")
    old = CultureSource(culture, "probe").entries("")[0]
    source = CultureSource(culture, "probe", old)
    client.delete(culture.key("probe"))
    assert source.remove(source.namespace, old) is True
    assert client.exists(culture.key("probe")) == 0


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_index_ignores_indented_headings(client: Any) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "  # Heading\n\n- instruction\n")
    assert [entry.text for entry in CultureSource(culture, "probe").entries("")] == ["- instruction"]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_note_registration_keeps_each_number_text_and_vector_namespace(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = SeatMemory(client)
    memory.learn("eng-1@probe", "first", "first because retained", 10)
    embedded: list[str] = []

    def embed(self: GatewayEmbedder, text: str) -> Vector:
        embedded.append(text)
        return (1.0, 0.0)

    monkeypatch.setattr(GatewayEmbedder, "embed", embed)
    assert memory.learn("eng-1@probe", "second", "second because current", 20) == (2, ())
    assert embedded == ["second because current"]
    found = RedisVectorStore(client).nearest("swarm:probe:seat:eng-1@probe", (1.0, 0.0), 10)
    assert {item.instruction.ref: item.instruction.text for item in found} == {
        "1": "first because retained",
        "2": "second because current",
    }


@pytest.mark.feature("swarm-instruction-register-stores")
def test_retired_note_registration_does_not_call_the_gateway(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.instruction_register import swarm

    memory = SeatMemory(client)
    memory.learn("eng-1@probe", "first", "old because superseded", 10)
    memory.learn("eng-1@probe", "second", "new because current", 20)

    def refuse(client: Any, source: Any) -> Any:
        raise AssertionError("retired instructions must not reach the gateway")

    monkeypatch.setattr(swarm, "build", refuse)
    assert swarm.register_note(memory, "eng-1@probe", 1) == ()


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_registration_embeds_the_incoming_line_only_once(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", "- retained\n")
    embedded: list[str] = []

    def embed(self: GatewayEmbedder, text: str) -> Vector:
        embedded.append(text)
        return (1.0, 0.0)

    monkeypatch.setattr(GatewayEmbedder, "embed", embed)
    assert culture.add("probe", "incoming") == "- retained\n- incoming\n"
    assert embedded == ["- incoming"]


@pytest.mark.parametrize("operation", ["missing", "reindex"])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_indexing_reads_the_requested_source_namespace(client: Any, operation: str) -> None:
    from unittest.mock import Mock

    from scripts.instruction_register import swarm
    from scripts.instruction_register.ports import Source

    source = Mock(spec=Source)
    instruction = Instruction("kept", "retained guidance")
    source.entries.side_effect = lambda namespace: {"namespace": (instruction,)}[namespace]
    if operation == "missing":
        swarm.index_missing(swarm.build(client, source), client, "namespace", "incoming")
    else:
        outcomes = swarm.reindex_source(client, source, "namespace")
        assert [outcome.instruction for outcome in outcomes] == [instruction]
    assert [item.instruction for item in RedisVectorStore(client).nearest("namespace", (1.0, 0.0), 10)] == [instruction]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_missing_vectors_skip_known_and_incoming_refs_and_stop_after_a_gateway_error(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts.instruction_register import swarm
    from scripts.instruction_register.ports import Source

    entries = (
        Instruction("known", "already indexed"),
        Instruction("failed", "unavailable guidance"),
        Instruction("missing", "missing guidance"),
        Instruction("incoming", "incoming guidance"),
    )
    source = Mock(spec=Source)
    source.entries.return_value = entries
    vectors = RedisVectorStore(client)
    vectors.put("namespace", entries[0], (0.0, 1.0))
    embedded: list[str] = []

    def embed(self: GatewayEmbedder, text: str) -> Vector:
        embedded.append(text)
        if text == "unavailable guidance":
            raise OSError("gateway unavailable")
        return (1.0, 0.0)

    monkeypatch.setattr(GatewayEmbedder, "embed", embed)
    swarm.index_missing(swarm.build(client, source), client, "namespace", "incoming")
    assert embedded == ["unavailable guidance"]
    found = {item.instruction.ref: item.instruction.text for item in vectors.nearest("namespace", (1.0, 0.0), 10)}
    assert found == {"known": "already indexed"}


def refuse(refused: str, embedded: list[str]) -> Callable[[GatewayEmbedder, str], Vector]:
    def embed(self: GatewayEmbedder, text: str) -> Vector:
        embedded.append(text)
        if text == refused:
            raise ValueError("instruction embedding request failed")
        return (1.0, 0.0)

    return embed


@pytest.mark.feature("swarm-instruction-register-stores")
def test_new_note_gets_its_own_embedding_after_an_old_note_fails_to_backfill(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = SeatMemory(client)
    with monkeypatch.context() as unconfigured:
        unconfigured.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY")
        assert memory.learn("eng-1@probe", "first", "refused because the model rejects it", 10) == (1, ())
    embedded: list[str] = []
    monkeypatch.setattr(GatewayEmbedder, "embed", refuse("refused because the model rejects it", embedded))
    failed: list[Outcome] = []
    assert memory.learn("eng-1@probe", "second", "new because current", 20, failed=failed) == (2, ())
    assert memory.learn("eng-1@probe", "third", "later because needed", 30, failed=failed) == (3, ())
    assert embedded == [
        "refused because the model rejects it",
        "new because current",
        "refused because the model rejects it",
        "later because needed",
    ]
    assert sorted(RedisVectorStore(client).references("swarm:probe:seat:eng-1@probe")) == ["2", "3"]
    assert [(outcome.instruction.ref, outcome.stored) for outcome in failed] == [("1", False), ("1", False)]
    assert all(outcome.reason.startswith("embed: ") for outcome in failed)


@pytest.mark.feature("swarm-instruction-register-stores")
def test_new_culture_line_gets_its_own_embedding_after_an_old_line_fails_to_backfill(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    culture = SwarmCulture(client)
    client.set(culture.key("probe"), "# Culture\n- refused guidance\n")
    embedded: list[str] = []
    monkeypatch.setattr(GatewayEmbedder, "embed", refuse("- refused guidance", embedded))
    failed: list[Outcome] = []
    assert culture.add("probe", "new guidance", failed=failed) == "# Culture\n- refused guidance\n- new guidance\n"
    culture.add("probe", "later guidance", failed=failed)
    assert embedded == ["- refused guidance", "- new guidance", "- refused guidance", "- later guidance"]
    stored = RedisVectorStore(client).nearest("swarm:probe:culture", (1.0, 0.0), 10)
    assert sorted(item.instruction.text for item in stored) == ["- later guidance", "- new guidance"]
    assert [(outcome.instruction.text, outcome.stored) for outcome in failed] == [
        ("- refused guidance", False),
        ("- refused guidance", False),
    ]
    assert all(outcome.reason.startswith("embed: ") for outcome in failed)


@pytest.mark.parametrize(
    "separator", ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
)
@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_supersession_removes_every_recognized_line_separator(client: Any, separator: str) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", f"# Culture\n- old guidance{separator}- independent guidance\n")
    assert culture.add("probe", "new guidance") == "# Culture\n- independent guidance\n- new guidance\n"
    found = RedisVectorStore(client).nearest("swarm:probe:culture", (1.0, 0.0), 10)
    assert {item.instruction.text for item in found} == {"- independent guidance", "- new guidance"}


@pytest.mark.parametrize(
    "separator", ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
)
@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_readdition_moves_every_recognized_line_separator_to_the_tail(client: Any, separator: str) -> None:
    culture = SwarmCulture(client)
    culture.set("probe", f"- guidance{separator}- independent guidance\n")
    assert culture.add("probe", "- guidance") == "- independent guidance\n- guidance\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_missing_vectors_report_each_line_they_could_not_index_and_index_the_rest(client: Any) -> None:
    from unittest.mock import Mock

    from scripts.instruction_register import swarm
    from scripts.instruction_register.engine import Register
    from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker, MemorySource

    entries = [
        Instruction("failed", "unavailable guidance"),
        Instruction("stuck", "unstored guidance"),
        Instruction("missing", "missing guidance"),
    ]
    vectors = RedisVectorStore(client)

    def put(namespace: str, instruction: Instruction, vector: Vector) -> None:
        if instruction.ref == "stuck":
            raise OSError("store down")
        RedisVectorStore.put(vectors, namespace, instruction, vector)

    store = Mock(wraps=vectors)
    store.put.side_effect = put
    embedder = MemoryEmbedder({"unstored guidance": (0.0, 1.0), "missing guidance": (1.0, 0.0)})
    engine = Register(embedder, MemoryReranker(), MemoryJudge(), store, MemorySource({"namespace": entries}))

    assert swarm.index_missing(engine, client, "namespace", "incoming") == (
        Outcome(entries[0], reason="embed: 'unavailable guidance'", failed_stages=("embed",)),
        Outcome(entries[1], reason="store: store down", failed_stages=("store",)),
    )
    assert vectors.references("namespace") == ("missing",)


@pytest.mark.feature("swarm-instruction-register-stores")
def test_learned_and_culture_add_report_a_stored_line_whose_selection_failed(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = SeatMemory(client)
    culture = SwarmCulture(client)
    clean: list[Outcome] = []
    assert memory.learn("eng-1@probe", "first", "old because needed", 10, failed=clean) == (1, ())
    assert culture.add("probe", "old guidance", failed=clean) == "- old guidance\n"
    assert clean == []

    def down(self: ChatJudge, text: str, candidates: Sequence[Candidate]) -> tuple[str, ...]:
        raise OSError("judge down")

    monkeypatch.setattr(ChatJudge, "judge", down)
    failed: list[Outcome] = []
    assert memory.learn("eng-1@probe", "second", "new because current", 20, failed=failed) == (2, ())
    assert culture.add("probe", "new guidance", failed=failed) == "- old guidance\n- new guidance\n"
    assert failed == [
        Outcome(
            Instruction("2", "new because current"),
            stored=True,
            reason="selection: judge down",
            failed_stages=("selection",),
        ),
        Outcome(
            culture_entries("- new guidance")[0],
            stored=True,
            reason="selection: judge down",
            failed_stages=("selection",),
        ),
    ]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_unconfigured_reindex_reports_the_entries_of_the_requested_namespace(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts.instruction_register import swarm
    from scripts.instruction_register.ports import Source

    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY")
    source = Mock(spec=Source)
    instruction = Instruction("kept", "retained guidance")
    source.entries.side_effect = lambda namespace: {"namespace": (instruction,)}[namespace]

    assert swarm.reindex_source(client, source, "namespace") == (
        Outcome(instruction, reason="instruction gateway is not configured"),
    )
