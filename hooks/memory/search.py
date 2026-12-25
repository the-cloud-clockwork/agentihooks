"""Scoped evidence search: lexical and vector candidates over active projections, fused by reciprocal rank."""

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from hooks.memory import embeddings
from hooks.memory.api.ingest import Grant, shown
from hooks.memory.catalog import COUNT, COUNTER, Catalog, Conflict
from hooks.memory.chunking import locator
from hooks.memory.embeddings import Embedder, TransientEmbeddingError
from hooks.memory.index_worker import IndexWorker

SCOPED = (
    "SELECT s.record, EXISTS (SELECT 1 FROM session_event e WHERE e.access_domain = s.access_domain "
    "AND e.session_uid = s.session_uid AND e.project_id IS NOT NULL) "
    "FROM search_chunk s JOIN chunk_cutover c ON c.access_domain = s.access_domain "
    "AND c.session_uid = s.session_uid AND c.chunker_version = s.chunker_version "
    "JOIN session_record r ON r.access_domain = s.access_domain AND r.session_uid = s.session_uid "
    "WHERE s.access_domain = ? AND r.state = 'retained' AND NOT EXISTS (SELECT 1 FROM session_event e "
    "WHERE e.access_domain = s.access_domain AND e.session_uid = s.session_uid AND e.project_id IS NOT NULL "
    "AND e.project_id NOT IN (SELECT value FROM json_each(?))) "
    "ORDER BY s.session_uid, s.source_generation, s.first_sequence, s.chunk_id"
)
VECTORS = (
    "SELECT chunk_id, content_hash, vector FROM chunk_vector WHERE access_domain = ? AND index_generation = ? "
    "ORDER BY chunk_id"
)
TOKEN = re.compile(r"[\w.:]+")
PHRASE = re.compile(r'"([^"]*)"')
STOPWORDS = frozenset(
    "a an and are as at be by did do does for from how in is it of on or the this that to was what when where why with".split()
)
RRF_K = 60
CANDIDATE_FACTOR = 4
MAX_LIMIT = 50
MAX_CONTEXT = 3
RESULT_KEYS = ("chunk_id", "session_uid", "turn_id", "kind", "project_ids", "preview", "truncated")
SCOPE_REJECTIONS = "session_search_scope_rejections"
SCOPE_REFUSED = "the grant does not cover the requested search scope"
BAD_BOUNDS = f"limit must be 1 to {MAX_LIMIT} and context 0 to {MAX_CONTEXT}"


@dataclass(frozen=True)
class Query:
    access_domain: str
    text: str
    projects: tuple[str, ...] = ()
    limit: int = 10
    context: int = 1
    group_sessions: bool = False


class ScopeRefused(Exception):
    pass


class _Unavailable(Exception):
    pass


def tokens(text: str) -> list[str]:
    return [word for word in (raw.strip(".:").lower() for raw in TOKEN.findall(text)) if word]


def parse(text: str) -> tuple[list[str], list[str]]:
    phrases = sorted({phrase.lower() for phrase in PHRASE.findall(text) if phrase.strip()})
    terms = sorted({word for word in tokens(PHRASE.sub(" ", text)) if word not in STOPWORDS})
    return phrases, terms


def _matched(chunk: dict[str, Any], units: list[tuple[str, bool]]) -> list[str]:
    text = chunk["preview"].lower()
    words = set(tokens(chunk["preview"]))
    return [unit for unit, phrase in units if (unit in text if phrase else unit in words)]


def _event(chunk: dict[str, Any]) -> tuple[str, ...]:
    return chunk["session_uid"], chunk["source_generation"], *(item["event_id"] for item in chunk["evidence"])


def _events(chunks: list[dict[str, Any]]) -> dict[str, tuple[str, ...]]:
    return {chunk["chunk_id"]: _event(chunk) for chunk in chunks}


