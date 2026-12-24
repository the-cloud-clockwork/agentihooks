"""Session search over events longer than one search piece."""

import json
from pathlib import Path

import pytest

from hooks.memory import archive, chunking
from hooks.memory.api.ingest import SCHEMA_VERSION
from hooks.memory.api.records import SessionTools
from hooks.memory.catalog import Catalog
from hooks.memory.embeddings import EmbeddingModel
from hooks.memory.index_worker import IndexWorker, Target
from tests.sv2_idx02_cases import schema_validator
from tests.sv2_idx04_cases import ConceptEmbedder
from tests.test_memory_chunking import GRANT, REPLY, SCOPE, UID, USER, Writer, event

pytestmark = pytest.mark.unit

DOMAIN, SESSION, GENERATION = "corpus-a", UID, "vectors-1"
EMBEDDER = ConceptEmbedder(EmbeddingModel("concepts", 2), [{"needle", "thimble"}, {"log", "diary"}])
FILLER = "log line " * 1200


def result(text: str, tool_use_id: str = "a") -> dict:
    return {"kind": "tool_result", "tool_result": text, "tool_use_id": tool_use_id, "is_error": True}


def indexed(root: Path, *records: dict) -> SessionTools:
    catalog, store = Catalog(root / "catalog.sqlite3"), archive.ObjectStore(root / "objects")
    Writer(catalog, store).append(*records)
    index, worker = chunking.ChunkIndex(catalog), IndexWorker(catalog)
    version = index.build(GRANT, SCOPE)["chunker_version"]
    index.validate(store, GRANT, DOMAIN, SESSION, version)
    index.activate(DOMAIN, SESSION, version, 0)
    worker.register(DOMAIN, GENERATION, EMBEDDER.model)
    worker.enqueue(GRANT, Target(DOMAIN, SESSION, version, GENERATION), 1.0)
    assert worker.drain(EMBEDDER, DOMAIN, GENERATION, 2.0)["state"] == "drained"
    worker.activate(DOMAIN, GENERATION, 0)
    return SessionTools(catalog, store)


def ask(tools: SessionTools, query: str, **fields: int) -> list[dict]:
    request = {"schema_version": SCHEMA_VERSION, "access_domain": DOMAIN, "query": query, **fields}
    return tools.session_search(GRANT, request, EMBEDDER)["results"]


def sequences(results: list[dict]) -> list[tuple[int, int]]:
    return [(item["citation"]["first_sequence"], item["citation"]["last_sequence"]) for item in results]


def pieces(text: str) -> list[dict]:
    return chunking.chunk_events(chunking.DEFAULT_POLICY, SCOPE, "g1", [event(1, "tool_result", tool_result=text)])


@pytest.mark.feature("session-search-long-event")
def test_a_word_after_ten_thousand_characters_is_found_and_names_its_event_once(tmp_path: Path) -> None:
    found = ask(indexed(tmp_path, USER, result(FILLER + "needle " + FILLER)), "needle")
    assert sequences(found) == [(2, 2)]
    assert len(found[0]["citation"]["event_ids"]) == len(found[0]["locator"]) == 1
    assert found[0]["explain"]["lexical"]["matched"] == ["needle"]
    assert "needle" in found[0]["preview"] and found[0]["truncated"] is True


@pytest.mark.feature("session-search-long-event")
def test_a_meaning_late_in_a_long_event_is_found_by_vector_once(tmp_path: Path) -> None:
    found = ask(indexed(tmp_path, USER, result(FILLER + "needle " + FILLER)), "thimble")
    assert sequences(found) == [(2, 2)]
    assert found[0]["explain"]["lexical"] is None and "needle" in found[0]["preview"]


@pytest.mark.feature("session-search-long-event")
def test_an_event_matched_in_every_piece_by_word_and_vector_is_one_result(tmp_path: Path) -> None:
    [found] = ask(indexed(tmp_path, USER, result(FILLER)), "log")
    assert found["explain"]["lexical"]["rank"] == found["explain"]["vector"]["rank"] == 1


@pytest.mark.feature("session-search-long-event")
def test_the_pieces_of_one_event_do_not_crowd_out_another_event(tmp_path: Path) -> None:
    tools = indexed(tmp_path, USER, result(FILLER * 2), result("diaries: log needle", "b"))
    assert sequences(ask(tools, "diary", limit=2)) == [(2, 2), (3, 3)]


@pytest.mark.feature("session-search-long-event")
def test_phrases_in_different_pieces_of_one_event_match_it(tmp_path: Path) -> None:
    tools = indexed(tmp_path, USER, result("first failure " + FILLER + "last failure"))
    found = ask(tools, '"first failure" "last failure"')
    assert sequences(found) == [(2, 2)]
    assert found[0]["explain"]["lexical"]["matched"] == ["first failure", "last failure"]


