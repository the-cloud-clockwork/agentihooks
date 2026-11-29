from __future__ import annotations

from typing import TYPE_CHECKING, Any

from scripts.instruction_register.engine import Register
from scripts.instruction_register.gateway import ChatJudge, GatewayEmbedder, GatewayReranker, settings
from scripts.instruction_register.model import Outcome
from scripts.instruction_register.ports import Source
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import CultureSource, NoteSource, culture_entries

if TYPE_CHECKING:
    from scripts.inbox.seats import SeatMemory, SwarmCulture


def build(client: Any, source: Source) -> Register:
    config = settings()
    if not config.key:
        raise ValueError("instruction gateway is not configured")
    return Register(
        GatewayEmbedder(),
        GatewayReranker(),
        ChatJudge(),
        RedisVectorStore(client),
        source,
        relevance_floor=config.relevance_floor,
    )


def index_missing(engine: Register, client: Any, namespace: str, incoming: str) -> None:
    known = set(RedisVectorStore(client).references(namespace))
    for entry in engine.source.entries(namespace):
        if entry.ref != incoming and entry.ref not in known:
            try:
                vector = engine.embedder.embed(entry.text)
                engine.store.put(namespace, entry, vector)
            except Exception:
                continue


def register_note(memory: SeatMemory, address: str, number: int) -> tuple[int, ...]:
    source = NoteSource(memory, address, number)
    note = memory.learned(address)[number - 1]
    if "retired" in note:
        return ()
    try:
        engine = build(memory.redis, source)
    except ValueError:
        return ()
    index_missing(engine, memory.redis, source.namespace, str(number))
    outcome = engine.register(source.namespace, note["text"], str(number))
    return tuple(int(ref) for ref in outcome.removed)


def register_culture(culture: SwarmCulture, slug: str, line: str) -> None:
    instruction = culture_entries(line)[0]
    source = CultureSource(culture, slug, instruction)
    if instruction not in source.entries(source.namespace):
        return
    try:
        engine = build(culture.redis, source)
    except ValueError:
        return
    engine.store.delete(source.namespace, instruction.ref)
    index_missing(engine, culture.redis, source.namespace, instruction.ref)
    engine.register(source.namespace, instruction.text, instruction.ref)


def reindex_source(client: Any, source: Source, namespace: str) -> tuple[Outcome, ...]:
    current = source.entries(namespace)
    try:
        engine = build(client, source)
    except ValueError as error:
        return tuple(Outcome(entry, reason=str(error)) for entry in current)
    keep = {entry.ref for entry in current}
    for ref in RedisVectorStore(client).references(namespace):
        if ref not in keep:
            engine.store.delete(namespace, ref)
    return engine.reindex(namespace)


def reindex_notes(memory: SeatMemory, address: str) -> tuple[Outcome, ...]:
    source = NoteSource(memory, address)
    return reindex_source(memory.redis, source, source.namespace)


def reindex_culture(culture: SwarmCulture, slug: str) -> tuple[Outcome, ...]:
    source = CultureSource(culture, slug)
    return reindex_source(culture.redis, source, source.namespace)