def lexical(chunks: list[dict[str, Any]], phrases: list[str], terms: list[str]) -> list[tuple[str, float, list[str]]]:
    units = [(phrase, True) for phrase in phrases] + [(term, False) for term in terms]
    events: dict[tuple[str, ...], list[tuple[str, list[str]]]] = {}
    for chunk in chunks:
        events.setdefault(_event(chunk), []).append((chunk["chunk_id"], _matched(chunk, units)))
    found: list[tuple[str, list[str]]] = []
    for pieces in events.values():
        held = {unit for _, matched in pieces for unit in matched}
        if held and set(phrases) <= held:
            best = max(pieces, key=lambda piece: len(piece[1]))[0]
            found.append((best, [unit for unit, _ in units if unit in held]))
    frequency = {unit: sum(unit in matched for _, matched in found) for unit, _ in units}
    scored = [
        (chunk_id, round(sum(math.log(1 + len(events) / frequency[unit]) for unit in matched), 6), matched)
        for chunk_id, matched in found
    ]
    return sorted(scored, key=lambda item: (-item[1], item[0]))


def cosine(left: list[float], right: list[float]) -> float:
    norm = math.sqrt(sum(value * value for value in left)) * math.sqrt(sum(value * value for value in right))
    return sum(a * b for a, b in zip(left, right)) / norm if norm else 0.0


def fuse(lexical_ranked: list, vector_ranked: list) -> list[tuple[str, dict]]:
    explain: dict[str, dict] = {}
    for rank, (chunk_id, score, matched) in enumerate(lexical_ranked, 1):
        part = {"rank": rank, "score": score, "matched": matched}
        explain.setdefault(chunk_id, {"lexical": None, "vector": None})["lexical"] = part
    for rank, (chunk_id, score) in enumerate(vector_ranked, 1):
        explain.setdefault(chunk_id, {"lexical": None, "vector": None})["vector"] = {"rank": rank, "score": score}
    for entry in explain.values():
        entry["fused"] = round(
            sum(1 / (RRF_K + part["rank"]) for part in (entry["lexical"], entry["vector"]) if part), 6
        )
    return sorted(explain.items(), key=lambda item: (-item[1]["fused"], item[0]))


def _brief(chunk: dict) -> dict:
    return {
        "chunk_id": chunk["chunk_id"],
        "kind": chunk["kind"],
        "preview": chunk["preview"],
        "locator": locator(chunk),
    }


def _results(chunks: list[dict[str, Any]], fused: list[tuple[str, dict[str, Any]]], width: int) -> list[dict[str, Any]]:
    sessions: dict[str, dict[tuple[str, ...], dict[str, Any]]] = {}
    for chunk in chunks:
        events, key = sessions.setdefault(chunk["session_uid"], {}), _event(chunk)
        if chunk.get("piece", 0) <= events.get(key, chunk).get("piece", 0):
            events[key] = chunk
    openings = {uid: list(events.values()) for uid, events in sessions.items()}
    position = {key: index for events in sessions.values() for index, key in enumerate(events)}
    by_id = {chunk["chunk_id"]: chunk for chunk in chunks}
    results: list[dict[str, Any]] = []
    for chunk_id, explain in fused:
        chunk = by_id[chunk_id]
        ordered, index = openings[chunk["session_uid"]], position[_event(chunk)]
        before, after = ordered[max(0, index - width) : index], ordered[index + 1 : index + 1 + width]
        context = {"before": [_brief(item) for item in before], "after": [_brief(item) for item in after]}
        results.append(
            {
                **{key: chunk[key] for key in RESULT_KEYS},
                "locator": locator(chunk),
                "explain": explain,
                "context": context,
            }
        )
    return results


def grouped(results: list[dict]) -> list[dict]:
    sessions: dict[str, dict] = {}
    for result in results:
        entry = sessions.setdefault(
            result["session_uid"],
            {"session_uid": result["session_uid"], "best_fused": result["explain"]["fused"], "chunk_ids": []},
        )
        entry["chunk_ids"].append(result["chunk_id"])
    return list(sessions.values())


def relevance(results: list[dict], expected: list[str]) -> dict:
    ranks = [index for index, result in enumerate(results, 1) if result["chunk_id"] in expected]
    return {"recall": round(len(ranks) / len(expected), 6), "reciprocal_rank": round(1 / ranks[0], 6) if ranks else 0.0}


