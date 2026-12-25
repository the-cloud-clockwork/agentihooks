"""Live check that the stored packs and lessons of session memory are kept apart per owner and ask for every project
behind them, asked of the installed build on a catalog of its own."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

DOMAIN, FIRST, SECOND, NAMED = "probe", "probe/first", "probe/second", "probe/named"


def _read(stored: Any, name: str, *projects: str) -> list[str]:
    from hooks.memory import revocation
    from hooks.memory.api.ingest import Grant

    answers: list[str] = []
    for reader in (stored.pack, stored.lesson):
        try:
            answers.append(str(reader(Grant("probe", DOMAIN, frozenset(projects)), DOMAIN, name)["text"]))
        except revocation.Withheld as error:
            answers.append(f"withheld: {error}")
    return answers


def kept_apart() -> bool:
    """Whether equal names of two owners are two entries, and one whose session names another project answers its owner
    alone as if it did not exist and opens with the right to both."""
    from hooks.memory import revocation
    from hooks.memory.api import ingest
    from hooks.memory.catalog import Catalog, SessionSource

    first, second, mixed = (ingest.stored_identity(*pair) for pair in ((FIRST, "s"), (SECOND, "s"), (FIRST, "mixed")))
    event = {"sequence": 1, "byte_start": 0, "byte_end": 1, "project_id": NAMED, "record": {"kind": "meta"}}
    batch = {"batch_id": "probe", "session_uid": "mixed", "source_generation": "g", "events": [event]}
    scope = {"schema_version": ingest.SCHEMA_VERSION, "access_domain": DOMAIN, "owner_project": FIRST}
    opened_at = cast(Any, Catalog)
    with TemporaryDirectory() as folder, closing(opened_at(Path(folder) / "catalog.sqlite3")) as catalog:
        for uid in (first, second, mixed):
            catalog.register(SessionSource(DOMAIN, uid, "g", "claude", uid, "retain-until-deleted"))
        ingest.ingest(catalog, ingest.Grant("probe", DOMAIN, frozenset({FIRST, NAMED})), {**scope, **batch})
        stored: Any = cast(Any, revocation).Propagator(catalog)
        for name, text, uid in (("same", "first", first), ("same", "second", second), ("mixed", "mixed", mixed)):
            stored.put_pack(DOMAIN, name, {"text": text}, [uid])
            stored.put_lesson(DOMAIN, name, text, [uid])
        apart = _read(stored, "same", FIRST), _read(stored, "same", SECOND)
        narrow, missing = _read(stored, "mixed", FIRST), _read(stored, "missing", FIRST)
        opened = _read(stored, "mixed", FIRST, NAMED)
    return apart == (["first"] * 2, ["second"] * 2) and narrow == missing and opened == ["mixed"] * 2
