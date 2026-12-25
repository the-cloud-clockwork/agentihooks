"""Live check that session memory shows a session whose events name no project to its owner and to nobody else, asked of
the installed session tools on a catalog of their own."""

import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

DOMAIN, OWNER, OUTSIDE, STRANGER = "probe", "probe/owner", "probe/outside", "probe/stranger"
WORD = "unnamedprobe"


def _stored(catalog: Any, store: Any, sent: str, project: str | None) -> dict[str, Any]:
    """Keep an indexed session of the owner whose one event names the project, and return the citation of its event."""
    from hooks.memory import archive, chunking
    from hooks.memory.api import ingest, records
    from hooks.memory.catalog import ArchiveEntry, SessionSource

    grant = ingest.Grant("probe", DOMAIN, frozenset({OWNER, OUTSIDE}))
    uid, version = ingest.stored_identity(OWNER, sent), chunking.DEFAULT_POLICY.version
    record = {"kind": "user_text", "text": WORD}
    data = json.dumps(record).encode()
    catalog.register(SessionSource(DOMAIN, uid, "g", "claude", sent, "retain-until-deleted"))
    archive.acknowledge(catalog, store, ArchiveEntry(DOMAIN, uid, "g", 0, len(data), store.put(data)))
    event = {"sequence": 1, "byte_start": 0, "byte_end": len(data), "project_id": project, "record": record}
    batch = {"batch_id": sent, "session_uid": sent, "source_generation": "g", "events": [event]}
    scope = {"schema_version": ingest.SCHEMA_VERSION, "access_domain": DOMAIN, "owner_project": OWNER}
    ingest.ingest(catalog, grant, {**scope, **batch})
    index: Any = chunking.ChunkIndex(catalog)
    index.build(grant, chunking.ChunkScope(DOMAIN, uid))
    index.validate(store, grant, DOMAIN, uid, version)
    index.activate(DOMAIN, uid, version, 0)
    return cast(Any, records).citation(index.chunks(grant, DOMAIN, uid, version)[0])


def _read(tools: Any, project: str, cited: dict[str, Any]) -> list[Any]:
    """What a reader of one project lists, finds, opens and expands; a refusal stands as its error."""
    from hooks.memory.api import ingest, records

    grant = ingest.Grant("probe", DOMAIN, frozenset({project}))

    def ask(name: str, **fields: Any) -> dict[str, Any]:
        request = {"schema_version": ingest.SCHEMA_VERSION, "access_domain": DOMAIN, **fields}
        return records.call(tools, name, grant, request, 0.0)

    listed, found = ask("session_list"), ask("session_search", query=WORD)
    opened, expanded = ask("session_get", session_uid=cited["session_uid"]), ask("session_records", citation=cited)
    return [
        listed.get("error") or (listed["total"], [row["session_uid"] for row in listed["sessions"]]),
        found.get("error") or [row["session_uid"] for row in found["results"]],
        opened.get("error") or opened["session"]["session_uid"],
        expanded.get("error") or [row["event_id"] for row in expanded["records"]],
    ]


def owner_only() -> bool:
    """Whether the owner lists, finds, opens and expands the session, a stranger gets the answers of a session that
    does not exist, and an event of a project outside the grant hides a session from its owner too."""
    from hooks.memory import archive
    from hooks.memory.api import records
    from hooks.memory.catalog import Catalog

    with TemporaryDirectory() as folder, closing(Catalog(Path(folder) / "catalog.sqlite3")) as catalog:
        store = archive.ObjectStore(Path(folder) / "objects")
        unnamed, outside = _stored(catalog, store, "unnamed", None), _stored(catalog, store, "outside", OUTSIDE)
        uid, missing = unnamed["session_uid"], {**unnamed, "session_uid": "missing"}
        tools: Any = records.SessionTools(catalog, store)
        owner, stranger = _read(tools, OWNER, unnamed), _read(tools, STRANGER, unnamed)
        hidden, unknown = _read(tools, OWNER, outside), _read(tools, OWNER, missing)
        nobody = _read(tools, STRANGER, missing)
    return (
        owner == [(1, [uid]), [uid], uid, unnamed["event_ids"]]
        and hidden == unknown
        and stranger == nobody
        and stranger[:2] == [(0, []), []]
    )
