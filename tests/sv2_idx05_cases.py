import hashlib
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from hooks.mcp import sessions as mcp_sessions
from hooks.memory import archive, revocation
from hooks.memory.api import records
from hooks.memory.api import search as search_api
from hooks.memory.api.ingest import SCHEMA_VERSION, Grant, ingest, stored_identity
from hooks.memory.catalog import Catalog, SessionSource
from tests.sv2_idx02_cases import Session
from tests.sv2_idx04_cases import BATCH_SPAN, Corpus, session_inputs

FIXTURE = Path(__file__).parent / "fixtures/swarm_v2/session-tools.json"
EVIDENCE_CLASS = (
    "mocked: an in-process caller, a SQLite catalog file and a local content addressed object folder stand in for "
    "the session service, the central database and the archive bucket, and a recording stub stands in for the MCP "
    "server; no model, HTTP server, MCP transport or Pod runs"
)
MAX_PAGES = 10
PROBE = "unnamed_probe"
MISSING = {"session_uid": "s", "source_generation": "g", "first_sequence": 1, "last_sequence": 1, "event_ids": ["e"]}
HIDDEN = ("database is locked", "busy_timeout", "tools-lock.jsonl", "personal-corpus")


def grant(inputs, narrow=False, corpus=None):
    data = {**inputs["grant"], **(inputs["narrow_grant"] if narrow else {})}
    return Grant(data["principal"], corpus or data["corpus"], frozenset(data["projects"]))


def body(inputs, **fields):
    return {"schema_version": SCHEMA_VERSION, "access_domain": inputs["grant"]["corpus"], **fields}


class Bank:
    def __init__(self, inputs, root):
        self.inputs, self.corpus = inputs, Corpus(inputs, root)
        self.open()

    def open(self):
        self.tools = records.SessionTools(
            self.corpus.catalog, archive.ObjectStore(self.corpus.root / "central/objects")
        )

    def restart(self):
        self.corpus.restart()
        self.open()

    def ask(self, name, request, now=None, granted=None):
        clock = self.inputs["clock"]["now"] if now is None else now
        return records.call(self.tools, name, granted or grant(self.inputs), request, clock)

    def uid(self, name):
        return next(item["session_uid"] for item in self.inputs["sessions"] if item["name"] == name)

    def revoke(self, name, state="deleted"):
        catalog, domain = self.corpus.catalog, self.inputs["grant"]["corpus"]
        found = catalog.session(domain, self.uid(name))
        return catalog.set_state(domain, self.uid(name), state, found["revision"])

    def protected(self):
        return {name: rows for name, rows in self.corpus.protected().items() if name != "session_cursor"}

    def counter(self, name):
        return self.tools.counter(self.inputs["grant"]["corpus"], name)

    def short(self, uid):
        return next(item["name"] for item in self.inputs["sessions"] if item["session_uid"] == uid)


def listed(bank, answer):
    return [bank.short(item["session_uid"]) for item in answer["sessions"]]


def unnamed(bank: Bank, named: str = "") -> dict[str, Any]:
    """Add an indexed session of the fixture project whose events name no project, or also `named`; cite its call."""
    item = {**bank.inputs["sessions"][1], "session_uid": "swarm-fixture:claude:worker-d:tools-unnamed"}
    owner = item["project"]
    fields = {**session_inputs(bank.inputs, item), "owner": owner}
    session = Session({**fields, "grant": {**fields["grant"], "projects": [named or owner, owner]}}, bank.corpus.root)
    session.batches = BATCH_SPAN * len(bank.inputs["sessions"])
    call = {"kind": "tool_call", "tool_name": "Bash", "tool_input": {"command": PROBE}, "tool_use_id": "toolu_unnamed"}
    turns = [[call], [{"kind": "user_text", "text": PROBE}]] if named else [[call]]
    assert session.append(turns)["state"] == "committed"
    session.build()
    session.validate()
    session.activate("current", 0)
    return records.citation(session.chunks("current")[0])


def reads(bank: Bank, cited: dict[str, Any], granted: Grant | None = None) -> dict[str, dict[str, Any]]:
    asked = {
        "session_list": body(bank.inputs),
        "session_search": body(bank.inputs, query=PROBE),
        "session_get": body(bank.inputs, session_uid=cited["session_uid"]),
        "session_records": body(bank.inputs, citation=cited),
    }
    answers = {name: bank.ask(name, request, granted=granted) for name, request in asked.items()}
    return {name: {**answer, "operation_id": name} for name, answer in answers.items()}


