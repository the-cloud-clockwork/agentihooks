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
    if not settings().key:
        raise ValueError("instruction gateway is not configured")
    return Register(GatewayEmbedder(), GatewayReranker(), ChatJudge(), RedisVectorStore(client), source)


def register_note(memory: SeatMemory, address: str, number: int) -> tuple[int, ...]:
    source = NoteSource(memory, address, number)
    note = memory.learned(address)[number - 1]
    if "retired" in note:
        return ()
    try:
        engine = build(memory.redis, source)
    except ValueError:
        return ()
    outcome = engine.register(source.namespace, note["text"], str(number))
    return tuple(int(ref) for ref in outcome.removed)


def register_culture(culture: SwarmCulture, slug: str, text: str, line: str) -> None:
    source = CultureSource(culture, slug, text)
    try:
        engine = build(culture.redis, source)
    except ValueError:
        return
    instruction = culture_entries(line)[0]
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
    source = CultureSource(culture, slug, culture.get(slug))
    return reindex_source(culture.redis, source, source.namespace)
