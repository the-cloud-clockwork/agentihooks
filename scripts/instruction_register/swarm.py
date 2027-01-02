from __future__ import annotations

import json
from collections.abc import Iterable
from itertools import islice
from typing import TYPE_CHECKING, Any

from scripts.instruction_register.engine import FailFastEmbedder, Register
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker, settings
from scripts.instruction_register.model import Instruction, Outcome, Vector
from scripts.instruction_register.ports import Embedder, Source
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import CultureSource, NoteSource, culture_entries, note_namespace

NOTE_BACKFILL_LIMIT = 5

if TYPE_CHECKING:
    from scripts.inbox.seats import SeatMemory, SwarmCulture


def build(client: Any, source: Source, embedder: Embedder | None = None) -> Register:
    config = settings()
    if not config.key:
        raise ValueError("instruction gateway is not configured")
    shared = embedder if embedder is not None else fail_fast()
    return Register(
        shared,
        GatewayReranker(),
        ChatJudge(),
        RedisVectorStore(client),
        source,
        floors=config.floors,
    )


def fail_fast() -> FailFastEmbedder:
    return FailFastEmbedder(GatewayEmbedder())


def index_missing(
    engine: Register,
    client: Any,
    namespace: str,
    incoming: str,
    embedder: Embedder | None = None,
    limit: int | None = None,
) -> tuple[Outcome, ...]:
    backfill = engine.embedder if embedder is None else embedder
    known = set(RedisVectorStore(client).references(namespace))
    missing = (entry for entry in engine.source.entries(namespace) if entry.ref != incoming and entry.ref not in known)
    failed: list[Outcome] = []
    for entry in islice(missing, limit):
        try:
            vector = backfill.embed(entry.text)
        except Exception as error:
            failed.append(Outcome(entry, reason=f"embed: {error}", failed_stages=("embed",)))
            continue
        try:
            put_missing(engine, namespace, entry, vector)
        except Exception as error:
            failed.append(Outcome(entry, reason=f"store: {error}", failed_stages=("store",)))
    return tuple(failed)


def put_missing(engine: Register, namespace: str, entry: Instruction, vector: Vector) -> None:
    source = engine.source
    if not isinstance(source, NoteSource):
        engine.store.put(namespace, entry, vector)
        return
    from scripts.inbox.seats import LEARNED_WRITE_ATTEMPTS, SeatError
    from scripts.storage.errors import Changed

    key = source.memory.key(source.address, "learned")
    for _ in range(LEARNED_WRITE_ATTEMPTS):
        with source.memory.redis.pipeline() as pipe:
            try:
                pipe.watch(key)
                raw = pipe.lindex(key, int(entry.ref) - 1)
                if raw is None:
                    return
                current = json.loads(raw)
                if "retired" in current or current["text"] != entry.text:
                    return
                pipe.multi()
                RedisVectorStore(pipe).put(namespace, entry, vector)
                pipe.execute()
                return
            except Changed:
                continue
    raise SeatError(f"seat {source.address} kept changing; note vector could not be written")


def fill_notes(memory: SeatMemory, slug: str) -> tuple[Outcome, ...]:
    embedder = fail_fast()
    failed: list[Outcome] = []
    addresses: list[str] = sorted(memory.redis.smembers(memory.learned_index(slug)))
    for address in addresses:
        source = NoteSource(memory, address)
        try:
            engine = build(memory.redis, source, embedder)
        except ValueError as error:
            failed.extend(configuration_outcome(entry, error) for entry in source.entries(source.namespace))
            continue
        failed.extend(index_missing(engine, memory.redis, source.namespace, ""))
    return tuple(failed)


def configuration_outcome(instruction: Instruction, error: ValueError) -> Outcome:
    reason = (
        "instruction gateway is not configured"
        if str(error) == "instruction gateway is not configured"
        else "configuration failed"
    )
    return Outcome(instruction, reason=reason)


def configuration_outcomes(
    client: Any, source: NoteSource | CultureSource, incoming: Instruction, error: ValueError
) -> tuple[Outcome, ...]:
    known = set(RedisVectorStore(client).references(source.namespace))
    skipped = [
        entry for entry in source.entries(source.namespace) if entry.ref != incoming.ref and entry.ref not in known
    ]
    return tuple(configuration_outcome(entry, error) for entry in (*skipped, incoming))


def collect(failed: list[Outcome] | None, outcomes: Iterable[Outcome]) -> None:
    if failed is not None:
        failed.extend(outcome for outcome in outcomes if not outcome.stored or outcome.reason)


def register_note(
    memory: SeatMemory, address: str, number: int, failed: list[Outcome] | None = None
) -> tuple[int, ...]:
    source = NoteSource(memory, address, number)
    note = memory.learned(address)[number - 1]
    if "retired" in note:
        return ()
    try:
        engine = build(memory.redis, source)
    except ValueError as error:
        collect(failed, configuration_outcomes(memory.redis, source, Instruction(str(number), note["text"]), error))
        return ()
    missing = index_missing(engine, memory.redis, source.namespace, str(number), fail_fast(), NOTE_BACKFILL_LIMIT)
    outcome = engine.register(source.namespace, note["text"], str(number))
    collect(failed, (*missing, outcome))
    return tuple(int(ref) for ref in outcome.removed)


def unindex_notes(client: Any, address: str, numbers: Iterable[int]) -> None:
    namespace = note_namespace(address)
    store = RedisVectorStore(client)
    for number in numbers:
        store.delete(namespace, str(number))


def unindex_culture(culture: SwarmCulture, slug: str, lines: Iterable[str]) -> None:
    namespace = CultureSource(culture, slug).namespace
    store = RedisVectorStore(culture.redis)
    for instruction in culture_entries("\n".join(lines)):
        store.delete(namespace, instruction.ref)


def register_culture(culture: SwarmCulture, slug: str, line: str, failed: list[Outcome] | None = None) -> None:
    instruction = culture_entries(line)[0]
    source = CultureSource(culture, slug, instruction)
    if instruction not in source.entries(source.namespace):
        return
    try:
        engine = build(culture.redis, source)
    except ValueError as error:
        collect(failed, configuration_outcomes(culture.redis, source, instruction, error))
        return
    engine.store.delete(source.namespace, instruction.ref)
    missing = index_missing(engine, culture.redis, source.namespace, instruction.ref, fail_fast())
    collect(failed, (*missing, engine.register(source.namespace, instruction.text, instruction.ref)))


def reindex_source(
    client: Any, source: Source, namespace: str, embedder: Embedder | None = None
) -> tuple[Outcome, ...]:
    try:
        engine = build(client, source, embedder)
    except ValueError as error:
        return tuple(configuration_outcome(entry, error) for entry in source.entries(namespace))
    return engine.reindex(namespace)


def reindex_notes(memory: SeatMemory, address: str, embedder: Embedder | None = None) -> tuple[Outcome, ...]:
    source = NoteSource(memory, address)
    return reindex_source(memory.redis, source, source.namespace, embedder)


def reindex_culture(culture: SwarmCulture, slug: str, embedder: Embedder | None = None) -> tuple[Outcome, ...]:
    source = CultureSource(culture, slug)
    return reindex_source(culture.redis, source, source.namespace, embedder)