def finds(answers: dict[str, dict[str, Any]], cited: dict[str, Any]) -> bool:
    uid = cited["session_uid"]
    return (
        uid in [item["session_uid"] for item in answers["session_list"]["sessions"]]
        and [item["session_uid"] for item in answers["session_search"]["results"]] == [uid]
        and answers["session_get"]["session"]["project_ids"] == []
        and [item["event_id"] for item in answers["session_records"]["records"]] == cited["event_ids"]
    )


def walk(bank, request, now=None):
    pages, answer = [], bank.ask("session_list", request, now)
    for _ in range(MAX_PAGES):
        pages.append(listed(bank, answer))
        if answer["next_cursor"] is None:
            return pages
        answer = bank.ask("session_list", {**request, "cursor": answer["next_cursor"]}, now)
    raise AssertionError("the listing never ended")


def hit(bank):
    answer = bank.ask("session_search", body(bank.inputs, query=bank.inputs["queries"]["hit"], context=0))
    return answer, answer["results"][0]


def authoritative(bank, cited, records_answer):
    domain, store = bank.inputs["grant"]["corpus"], archive.ObjectStore(bank.corpus.root / "central/objects")
    events = bank.corpus.catalog.events(domain, cited["session_uid"], cited["source_generation"])
    by_id = {event["event_id"]: event for event in events}
    for item in records_answer["records"]:
        event = by_id[item["event_id"]]
        reference = {"access_domain": domain, **{key: cited[key] for key in ("session_uid", "source_generation")}}
        reference.update(byte_start=event["byte_start"], byte_end=event["byte_end"])
        raw = archive.source_range(bank.corpus.catalog, store, grant(bank.inputs), reference)
        assert item["record"] == event["record"] and item["source_text"].encode() == raw
        assert json.loads(raw) == event["record"] and item["normalized_hash"] == event["normalized_hash"]
    return True


def outline(answer):
    return [
        {key: item[key] for key in ("sequence", "cited", "kind", "timestamp", "task_id", "project_id")}
        for item in answer["records"]
    ]


def refused(answer):
    return {"state": answer["state"], "error": answer.get("error")}


def metric(bank, name):
    return {
        "access_domain": bank.inputs["grant"]["corpus"],
        "principal": bank.inputs["grant"]["principal"],
        "value": bank.counter(name),
    }


ADDED = ("citation", "omitted_chars", "session")


def same_as_accepted_search(bank, answer):
    request = body(bank.inputs, query=bank.inputs["queries"]["hit"], context=0)
    accepted = search_api.search(bank.tools.searcher, grant(bank.inputs), request)
    shown = {**answer, "results": [{k: v for k, v in item.items() if k not in ADDED} for item in answer["results"]]}
    return all(shown[key] == value for key, value in accepted.items() if key not in ("operation_id",))


def positive(inputs, root):
    bank = Bank(inputs, root)
    before = bank.protected()
    pages = walk(bank, body(inputs, limit=2))
    searched, top = hit(bank)
    cited = top["citation"]
    expanded = bank.ask("session_records", body(inputs, citation=cited, after=1))
    got = bank.ask("session_get", body(inputs, session_uid=cited["session_uid"]))
    resume_keys = sorted(key for item in searched["results"] for key in item if "resume" in key)
    assert pages == [["kernel", "lock"], ["readme"]] and bank.short(top["session_uid"]) == "lock"
    assert (
        expanded["complete"]
        and [item["event_id"] for item in expanded["records"] if item["cited"]] == cited["event_ids"]
    )
    assert authoritative(bank, cited, expanded) and not resume_keys and bank.protected() == before
    assert same_as_accepted_search(bank, searched)
    second = Bank(inputs, root / "second")
    assert walk(second, body(inputs, limit=2)) == pages and hit(second)[1]["citation"] == cited
    return {
        "list_pages": pages,
        "search": {
            "mode": searched["mode"],
            "vector": searched["vector"],
            "top": {
                "session": bank.short(top["session_uid"]),
                "kind": top["kind"],
                "truncated": top["truncated"],
                "omitted_chars": top["omitted_chars"],
                "session_metadata": top["session"],
                "citation_sequences": [cited["first_sequence"], cited["last_sequence"]],
                "citation_events": len(cited["event_ids"]),
            },
            "resume_fields_in_results": resume_keys,
        },
        "expansion": {
            "complete": expanded["complete"],
            "truncated": expanded["truncated"],
            "total": expanded["total"],
            "records": outline(expanded),
        },
        "expansion_matches_catalog_and_archive": True,
        "session_get": {key: value for key, value in got["session"].items() if key != "session_uid"},
        "second_fixture_matches": True,
        "authoritative_state_unchanged": True,
        records.RESOLUTION_FAILURES: metric(bank, records.RESOLUTION_FAILURES),
    }