@pytest.mark.feature("session-search-long-event")
def test_context_shows_other_events_and_opens_a_long_one_at_its_start(tmp_path: Path) -> None:
    tools = indexed(tmp_path, USER, result(FILLER + "needle"), REPLY)
    late = ask(tools, "needle", context=3)
    assert [[item["kind"] for item in late[0]["context"][side]] for side in ("before", "after")] == [["turn"], []]
    [opening] = ask(tools, "hello", context=3)
    assert [item["preview"][:26] for item in opening["context"]["after"]] == ["result error: log line log"]


@pytest.mark.parametrize("offset", range(1960, 2010, 7))
def test_a_word_on_a_piece_edge_is_whole_in_one_piece(offset: int) -> None:
    chunks = pieces("x" * offset + " needle" + " x" * 1000)
    assert any("needle" in chunk["preview"] for chunk in chunks)


def test_pieces_are_bounded_name_one_event_and_match_the_schema() -> None:
    policy, text = chunking.DEFAULT_POLICY, "".join(f"w{number} " for number in range(3000))
    chunks = chunking.chunk_events(policy, SCOPE, "g1", [event(1, "tool_result", "local:a", tool_result=text)])
    validator = schema_validator()
    assert [chunk["piece"] for chunk in chunks] == list(range(len(chunks))) and len(chunks) > 1
    assert len({chunk["chunk_id"] for chunk in chunks}) == len(chunks)
    assert {word for chunk in chunks for word in chunk["preview"].split()} >= set(text.split())
    for chunk in chunks:
        validator.validate(chunk)
        assert [held["event_id"] for held in chunk["evidence"]] == ["e1"]
        assert len(chunk["preview"]) <= policy.max_chars
        assert chunk["omitted_chars"] == len(f"result: {text}") - len(chunk["preview"])


@pytest.mark.feature("session-search-long-event")
def test_an_event_above_the_bound_keeps_its_start_and_its_end() -> None:
    chunks = pieces("opening " + "a" * 200_000 + " middle " + "b" * 200_000 + " closing")
    joined = " ".join(chunk["preview"] for chunk in chunks)
    assert "opening" in joined and "closing" in joined and "middle" not in joined
    assert len(chunks) == 111


def test_a_call_and_its_result_each_have_their_own_bound() -> None:
    call = event(1, "tool_call", tool_name="Write", tool_input="a" * 400_000, tool_use_id="a")
    answer = event(2, "tool_result", tool_result="write refused", tool_use_id="a")
    chunks = chunking.chunk_events(chunking.DEFAULT_POLICY, SCOPE, "g1", [call, answer])
    assert any("write refused" in chunk["preview"] for chunk in chunks)
    assert all(len(chunk["evidence"]) == 2 for chunk in chunks)


@pytest.mark.parametrize(
    "limit,kept", [(0, "abcde"), (1, "\n"), (2, "a\n"), (3, "a\ne"), (4, "ab\ne"), (5, "abcde"), (6, "abcde")]
)
def test_a_line_above_its_bound_loses_only_its_middle(limit: int, kept: str) -> None:
    assert chunking._bounded("abcde", limit) == kept


@pytest.mark.parametrize(
    "text,limit,expected",
    [
        ("", 10, [""]),
        ("abcdefghij", 10, ["abcdefghij"]),
        ("abcdefghijk", 10, ["abcdefghij", "jk"]),
        ("abc", 1, ["a", "b", "c"]),
    ],
)
def test_pieces_overlap_by_a_tenth_and_reach_the_end(text: str, limit: int, expected: list[str]) -> None:
    assert chunking._pieces(text, limit) == expected


def test_the_older_version_keeps_its_stored_policy_and_its_single_cut_chunk(tmp_path: Path) -> None:
    catalog, store = Catalog(tmp_path / "catalog.sqlite3"), archive.ObjectStore(tmp_path / "objects")
    Writer(catalog, store).append(USER, result(FILLER))
    index = chunking.ChunkIndex(catalog)
    index.build(GRANT, SCOPE, chunking.Policy("turn-v1", 2000))
    assert index.build(GRANT, SCOPE, chunking.Policy("turn-v1", 2000))["inserted"] == []
    index.build(GRANT, SCOPE)
    assert index.build(GRANT, SCOPE)["inserted"] == []
    stored = {row[2]: json.loads(row[3]) for row in index.snapshot()["chunk_generation"]}
    assert stored == {
        "turn-v1": {"version": "turn-v1", "max_chars": 2000},
        "turn-v2": {"version": "turn-v2", "max_chars": 2000, "max_event_chars": 200_000},
    }
    [cut] = [chunk for chunk in index.chunks(GRANT, DOMAIN, SESSION, "turn-v1") if chunk["kind"] == "tool"]
    assert len(cut["preview"]) == 2000 and "piece" not in cut


def test_a_negative_event_bound_is_refused() -> None:
    with pytest.raises(ValueError, match=chunking.BAD_POLICY):
        chunking.chunk_events(chunking.Policy("v1", 10, -1), SCOPE, "g1", [])