class SessionSearch:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog, self.worker = catalog, IndexWorker(catalog)

    def _allowed(self, grant: Grant, query: Query) -> list[str]:
        if query.access_domain != grant.corpus or not set(query.projects) <= grant.projects:
            self.catalog.db.execute(COUNT, (grant.corpus, SCOPE_REJECTIONS, 1))
            raise ScopeRefused(SCOPE_REFUSED)
        return sorted(query.projects or grant.projects)

    def _scoped(self, grant: Grant, projects: list[str]) -> list[dict[str, Any]]:
        rows: Iterable[tuple[str, bool]] = self.catalog.db.execute(SCOPED, (grant.corpus, json.dumps(projects)))
        chunks: list[tuple[dict[str, Any], bool]] = [(json.loads(record), named) for record, named in rows]
        return [chunk for chunk, named in chunks if shown(chunk["session_uid"], named, grant, projects)]

    def _query_vector(self, domain: str, text: str, embedder: Embedder | None) -> tuple[dict, list[float]]:
        generation = self.worker.active(domain)["index_generation"]
        if generation is None:
            raise _Unavailable("no_active_index")
        model = self.worker.model(domain, generation)
        if embedder is None or embedder.model != model:
            raise _Unavailable("no_embedder" if embedder is None else "model_mismatch")
        try:
            vector = embeddings.checked(model, [text], embedder.embed([text]))[0]
        except TransientEmbeddingError:
            raise _Unavailable("provider_unavailable") from None
        except Conflict:
            raise _Unavailable("provider_answer_invalid") from None
        return {"state": "used", "index_generation": generation, "model": model.model}, vector

    def _vector(
        self, query: Query, embedder: Embedder | None, chunks: list[dict[str, Any]]
    ) -> tuple[list[tuple[str, float]], dict[str, Any]]:
        try:
            label, wanted = self._query_vector(query.access_domain, query.text, embedder)
        except _Unavailable as reason:
            return [], {"state": "unavailable", "reason": str(reason)}
        current = {chunk["chunk_id"]: chunk["content_hash"] for chunk in chunks}
        rows = self.catalog.db.execute(VECTORS, (query.access_domain, label["index_generation"])).fetchall()
        scored = [
            (row[0], round(cosine(wanted, json.loads(row[2])), 6)) for row in rows if current.get(row[0]) == row[1]
        ]
        events = _events(chunks)
        ranked: dict[tuple[str, ...], tuple[str, float]] = {}
        for item in sorted((item for item in scored if item[1] > 0), key=lambda item: -item[1]):
            ranked.setdefault(events[item[0]], item)
        return list(ranked.values())[: query.limit * CANDIDATE_FACTOR], label

    def search(self, grant: Grant, query: Query, embedder: Embedder | None = None) -> dict:
        allowed = self._allowed(grant, query)
        if not (1 <= query.limit <= MAX_LIMIT and 0 <= query.context <= MAX_CONTEXT):
            raise ValueError(BAD_BOUNDS)
        chunks = self._scoped(grant, allowed)
        phrases, terms = parse(query.text)
        lexical_ranked = lexical(chunks, phrases, terms)[: query.limit * CANDIDATE_FACTOR]
        vector_ranked, label = self._vector(query, embedder, chunks)
        events = _events(chunks)
        matched = {events[chunk_id]: chunk_id for chunk_id, _, _ in lexical_ranked}
        vector_ranked = [(matched.get(events[chunk_id], chunk_id), score) for chunk_id, score in vector_ranked]
        results = _results(chunks, fuse(lexical_ranked, vector_ranked)[: query.limit], query.context)
        answer = {
            "mode": "hybrid" if label["state"] == "used" else "lexical_only",
            "vector": label,
            "fusion": {"method": "reciprocal_rank", "k": RRF_K},
            "query": {"phrases": phrases, "terms": terms},
            "results": results,
        }
        return {**answer, "sessions": grouped(results)} if query.group_sessions else answer

    def scope_rejections_total(self, domain: str) -> int:
        row = self.catalog.db.execute(COUNTER, (domain, SCOPE_REJECTIONS)).fetchone()
        return row[0] if row else 0