def rejection(inputs, root):
    bank = Bank(inputs, root)
    _, top = hit(bank)
    cited = top["citation"]
    readme = bank.ask("session_search", body(inputs, query=inputs["queries"]["readme"]))["results"][0]["citation"]
    narrow = grant(inputs, narrow=True)
    narrowed = {
        "search_under_a_narrow_grant": bank.ask(
            "session_search", body(inputs, query=inputs["queries"]["hit"]), None, narrow
        ),
        "records_under_a_narrow_grant": bank.ask("session_records", body(inputs, citation=cited), None, narrow),
    }
    first = bank.ask("session_list", body(inputs, limit=1))
    revision = bank.revoke("lock")
    restricted = bank.revoke("readme", "restricted")
    before = bank.protected()
    stale = {**cited, "first_sequence": cited["first_sequence"] + 1}
    attempts = {
        "records_after_deletion": bank.ask("session_records", body(inputs, citation=cited)),
        "alias_get_session_segment_after_deletion": bank.ask("get_session_segment", body(inputs, citation=cited)),
        "alias_get_session_after_deletion": bank.ask("get_session", body(inputs, session_uid=cited["session_uid"])),
        "session_get_after_deletion": bank.ask("session_get", body(inputs, session_uid=cited["session_uid"])),
        "records_after_restriction": bank.ask("session_records", body(inputs, citation=readme)),
        "alias_get_session_segment_after_restriction": bank.ask("get_session_segment", body(inputs, citation=readme)),
        "records_under_a_narrow_grant": narrowed["records_under_a_narrow_grant"],
    }
    searched = bank.ask("search_sessions", body(inputs, query=inputs["queries"]["hit"]))
    listing = bank.ask("list_sessions", body(inputs))
    scoped = {
        "foreign_corpus": bank.ask("session_list", {**body(inputs), "access_domain": inputs["foreign_corpus"]}),
        "cursor_from_another_grant": bank.ask(
            "session_list", body(inputs, limit=1, cursor=first["next_cursor"]), None, narrow
        ),
        "stale_citation": bank.ask(
            "session_records", body(inputs, citation={**stale, "session_uid": bank.uid("kernel")})
        ),
    }
    unsupported = {
        "old_schema_version": bank.ask("session_list", {**body(inputs), "schema_version": "1.0"}),
        "unknown_field": bank.ask("session_get", body(inputs, session_uid=bank.uid("kernel"), resume=True)),
        "malformed_citation": bank.ask("session_records", body(inputs, citation={"session_uid": bank.uid("kernel")})),
    }
    rejected = {**attempts, **scoped, **unsupported}
    diagnostics = json.dumps(rejected, ensure_ascii=False)
    untouched = bank.protected() == before
    assert all(answer["state"] == "rejected" for answer in rejected.values())
    assert {answer["error"]["class"] for answer in attempts.values()} == {"evidence_unavailable"}
    assert {answer["error"]["class"] for answer in unsupported.values()} == {"invalid_request"}
    assert narrowed["search_under_a_narrow_grant"]["results"] == []
    assert searched["results"] == [] and listed(bank, listing) == ["kernel"] and untouched
    assert not any(hidden in diagnostics for hidden in HIDDEN)
    failures = bank.counter(records.RESOLUTION_FAILURES)
    kernel = bank.ask("session_search", body(inputs, query="kernel feed"))["results"][0]["citation"]
    corrected = bank.ask("session_records", body(inputs, citation=kernel))
    assert corrected["state"] == "answered" and bank.counter(records.RESOLUTION_FAILURES) == failures
    return {
        "revoked_revisions": {"deleted": revision, "restricted": restricted},
        "rejected": {name: refused(answer) for name, answer in attempts.items()},
        "narrow_grant_search_results": len(narrowed["search_under_a_narrow_grant"]["results"]),
        "alias_search_results_after_revocation": len(searched["results"]),
        "alias_list_after_revocation": listed(bank, listing),
        "alias_metadata": listing["alias"],
        "scope_and_cursor": {name: refused(answer) for name, answer in scoped.items()},
        "unsupported": {name: refused(answer) for name, answer in unsupported.items()},
        "protected_state_unchanged": untouched,
        "hidden_names_absent_from_diagnostics": True,
        "corrected_with_a_new_citation": {"state": corrected["state"], "records": len(corrected["records"])},
        records.RESOLUTION_FAILURES: metric(bank, records.RESOLUTION_FAILURES),
        records.ALIAS_CALLS: metric(bank, records.ALIAS_CALLS),
    }


