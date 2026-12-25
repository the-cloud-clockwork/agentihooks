"""Revocation propagation: each consumer replays catalog tombstones after its durable cursor and converges.

Search projections, cached context packs and derived lessons of a session that is no longer retained are removed,
dropped or redacted. Pack and lesson reads also check the current session state, so a consumer that is behind on
tombstones still refuses revoked evidence. The owners of the source sessions are part of the key of a pack or lesson,
and a read asks for them and for every project the events of those sessions name.
"""

import json
from collections.abc import Iterable

from hooks.memory.api.ingest import Grant, owner_of
from hooks.memory.catalog import Catalog
from hooks.memory.index_worker import IndexWorker

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS revocation_cursor (
        access_domain TEXT NOT NULL, consumer TEXT NOT NULL, through INTEGER NOT NULL,
        PRIMARY KEY (access_domain, consumer))""",
    """CREATE TABLE IF NOT EXISTS revocation_applied (
        access_domain TEXT NOT NULL, consumer TEXT NOT NULL, sequence INTEGER NOT NULL, session_uid TEXT NOT NULL,
        lag_seconds REAL NOT NULL, PRIMARY KEY (access_domain, consumer, sequence))""",
    """CREATE TABLE IF NOT EXISTS context_pack (
        access_domain TEXT NOT NULL, pack_id TEXT NOT NULL, body TEXT NOT NULL, sessions TEXT NOT NULL,
        owners TEXT NOT NULL, PRIMARY KEY (access_domain, pack_id, owners))""",
    """CREATE TABLE IF NOT EXISTS derived_lesson (
        access_domain TEXT NOT NULL, lesson_id TEXT NOT NULL, text TEXT, support TEXT NOT NULL, state TEXT NOT NULL,
        owners TEXT NOT NULL, sources TEXT NOT NULL, PRIMARY KEY (access_domain, lesson_id, owners))""",
)
CONSUMERS = ("search", "packs", "lessons")
METRIC = "revocation_propagation_lag_seconds"
SESSION_KEY = "access_domain = ? AND session_uid = ?"
PROJECTIONS = ("search_chunk", "chunk_generation", "chunk_cutover", "chunk_vector", "embedding_work")
CHUNK_IDS = f"SELECT chunk_id FROM search_chunk WHERE {SESSION_KEY} ORDER BY chunk_id"
CITING = {
    "context_pack": "SELECT pack_id, owners, sessions FROM context_pack WHERE access_domain = ?",
    "derived_lesson": "SELECT lesson_id, owners, support, text FROM derived_lesson WHERE access_domain = ?",
}
DROP_PACK = "DELETE FROM context_pack WHERE access_domain = ? AND pack_id = ? AND owners = ?"
SET_LESSON = (
    "UPDATE derived_lesson SET text = ?, support = ?, state = ? "
    "WHERE access_domain = ? AND lesson_id = ? AND owners = ?"
)
PUT_PACK = (
    "INSERT INTO context_pack VALUES (?, ?, ?, ?, ?) ON CONFLICT (access_domain, pack_id, owners) "
    "DO UPDATE SET body = excluded.body, sessions = excluded.sessions"
)
PUT_LESSON = (
    "INSERT INTO derived_lesson VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (access_domain, lesson_id, owners) "
    "DO UPDATE SET text = excluded.text, support = excluded.support, state = excluded.state, sources = excluded.sources"
)
PACK = "SELECT owners, sessions, body FROM context_pack WHERE access_domain = ? AND pack_id = ? ORDER BY owners"
LESSON = (
    "SELECT owners, sources, text, support, state FROM derived_lesson WHERE access_domain = ? AND lesson_id = ? "
    "ORDER BY owners"
)
NAMED = f"SELECT DISTINCT project_id FROM session_event WHERE {SESSION_KEY} AND project_id IS NOT NULL"
LESSON_COLUMNS = "SELECT * FROM derived_lesson LIMIT 0"
OLD_PACKS = "SELECT access_domain, pack_id, body, sessions FROM context_pack"
OLD_LESSONS = "SELECT access_domain, lesson_id, text, support, state FROM derived_lesson"
CURSOR = "SELECT through FROM revocation_cursor WHERE access_domain = ? AND consumer = ?"
ADVANCE = (
    "INSERT INTO revocation_cursor VALUES (?, ?, ?) "
    "ON CONFLICT (access_domain, consumer) DO UPDATE SET through = excluded.through"
)
APPLIED = (
    "INSERT INTO revocation_applied VALUES (?, ?, ?, ?, ?) ON CONFLICT (access_domain, consumer, sequence) "
    "DO UPDATE SET session_uid = excluded.session_uid, lag_seconds = excluded.lag_seconds"
)
LAGS = (
    "SELECT consumer, sequence, session_uid, lag_seconds FROM revocation_applied WHERE access_domain = ? "
    "ORDER BY consumer, sequence"
)
EXPOSED = {table: f"SELECT COUNT(*) FROM {table} WHERE {SESSION_KEY}" for table in PROJECTIONS}
WITHHELD = "the cached context is not available to this grant"
AMBIGUOUS = "entries of several owners hold this name; name the owners of the one to read"
UNKNOWN_CONSUMER = "the consumer must be search, packs or lessons"
INFERRED, REVALIDATED, REDACTED = "inferred", "revalidated", "redacted"


class Withheld(Exception):
    pass


class Ambiguous(Exception):
    pass


def _listed(names: Iterable[str]) -> str:
    return json.dumps(sorted(set(names)))


def _owners(sessions: list[str]) -> str:
    return _listed(owner_of(uid) for uid in sessions)


def _chosen(rows: list[tuple], owners: Iterable[str] | None) -> list[str]:
    if owners is not None:
        asked = _listed(owners)
        rows = [row for row in rows if row[0] == asked]
    if not rows:
        raise Withheld(WITHHELD)
    if len(rows) > 1:
        raise Ambiguous(f"{AMBIGUOUS}: {[json.loads(row[0]) for row in rows]}")
    return list(rows[0][2:])


class Propagator:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog
        IndexWorker(catalog)
        for statement in SCHEMA:
            catalog.db.execute(statement)
        if self._keyed_by_name():
            with catalog._transaction():
                if self._keyed_by_name():
                    self._rebuild()
        self.consumers = {"search": self._search, "packs": self._packs, "lessons": self._lessons}

    def _keyed_by_name(self) -> bool:
        return "sources" not in [column[0] for column in self.catalog.db.execute(LESSON_COLUMNS).description]

    def _rebuild(self) -> None:
        """Key the stored entries by owner. A lesson that a revocation touched no longer tells what it was made from, so
        it is kept with no source and withheld from every reader."""
        db = self.catalog.db
        packs, lessons = db.execute(OLD_PACKS).fetchall(), db.execute(OLD_LESSONS).fetchall()
        for statement in ("DROP TABLE context_pack", "DROP TABLE derived_lesson", *SCHEMA):
            db.execute(statement)
        for domain, pack_id, body, sessions in packs:
            self.put_pack(domain, pack_id, json.loads(body), json.loads(sessions))
        for domain, lesson_id, text, support, state in lessons:
            sources = support if state == INFERRED else "[]"
            row = (domain, lesson_id, text, support, state, _owners(json.loads(support)), sources)
            db.execute(PUT_LESSON, row)

    def _citing(self, table: str, domain: str, session_uid: str) -> list[tuple]:
        rows = self.catalog.db.execute(CITING[table], (domain,)).fetchall()
        return [row for row in rows if session_uid in json.loads(row[2])]

    def _retained(self, domain: str, session_uid: str) -> bool:
        found = self.catalog.session(domain, session_uid)
        return found is not None and found["state"] == "retained"

    def _search(self, domain: str, session_uid: str) -> list[str]:
        removed = [row[0] for row in self.catalog.db.execute(CHUNK_IDS, (domain, session_uid)).fetchall()]
        for table in PROJECTIONS:
            self.catalog.db.execute(f"DELETE FROM {table} WHERE {SESSION_KEY}", (domain, session_uid))
        return removed

    def _packs(self, domain: str, session_uid: str) -> list[str]:
        dropped = self._citing("context_pack", domain, session_uid)
        for pack_id, owners, _ in dropped:
            self.catalog.db.execute(DROP_PACK, (domain, pack_id, owners))
        return sorted({row[0] for row in dropped})

    def _lessons(self, domain: str, session_uid: str) -> list[str]:
        touched = self._citing("derived_lesson", domain, session_uid)
        for lesson_id, owners, support, text in touched:
            permitted = [uid for uid in json.loads(support) if self._retained(domain, uid)]
            kept, state = (text, REVALIDATED) if permitted else (None, REDACTED)
            self.catalog.db.execute(SET_LESSON, (kept, json.dumps(permitted), state, domain, lesson_id, owners))
        return sorted({row[0] for row in touched})

    def through(self, domain: str, consumer: str) -> int:
        row = self.catalog.db.execute(CURSOR, (domain, consumer)).fetchone()
        return row[0] if row else 0

    def _step(self, domain: str, consumer: str, tombstone: dict, now: float) -> dict | None:
        with self.catalog._transaction():
            if self.through(domain, consumer) != tombstone["sequence"] - 1:
                return None
            uid = tombstone["session_uid"]
            refs = [] if self._retained(domain, uid) else self.consumers[consumer](domain, uid)
            lag = round(now - tombstone["recorded_at"], 6)
            self.catalog.db.execute(APPLIED, (domain, consumer, tombstone["sequence"], uid, lag))
            self.catalog.db.execute(ADVANCE, (domain, consumer, tombstone["sequence"]))
        return {"consumer": consumer, "sequence": tombstone["sequence"], "session_uid": uid, "references": refs}

    def replay(self, domain: str, consumer: str, now: float) -> list[dict]:
        if consumer not in self.consumers:
            raise ValueError(UNKNOWN_CONSUMER)
        notices = []
        for tombstone in self.catalog.tombstones(domain, self.through(domain, consumer)):
            notice = self._step(domain, consumer, tombstone, now)
            if notice is not None:
                notices.append(notice)
        return notices

    def catch_up(self, domain: str, now: float) -> list[dict]:
        return [notice for consumer in CONSUMERS for notice in self.replay(domain, consumer, now)]

    def lags(self, domain: str) -> list[dict]:
        rows = self.catalog.db.execute(LAGS, (domain,)).fetchall()
        return [dict(zip(("consumer", "sequence", "session_uid", METRIC), row)) for row in rows]

    def exposures(self, domain: str, session_uid: str) -> dict[str, int]:
        counts = {
            name: self.catalog.db.execute(query, (domain, session_uid)).fetchone()[0] for name, query in EXPOSED.items()
        }
        counts |= {table: len(self._citing(table, domain, session_uid)) for table in CITING}
        return {name: count for name, count in counts.items() if count}

    def _held(self, query: str, grant: Grant, domain: str, name: str) -> list[tuple]:
        """The entries of this name, each led by its owners and sources, that the grant covers with every project
        behind them."""
        if domain != grant.corpus:
            return []
        rows = self.catalog.db.execute(query, (domain, name)).fetchall()
        return [row for row in rows if self._covered(grant, domain, json.loads(row[0]), json.loads(row[1]))]

    def _covered(self, grant: Grant, domain: str, owners: list[str], sources: list[str]) -> bool:
        named = [row[0] for uid in sources for row in self.catalog.db.execute(NAMED, (domain, uid)).fetchall()]
        return bool(sources) and grant.projects.issuperset(owners + named)

    def put_pack(self, domain: str, pack_id: str, body: dict, sessions: list[str]) -> None:
        self.catalog.db.execute(PUT_PACK, (domain, pack_id, json.dumps(body), _listed(sessions), _owners(sessions)))

    def pack(self, grant: Grant, domain: str, pack_id: str, owners: Iterable[str] | None = None) -> dict:
        rows = self._held(PACK, grant, domain, pack_id)
        kept = [row for row in rows if all(self._retained(domain, uid) for uid in json.loads(row[1]))]
        [body] = _chosen(kept, owners)
        return json.loads(body)

    def put_lesson(self, domain: str, lesson_id: str, text: str, support: list[str]) -> None:
        named = _listed(support)
        self.catalog.db.execute(PUT_LESSON, (domain, lesson_id, text, named, INFERRED, _owners(support), named))

    def lesson(self, grant: Grant, domain: str, lesson_id: str, owners: Iterable[str] | None = None) -> dict:
        text, support, state = _chosen(self._held(LESSON, grant, domain, lesson_id), owners)
        permitted = [uid for uid in json.loads(support) if self._retained(domain, uid)]
        if not permitted:
            return {"lesson_id": lesson_id, "state": REDACTED, "text": None, "support": []}
        return {"lesson_id": lesson_id, "state": state, "text": text, "support": permitted}
