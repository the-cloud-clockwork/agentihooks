import io
import json
import sys
import threading
from collections.abc import Collection
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm_ledger import api_service, ledger_task_duplicates
from scripts.swarm_ledger import ledger_server as server
from scripts.swarm_ledger.repository import host_entries

HOST = "ledger.test"


def handler(path: str, cls: Any = None, **headers: str) -> Any:
    cls = cls or server.Handler
    h = cls.__new__(cls)
    h.path, h.headers, h.principal, h.sent = path, {"Host": HOST, **headers}, None, []
    h.send = lambda code, body, ctype: h.sent.append((code, body, ctype))
    return h


class StubBudget:
    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.published: list[list[str]] = []

    def publish(self, rejected: Collection[str]) -> None:
        self.published.append(list(rejected))


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(server, "ALLOWED_HOSTS", {HOST})
    for name in ("relay_to_inbox", "doctor_phrase", "deliver_alerts"):
        monkeypatch.setattr(api_service, name, lambda *args: None)
    monkeypatch.setattr(api_service.talk, "Budget", StubBudget)


def test_a_page_save_answers_applied_rejected_and_bounded_warnings(
    quiet: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []
    warnings = ["w" * 1500, *(f"w{n}" for n in range(30))]

    def apply_ops(slug, changes, ops, gate):
        calls.append((slug, changes, ops, gate))
        return {"_meta": {"rev": 7, "warnings": warnings}}, ["b"]

    monkeypatch.setattr(server, "repository", SimpleNamespace(apply_ops=apply_ops))
    h = handler("/api/demo", cls=api_service.WriteHandler)
    h.reply_state("demo", ops=[{"id": "a"}, {"id": "b"}], refusals={"c": "refused c"})
    gate = calls[0][3]
    assert calls == [("demo", None, [{"id": "a"}, {"id": "b"}], gate)]
    budget = gate.inner.inner.inner
    assert (type(gate).__name__, gate.slug, budget.slug, budget.published) == ("Fence", "demo", "demo", [["b"]])
    assert h.sent == [
        (
            200,
            json.dumps(
                {
                    "applied": ["a"],
                    "rejected": ["b", "c"],
                    "_meta": {"rev": 7, "warnings": ["w" * 1000, *(f"w{n}" for n in range(19))]},
                }
            ),
            "application/json",
        )
    ]


def test_the_retired_whole_ledger_read_answers_gone_with_the_new_address(quiet, monkeypatch):
    h = handler("/api/demo")
    h.exists = lambda slug: slug == "demo"
    h.do_GET()
    assert h.sent == [(410, "read the ledger from /api/v1/ledgers/demo", "text/plain")]


def test_health_reports_the_served_ledger_folder_without_a_server_process(quiet, tmp_path, monkeypatch):
    monkeypatch.setattr(server.core, "LEDGER_DIR", tmp_path)
    h = handler("/healthz?probe=1")
    h.do_GET()
    assert [(code, json.loads(body), ctype) for code, body, ctype in h.sent] == [
        (200, {"dir": str(tmp_path)}, "application/json")
    ]


def test_a_ledger_request_is_judged_against_that_ledgers_token(quiet, monkeypatch):
    seen = []
    monkeypatch.setattr(server, "repository", SimpleNamespace(token=lambda slug: f"token {slug}"))
    monkeypatch.setattr(server.authority, "principal", lambda *args: seen.append(args) or "operator")
    h = handler("/api/demo", **{"X-Ledger-Token": "given", "X-Ledger-Agent": "engineer@a1-1"})
    assert h.refused("demo") is False
    assert (seen, h.principal) == ([("token demo", "demo", "given", "engineer@a1-1")], "operator")


def test_a_save_to_a_ledger_without_tasks_checks_against_no_task_ids(quiet, monkeypatch):
    monkeypatch.setattr(server, "repository", SimpleNamespace(get_document=lambda slug: {"title": "Demo"}))
    body = json.dumps({"changes": [{"path": "title", "value": "Renamed"}]}).encode()
    h = handler(
        "/api/demo",
        cls=api_service.WriteHandler,
        **{"Content-Type": "application/json", "Content-Length": str(len(body))},
    )
    h.rfile, h.exists, h.refused = io.BytesIO(body), lambda slug: True, lambda slug=None: False
    h.reply_state = lambda *args: h.sent.append(args)
    h.do_PUT()
    assert h.sent == [("demo", [{"path": "title", "value": "Renamed"}], [], {}, ledger_task_duplicates.Screen())]


@pytest.mark.feature("ledger-first-visit-warm")
def test_serve_runs_the_ledger_watch_on_a_daemon_thread(monkeypatch, tmp_path):
    threads, steps = [], []

    class Thread:
        def __init__(self, **kwargs):
            threads.append(kwargs)

        def start(self):
            pass

    class Server:
        def __init__(self, address, handler_class, bind_and_activate=True):
            pass

        def server_bind(self):
            steps.append("bind")

        def server_activate(self):
            steps.append("activate")

        def serve_forever(self, poll_interval):
            steps.append(("serve", poll_interval, sys.getswitchinterval()))

        def drained(self, timeout):
            steps.append(("drained", timeout))
            return True

        def server_close(self):
            steps.append("close")

    monkeypatch.setattr(server.threading, "Thread", Thread)
    monkeypatch.setattr("scripts.swarm_ledger.outbox_host.running", lambda repository: nullcontext())
    monkeypatch.setattr(server, "ThreadingHTTPServer", Server)
    monkeypatch.setattr(server, "HUB", SimpleNamespace(drain=lambda: steps.append("drain")))
    monkeypatch.setattr(server.server_lifetime, "watch", lambda *args: threading.Event())
    monkeypatch.setattr(server, "PIDFILE", tmp_path / ".server.pid")
    server.serve()
    watching = threads[0].pop("kwargs")["stopping"]
    assert watching.is_set()
    assert threads[0]["target"].__wrapped__ is server.watch_ledgers
    assert [{**t, "args": tuple(type(a) for a in t["args"])} for t in threads[:3]] == [
        {"target": threads[0]["target"], "args": (Server,), "daemon": True},
        {"target": server.answer_reloads, "args": (Server,), "daemon": True},
        {"target": server.refresh_streams, "args": (list,), "daemon": True},
    ]
    assert [(t["target"].__wrapped__, t["daemon"]) for t in threads[3:]] == [
        (server.follow_shared, True),
        (server.keep_parts, True),
        (server.keep_answers, True),
    ]
    assert steps == [
        "bind",
        "activate",
        ("serve", server.POLL_S, pytest.approx(0.0005)),
        "drain",
        ("drained", server.DRAIN_S),
        "close",
    ]


def test_a_successor_without_a_carry_refreshes_every_view_it_warmed(monkeypatch, tmp_path):
    class Lease:
        def __init__(self, directory):
            pass

        def acquire(self, claimant, wait):
            return self

        def release(self):
            pass

    monkeypatch.setattr(server.server_handoff, "inherited", lambda: object())
    monkeypatch.setattr(server.server_handoff, "announce", lambda held: None)
    monkeypatch.setattr(server.stored, "generations", lambda: {})
    monkeypatch.setattr(server, "warm_modules", lambda: None)
    monkeypatch.setattr(server, "warm", lambda: None)
    monkeypatch.setattr(server, "warm_streams", lambda: ["demo", "other"])
    monkeypatch.setattr(server, "take_carry", lambda: None)
    monkeypatch.setattr(
        server,
        "listening",
        lambda held: SimpleNamespace(
            serve_forever=lambda poll: None, drained=lambda timeout: True, server_close=lambda: None
        ),
    )
    threads = []
    monkeypatch.setattr(
        server.threading, "Thread", lambda **kwargs: threads.append(kwargs) or SimpleNamespace(start=lambda: None)
    )
    monkeypatch.setattr("scripts.swarm_ledger.outbox_host.running", lambda repository: nullcontext())
    monkeypatch.setattr(server.server_lifetime, "watch", lambda *args: threading.Event())
    monkeypatch.setattr(server.server_code, "record", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "HUB", SimpleNamespace(drain=lambda: None))
    monkeypatch.setattr(server, "HANDOFF", {})
    monkeypatch.setattr(server, "PIDFILE", tmp_path / ".server.pid")
    server.serve()
    assert [t["args"] for t in threads if t["target"] is server.refresh_streams] == [(["demo", "other"],)]


@pytest.mark.parametrize(("drained", "carried"), [(True, [{"demo": 6}]), (False, [])])
def test_a_drained_server_writes_the_carry_its_successor_asked_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, drained: bool, carried: list[dict[str, int]]
) -> None:
    written: list[dict[str, int]] = []
    monkeypatch.setattr(server.server_handoff, "inherited", lambda: None)
    monkeypatch.setattr(
        server,
        "listening",
        lambda held: SimpleNamespace(
            serve_forever=lambda poll: None, drained=lambda timeout: drained, server_close=lambda: None
        ),
    )
    monkeypatch.setattr(server.threading, "Thread", lambda **kwargs: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr("scripts.swarm_ledger.outbox_host.running", lambda repository: nullcontext())
    monkeypatch.setattr(server.server_lifetime, "watch", lambda *args: threading.Event())
    monkeypatch.setattr(server.server_code, "record", lambda *args, **kwargs: None)
    monkeypatch.setattr(server, "HUB", SimpleNamespace(drain=lambda: None))
    monkeypatch.setattr(server, "HANDOFF", {"since": {"demo": 6}})
    monkeypatch.setattr(server, "write_carry", written.append)
    monkeypatch.setattr(server, "PIDFILE", tmp_path / ".server.pid")
    server.serve()
    assert written == carried


def test_the_ledger_watch_sleeps_two_seconds_between_passes(monkeypatch):
    slept = []

    def sleep(seconds: float, timeout: float | None = None) -> None:
        slept.append(seconds)
        raise StopIteration

    monkeypatch.setattr(server, "reloading", lambda: False)
    monkeypatch.setattr(server, "code_stamp", lambda: 0)
    monkeypatch.setattr(server, "sample_streams", lambda: None)
    monkeypatch.setattr("scripts.scheduler.process_timer.wait", sleep)
    with pytest.raises(StopIteration):
        server.watch_ledgers()
    assert slept == [2.0]


def test_a_clock_turn_that_fails_is_reported_and_the_upkeep_goes_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def turn(*args: object) -> None:
        raise OSError("read only folder")

    def sleep(seconds: float) -> None:
        raise StopIteration

    monkeypatch.setattr(api_service.ledger_clock, "turn", turn)
    monkeypatch.setattr(api_service, "unrelayed", lambda: {})
    monkeypatch.setattr(server, "scheduled_wait", sleep)
    with pytest.raises(StopIteration):
        api_service.upkeep(threading.Event())
    assert capsys.readouterr().err.startswith("ledger clock: read only folder\n")


@pytest.mark.feature("ledger-read-waits-for-no-copy-save")
def test_serve_follows_a_shared_database_on_its_own_daemon_thread(monkeypatch, tmp_path):
    threads, saving = [], []
    copies = SimpleNamespace(worker=None)

    class Thread:
        def __init__(self, **kwargs):
            threads.append(kwargs)

        def start(self):
            pass

    class Server:
        def __init__(self, address, handler_class, bind_and_activate=True):
            pass

        def server_bind(self):
            pass

        def server_activate(self):
            pass

        def serve_forever(self, poll_interval):
            saving.append((copies.worker is not None, host_entries.behind))

        def drained(self, timeout):
            return True

        def server_close(self):
            pass

    monkeypatch.setattr(server.threading, "Thread", Thread)
    monkeypatch.setattr("scripts.swarm_ledger.outbox_host.running", lambda repository: nullcontext())
    monkeypatch.setattr(server, "ThreadingHTTPServer", Server)
    monkeypatch.setattr(server, "HUB", SimpleNamespace(drain=lambda: None))
    monkeypatch.setattr(server.server_lifetime, "watch", lambda *args: threading.Event())
    monkeypatch.setattr(server, "PIDFILE", tmp_path / ".server.pid")
    monkeypatch.setattr(server.storage, "shared", lambda: "postgresql://ledger@db.test/ledger")
    monkeypatch.setattr(server, "stored", SimpleNamespace(copies=copies))
    server.serve()
    assert saving == [(True, 200)]
    assert (copies.worker, host_entries.behind) == (None, 8)
    assert [thread["daemon"] for thread in threads] == [True] * 6
    assert threads[0]["target"].__wrapped__ is server.watch_ledgers
    assert [t["target"] for t in threads[1:3]] == [server.answer_reloads, server.refresh_streams]
    assert [t["target"].__wrapped__ for t in threads[3:]] == [
        server.follow_shared,
        server.keep_parts,
        server.keep_answers,
    ]


def test_the_shared_follow_reads_every_watched_ledger_each_quarter_second(monkeypatch, capsys):
    read, slept = [], []

    def current(slug):
        read.append(slug)
        if slug == "broken":
            raise ValueError("unreadable")

    def sleep(seconds: float, timeout: float | None = None) -> None:
        slept.append(seconds)
        raise StopIteration

    monkeypatch.setattr(server, "SCHEDULER_UNAVAILABLE", threading.Event())
    monkeypatch.setattr(server.HUB, "watched", lambda: ["broken", "kept"])
    monkeypatch.setattr(server.repository, "current", current)
    monkeypatch.setattr("scripts.scheduler.process_timer.wait", sleep)
    with pytest.raises(StopIteration):
        server.follow_shared()
    assert read == ["broken", "kept"]
    assert slept == [0.25]
    assert capsys.readouterr().err == "shared follow broken: unreadable\n"


def test_the_shared_follow_skips_its_pass_while_a_write_holds_the_ledger_lock(monkeypatch):
    read, slept = [], []

    def sleep(seconds: float, timeout: float | None = None) -> None:
        slept.append(seconds)
        raise StopIteration

    monkeypatch.setattr(server, "SCHEDULER_UNAVAILABLE", threading.Event())
    monkeypatch.setattr(server.HUB, "watched", lambda: ["kept"])
    monkeypatch.setattr(server.repository, "current", read.append)
    monkeypatch.setattr("scripts.scheduler.process_timer.wait", sleep)
    held = threading.Lock()
    monkeypatch.setattr(server.core, "LOCK", held)
    with held, pytest.raises(StopIteration):
        server.follow_shared()
    assert read == []
    assert slept == [0.25]