class Recorder:
    def __init__(self):
        self.names = []

    def tool(self, name=None, output_schema: None = None):
        def register(function):
            self.names.append(name or function.__name__)
            return function

        return register


def registered(environment):
    recorder = Recorder()
    with mock.patch.dict(os.environ, environment, clear=False):
        for key in (mcp_sessions.CATALOG_ENV, mcp_sessions.ALIASES_ENV):
            if key not in environment:
                os.environ.pop(key, None)
        mcp_sessions.register(recorder)
    return sorted(recorder.names)


def unrevoked(protected, session_uid):
    kept = [row for row in protected["session_record"] if row[1] != session_uid]
    return {**protected, "session_record": kept}


def rollback(bank, root, before):
    catalog = str(root / "central/catalog.sqlite3")
    shown = registered({mcp_sessions.CATALOG_ENV: catalog})
    aliased = registered({mcp_sessions.CATALOG_ENV: catalog, mcp_sessions.ALIASES_ENV: "1"})
    hidden = registered({})
    inputs = bank.inputs
    accepted = search_api.search(bank.tools.searcher, grant(inputs), body(inputs, query=inputs["queries"]["hit"]))
    store = archive.ObjectStore(root / "central/objects")
    complete = archive.evidence(bank.corpus.catalog, store, grant(inputs), inputs["grant"]["corpus"], bank.uid("lock"))
    assert hidden == [] and len(shown) == 4 and len(aliased) == 4 + len(records.ALIASES)
    assert accepted["state"] == "answered" and accepted["results"] and complete["complete"]
    assert unrevoked(bank.protected(), bank.uid("kernel")) == unrevoked(before, bank.uid("kernel"))
    return {
        "tools_with_catalog": shown,
        "tools_with_aliases": aliased,
        "tools_hidden": hidden,
        "accepted_search_after_hiding": {"state": accepted["state"], "results": len(accepted["results"])},
        "archive_evidence_after_hiding": {"complete": complete["complete"], "sources": len(complete["sources"])},
        "authoritative_state_matches_case_start": True,
        "rows_the_tools_write": [
            "session_cursor rows",
            "evidence_reference_resolution_failures, session_alias_calls and session_search_scope_rejections counters",
        ],
    }


def expand(bank, request, cursor, now):
    pages = []
    for _ in range(MAX_PAGES):
        if cursor is None:
            return pages
        answer = bank.ask("session_records", {**request, "cursor": cursor}, now)
        pages.append(answer["records"])
        cursor = answer["next_cursor"]
    raise AssertionError("the expansion never ended")


def cursor_rows(bank):
    return bank.corpus.catalog.db.execute("SELECT COUNT(*) FROM session_cursor").fetchone()[0]


def recovery(inputs, root):
    bank = Bank(inputs, root)
    clock = inputs["clock"]
    before = bank.protected()
    first = bank.ask("session_list", body(inputs, limit=1))
    page = bank.ask("session_list", body(inputs, limit=1, cursor=first["next_cursor"]))
    _, top = hit(bank)
    expansion = body(inputs, citation=top["citation"], after=1, limit=2)
    head = bank.ask("session_records", expansion)
    rows, objects = (
        cursor_rows(bank),
        sorted(path.name for path in (root / "central/objects").rglob("*") if path.is_file()),
    )
    bank.restart()
    rows_after_restart = cursor_rows(bank)
    survived = {name: len(table) for name, table in bank.protected().items()}
    resumed = bank.ask("session_list", body(inputs, limit=1, cursor=first["next_cursor"]), clock["later"])
    replayed = bank.ask("session_list", body(inputs, limit=1, cursor=first["next_cursor"]), clock["later"])
    tail = expand(bank, expansion, head["next_cursor"], clock["later"])
    rows_after_tail = cursor_rows(bank)
    tail_again = expand(bank, expansion, head["next_cursor"], clock["later"])
    rows_after_replay = cursor_rows(bank)
    expired = bank.ask("session_list", body(inputs, limit=1, cursor=first["next_cursor"]), clock["expired"])
    fresh = bank.ask("session_list", body(inputs, limit=1), clock["expired"])
    bank.revoke("kernel", "restricted")
    moved = bank.ask("session_list", body(inputs, limit=1, cursor=fresh["next_cursor"]), clock["expired"])
    restarted = bank.ask("session_list", body(inputs, limit=1), clock["expired"])
    newer = bank.ask("session_list", body(inputs, limit=1, cursor=restarted["next_cursor"]), clock["expired"])
    stale_again = bank.ask("session_list", body(inputs, limit=1, cursor=fresh["next_cursor"]), clock["expired"])
    joined = [item["sequence"] for item in head["records"]] + [item["sequence"] for chunk in tail for item in chunk]
    assert resumed == page == replayed and joined == sorted(set(joined)) and len(joined) == head["total"]
    assert tail_again == tail and rows_after_replay == rows_after_tail >= rows
    assert expired["error"]["detail"] == records.CURSOR_EXPIRED and moved["error"]["detail"] == records.CURSOR_MOVED
    assert listed(bank, restarted) == ["lock"] and listed(bank, newer) == ["readme"] and stale_again == moved
    after = bank.protected()
    changed = sorted(row[1] for row in set(after["session_record"]) - set(before["session_record"]))
    objects_after = sorted(path.name for path in (root / "central/objects").rglob("*") if path.is_file())
    assert unrevoked(after, bank.uid("kernel")) == unrevoked(before, bank.uid("kernel"))
    assert rows_after_restart == rows and survived == {name: len(table) for name, table in before.items()}
    assert objects_after == objects and changed == [bank.uid("kernel")]
    return {
        "cursor_page_before_restart": listed(bank, page),
        "cursor_page_after_restart_identical": resumed == page,
        "cursor_replay_identical": replayed == resumed,
        "expansion_across_restart": {"head": outline(head), "tail_pages": len(tail), "sequences": joined},
        "expansion_replay_identical": tail_again == tail,
        "cursor_rows": {"before_restart": rows, "after_tail": rows_after_tail, "after_replay": rows_after_replay},
        "expired_cursor": refused(expired),
        "changed_listing_cursor": refused(moved),
        "stale_cursor_after_newer_listing": refused(stale_again),
        "listing_restarted_without_cursor": [listed(bank, restarted), listed(bank, newer)],
        "durability": {
            "cursor_rows_survived_restart": {"before": rows, "after": rows_after_restart},
            "authoritative_rows_survived_restart": survived,
            "archive_objects_unchanged": {"before": len(objects), "after": len(objects_after)},
            "expired": {
                "lifetime": refused(expired)["error"]["class"],
                "listing_changed": refused(moved)["error"]["class"],
            },
            "authoritative_rows_changed": [bank.short(uid) for uid in changed],
        },
        "rollback_rehearsal": rollback(bank, bank.corpus.root, before),
        records.RESOLUTION_FAILURES: metric(bank, records.RESOLUTION_FAILURES),
    }


CASES = {"a": positive, "b": rejection, "c": recovery}


def run_case(case):
    inputs = json.loads(FIXTURE.read_text(encoding="utf-8"))
    record = {
        "case": f"T-SV2-IDX-05-{case.upper()}",
        "evidence_class": EVIDENCE_CLASS,
        "input_sha256": {FIXTURE.name: hashlib.sha256(FIXTURE.read_bytes()).hexdigest()},
    }
    with tempfile.TemporaryDirectory() as folder:
        try:
            observed = CASES[case](inputs, Path(folder))
        except AssertionError:
            failed = traceback.extract_tb(sys.exc_info()[2])[-1]
            reproduce = {"fixture": f"tests/fixtures/swarm_v2/{FIXTURE.name}", "case": case, "line": failed.lineno}
            return {**record, "state": "failed", "reproduce": {**reproduce, "assertion": failed.line}}
    return {**record, "state": "passed", "observed": observed}


class Shelf:
    """The stored packs and lessons of one access domain, each text kept once as a pack and once as a lesson."""

    def __init__(self, catalog: Catalog, domain: str) -> None:
        self.catalog, self.domain, self.propagator = catalog, domain, revocation.Propagator(catalog)

    def name(self, owner: str, project: str) -> None:
        """Let an event of the owner's session name the project."""
        event = {"sequence": 1, "byte_start": 0, "byte_end": 1, "project_id": project, "record": {"kind": "meta"}}
        scope = {"schema_version": SCHEMA_VERSION, "access_domain": self.domain, "owner_project": owner}
        batch = {"batch_id": f"{owner}-{project}", "session_uid": "s", "source_generation": project, "events": [event]}
        answer = ingest(self.catalog, Grant("w", self.domain, frozenset({owner, project})), {**scope, **batch})
        assert answer["state"] == "committed", answer

    def session(self, owner: str, *projects: str) -> str:
        uid = stored_identity(owner, "s")
        self.catalog.register(SessionSource(self.domain, uid, "g", "claude", uid, "retain-until-deleted"))
        for project in projects:
            self.name(owner, project)
        return uid

    def put(self, name: str, text: str, *sessions: str) -> None:
        self.propagator.put_pack(self.domain, name, {"text": text}, list(sessions))
        self.propagator.put_lesson(self.domain, name, text, list(sessions))

    def read(self, name: str, *projects: str, **owners: list[str]) -> list[str | None]:
        """What a reader of the projects gets for the pack and the lesson; a refusal stands as its words."""
        grant = Grant("r", self.domain, frozenset(projects))
        answers: list[str | None] = []
        for reader in (self.propagator.pack, self.propagator.lesson):
            try:
                answers.append(reader(grant, self.domain, name, **owners)["text"])
            except revocation.Withheld as error:
                answers.append(str(error))
        return answers

    def revoke(self, uid: str) -> list[list[str]]:
        self.catalog.set_state(self.domain, uid, "deleted", 1, 10.0)
        notices = self.propagator.catch_up(self.domain, 11.0)
        return [notice["references"] for notice in notices if notice["consumer"] != "search"]


REFUSED = [revocation.WITHHELD] * 2
KEYED_BY_NAME = (
    """CREATE TABLE context_pack (
        access_domain TEXT NOT NULL, pack_id TEXT NOT NULL, body TEXT NOT NULL, sessions TEXT NOT NULL,
        owners TEXT NOT NULL, PRIMARY KEY (access_domain, pack_id))""",
    """CREATE TABLE derived_lesson (
        access_domain TEXT NOT NULL, lesson_id TEXT NOT NULL, text TEXT, support TEXT NOT NULL, state TEXT NOT NULL,
        owners TEXT NOT NULL, PRIMARY KEY (access_domain, lesson_id))""",
)


def names_apart(catalog: Catalog) -> None:
    shelf = Shelf(catalog, "names")
    first, second = shelf.session("a"), shelf.session("b")
    shelf.put("same", "of a", first)
    shelf.put("same", "of b", second)
    assert shelf.read("same", "a") == ["of a"] * 2
    assert shelf.read("same", "b") == ["of b"] * 2
    assert shelf.read("same", "c") == shelf.read("missing", "c") == REFUSED
    shelf.put("same", "of a again", first)
    assert shelf.read("same", "a") == ["of a again"] * 2 and shelf.read("same", "b") == ["of b"] * 2
    for reader in (shelf.propagator.pack, shelf.propagator.lesson):
        with pytest.raises(revocation.Ambiguous) as raised:
            reader(Grant("r", "names", frozenset({"a", "b"})), "names", "same")
        assert str(raised.value) == f"{revocation.AMBIGUOUS}: [['a'], ['b']]"
    assert shelf.read("same", "a", "b", owners=["b"]) == ["of b"] * 2
    assert shelf.read("same", "a", owners=["b"]) == shelf.read("same", "a", "b", owners=["a", "b"]) == REFUSED


def projects_asked(catalog: Catalog) -> None:
    shelf = Shelf(catalog, "projects")
    mixed, plain = shelf.session("a", "b"), shelf.session("c")
    shelf.put("mixed", "of a and b", mixed)
    shelf.put("both", "of all", mixed, plain)
    assert shelf.read("mixed", "a") == shelf.read("missing", "a") == REFUSED
    assert shelf.read("mixed", "a", "b") == ["of a and b"] * 2
    assert shelf.read("both", "a", "c") == REFUSED and shelf.read("both", "a", "b", "c") == ["of all"] * 2
    shelf.put("later", "of c", plain)
    assert shelf.read("later", "c") == ["of c"] * 2
    shelf.name("c", "d")
    assert shelf.read("later", "c") == REFUSED and shelf.read("later", "c", "d") == ["of c"] * 2
    shelf.revoke(mixed)
    assert shelf.read("both", "a", "c", "d") == REFUSED
    assert shelf.read("both", "a", "b", "c", "d") == [revocation.WITHHELD, "of all"]


def revocation_reaches(catalog: Catalog) -> None:
    shelf = Shelf(catalog, "revoked")
    first, second = shelf.session("a"), shelf.session("b")
    shelf.put("same", "of a", first)
    shelf.put("same", "of b", second)
    shelf.put("same", "of both", first, second)
    assert shelf.propagator.exposures("revoked", first) == {"context_pack": 2, "derived_lesson": 2}
    assert shelf.revoke(first) == [["same"], ["same"]]
    assert shelf.propagator.exposures("revoked", first) == {}
    assert shelf.propagator.exposures("revoked", second) == {"context_pack": 1, "derived_lesson": 2}
    assert shelf.read("same", "a") == [revocation.WITHHELD, None] and shelf.read("same", "b") == ["of b"] * 2
    assert shelf.read("same", "a", "b", owners=["a", "b"]) == [revocation.WITHHELD, "of both"]


def stored_before(catalog: Catalog) -> None:
    shelf = Shelf(catalog, "before")
    mixed, plain = shelf.session("a", "b"), shelf.session("c")
    for table in ("context_pack", "derived_lesson"):
        catalog.db.execute(f"DROP TABLE {table}")
    for statement in KEYED_BY_NAME:
        catalog.db.execute(statement)
    pack = "INSERT INTO context_pack VALUES ('before', ?, ?, ?, ?)"
    lesson = "INSERT INTO derived_lesson VALUES ('before', ?, ?, ?, ?, ?)"
    for name, uid, owner in (("mixed", mixed, "a"), ("plain", plain, "c")):
        catalog.db.execute(pack, (name, json.dumps({"text": name}), json.dumps([uid]), json.dumps([owner])))
        catalog.db.execute(lesson, (name, name, json.dumps([uid]), "inferred", json.dumps([owner])))
    owners = json.dumps(["a", "c"])
    catalog.db.execute(lesson, ("narrowed", "of both", json.dumps([plain]), "revalidated", owners))
    catalog.db.execute(lesson, ("redacted", None, "[]", "redacted", owners))
    for _ in range(2):
        shelf = Shelf(catalog, "before")
        assert shelf.read("plain", "c") == ["plain"] * 2
        assert shelf.read("mixed", "a") == REFUSED and shelf.read("mixed", "a", "b") == ["mixed"] * 2
        for name in ("narrowed", "redacted"):
            assert shelf.read(name, "a", "b", "c") == REFUSED
    shelf.put("plain", "of a and b", mixed)
    assert shelf.read("plain", "c") == ["plain"] * 2 and shelf.read("plain", "a", "b") == ["of a and b"] * 2


PACK_CASES = {case.__name__: case for case in (names_apart, projects_asked, revocation_reaches, stored_before)}


def outcomes(catalog: Catalog) -> dict[str, str]:
    """How each case ends on this catalog, so that one that fails hides no other."""
    ended = {}
    for name, case in PACK_CASES.items():
        try:
            case(catalog)
            ended[name] = "holds"
        except Exception as error:
            ended[name] = f"{type(error).__name__}: {error}"
    return ended
