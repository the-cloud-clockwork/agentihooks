"""Personal and swarm sessions on one host: each sees only its own brain's feed and drains only its own markers."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

import hooks._brain_http as brain_http
from hooks.context import amygdala_hook, brain_adapter, broadcast
from hooks.context import brain_writer_hook as writer
from hooks.context.brain_adapter import BrainEntry
from scripts.swarm import brain_binding

PERSONAL = "https://brain.personal.example"
SWARM = "https://brain.swarm.example"
LESSON = "Pin the shard budget because two brains may learn the same words."
MARKER = {"type": "lesson", "content": LESSON, "attrs": {}}


class Brains:
    def __init__(self):
        self.received: dict[str, list[tuple[str, str]]] = {PERSONAL: [], SWARM: []}
        self.down: set[str] = set()
        self.feeds: dict[str, list[BrainEntry]] = {}

    def post(self, path, body=None, idempotency_key=None, **kw):
        from hooks.config import BRAIN_URL

        if BRAIN_URL in self.down:
            return None
        self.received[BRAIN_URL].append((body["content"], idempotency_key))
        return {"ok": True}

    def fetch(self):
        from hooks.config import BRAIN_URL

        return [BrainEntry(e.id, e.title, e.content) for e in self.feeds[BRAIN_URL]]


@pytest.fixture
def brains(monkeypatch, tmp_path):
    found = Brains()
    monkeypatch.setattr(brain_http, "post", found.post)
    monkeypatch.setattr("hooks.config.reload_brain_env", lambda force=False: {})
    monkeypatch.setattr(broadcast, "BASE_CHANNELS", ("brain", "amygdala"))
    monkeypatch.setattr(brain_adapter, "_get_source", lambda: type("Source", (), {"fetch": lambda s: found.fetch()})())
    found.outbox = tmp_path / "brain-outbox"
    return found


@pytest.fixture
def same_names(monkeypatch):
    moment = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(writer, "datetime", type("Fixed", (), {"now": staticmethod(lambda tz=None: moment)}))
    monkeypatch.setattr(writer, "uuid", type("Uuid", (), {"uuid4": staticmethod(lambda: uuid.UUID(int=7))}))


def client(monkeypatch, url, *, swarm=False, reference="SWARM_BRAIN_API_TOKEN", token="first"):
    monkeypatch.setattr("hooks.config.BRAIN_URL", url)
    monkeypatch.setattr("hooks.config.BRAIN_HTTP_TOKEN", token)
    if swarm:
        binding = {"status": brain_binding.BOUND, "api": url, "api_env": reference}
        monkeypatch.setenv(brain_binding.VARIABLE, json.dumps(binding))
    else:
        monkeypatch.delenv(brain_binding.VARIABLE, raising=False)


def feed_seen(session: str) -> list[str]:
    return [
        m["channel"] + "|" + m["message"]
        for m in broadcast.get_pending_broadcasts(session)
        if m.get("source") == "brain-adapter"
    ]


def publish(brains, monkeypatch, url, *, swarm=False):
    client(monkeypatch, url, swarm=swarm)
    brain_adapter.force_refresh()


def two_feeds(brains):
    brains.feeds[PERSONAL] = [BrainEntry("lessons", "Lessons", LESSON), BrainEntry("mine", "Mine", "personal only")]
    brains.feeds[SWARM] = [BrainEntry("lessons", "Lessons", LESSON), BrainEntry("ours", "Ours", "swarm only")]


def test_each_client_receives_only_its_own_brain_feed(brains, monkeypatch):
    two_feeds(brains)
    publish(brains, monkeypatch, PERSONAL)
    publish(brains, monkeypatch, SWARM, swarm=True)

    client(monkeypatch, PERSONAL)
    personal = feed_seen("personal-session")
    client(monkeypatch, SWARM, swarm=True)
    swarm = feed_seen("swarm-session")

    assert len(personal) == len(swarm) == 2
    assert any("personal only" in m for m in personal) and not any("swarm only" in m for m in personal)
    assert any("swarm only" in m for m in swarm) and not any("personal only" in m for m in swarm)
    assert {m.split("|")[0] for m in personal}.isdisjoint({m.split("|")[0] for m in swarm})


def test_a_source_change_reconciles_only_its_own_brain(brains, monkeypatch):
    two_feeds(brains)
    publish(brains, monkeypatch, PERSONAL)
    publish(brains, monkeypatch, SWARM, swarm=True)
    client(monkeypatch, SWARM, swarm=True)
    before = feed_seen("swarm-session")

    brains.feeds[PERSONAL] = [BrainEntry("mine", "Mine", "personal changed")]
    publish(brains, monkeypatch, PERSONAL)

    client(monkeypatch, SWARM, swarm=True)
    assert feed_seen("swarm-session") == before
    client(monkeypatch, PERSONAL)
    assert [m for m in feed_seen("personal-session") if "personal changed" in m]
    assert not [m for m in feed_seen("personal-session") if LESSON in m]


def test_a_route_change_never_republishes_the_old_brain_feed(brains, monkeypatch):
    two_feeds(brains)
    publish(brains, monkeypatch, PERSONAL)
    publish(brains, monkeypatch, SWARM, swarm=True)

    publish(brains, monkeypatch, SWARM)

    client(monkeypatch, SWARM, swarm=True)
    assert not any("personal only" in m for m in feed_seen("swarm-session"))
    client(monkeypatch, PERSONAL)
    assert any("personal only" in m for m in feed_seen("personal-session"))


def test_a_publish_retires_unscoped_feed_entries_left_by_an_older_install(brains, monkeypatch):
    two_feeds(brains)
    broadcast.reconcile_channel_broadcasts(
        "brain", [{"message": "[Mine]\nlegacy personal", "source": "brain-adapter", "persistent": True}]
    )
    broadcast.create_broadcast("coordination", channel="brain")

    publish(brains, monkeypatch, SWARM, swarm=True)

    assert not any("legacy personal" in m for m in feed_seen("swarm-session"))
    assert [m["message"] for m in broadcast._load_broadcasts() if m.get("channel") == "brain"] == ["coordination"]
    assert broadcast.retire_channel_source("brain", "brain-adapter") == 0


def test_retiring_unscoped_entries_locks_the_shared_broadcast_file(brains, monkeypatch):
    import contextlib

    locked = []
    real_lock = broadcast._file_lock

    @contextlib.contextmanager
    def recording_lock(path):
        locked.append(path)
        with real_lock(path):
            yield

    monkeypatch.setattr(broadcast, "_file_lock", recording_lock)
    assert broadcast.retire_channel_source("brain", "brain-adapter") == 0
    assert locked == [broadcast._broadcast_path()]


def test_a_wildcard_subscriber_never_reads_another_brain_feed(brains, monkeypatch):
    two_feeds(brains)
    publish(brains, monkeypatch, PERSONAL)
    publish(brains, monkeypatch, SWARM, swarm=True)
    monkeypatch.setattr(broadcast, "BASE_CHANNELS", ("*",))

    client(monkeypatch, SWARM, swarm=True)

    assert not any("personal only" in m for m in feed_seen("swarm-session"))
    assert any("swarm only" in m for m in feed_seen("swarm-session"))


def test_fleet_emergency_channels_reach_every_brain_audience(brains, monkeypatch):
    two_feeds(brains)
    publish(brains, monkeypatch, PERSONAL)
    broadcast.create_broadcast("fleet halt", severity="critical", channel="amygdala")
    broadcast.create_broadcast("fleet notice", severity="info")

    for url, swarm in ((PERSONAL, False), (SWARM, True), ("", True)):
        client(monkeypatch, url, swarm=swarm)
        messages = [m["message"] for m in broadcast.get_pending_broadcasts(f"session-{url}-{swarm}")]
        assert "fleet halt" in messages and "fleet notice" in messages


def test_overlapping_outbox_files_drain_only_into_their_own_brain(brains, same_names, monkeypatch):
    client(monkeypatch, PERSONAL)
    writer._write_to_outbox([MARKER], "personal-session", str(brains.outbox))
    client(monkeypatch, SWARM, swarm=True)
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    names = sorted(f.name for f in brains.outbox.rglob("*.json"))
    assert len(names) == 2 and names[0] == names[1]

    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert [content for content, _ in brains.received[SWARM]] == [LESSON]
    assert brains.received[PERSONAL] == []

    client(monkeypatch, PERSONAL)
    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert [content for content, _ in brains.received[PERSONAL]] == [LESSON]
    assert len(brains.received[SWARM]) == 1


def test_unbound_legacy_markers_stay_on_the_personal_path(brains, monkeypatch):
    brains.outbox.mkdir()
    legacy = {"type": "lesson", "content": "legacy", "attrs": {}, "session_id": "old"}
    (brains.outbox / "20260101T000000-lesson-legacy.json").write_text(json.dumps(legacy))

    client(monkeypatch, SWARM, swarm=True)
    assert writer._drain_outbox(str(brains.outbox)) == 0
    assert brains.received[SWARM] == []

    client(monkeypatch, PERSONAL)
    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert [content for content, _ in brains.received[PERSONAL]] == ["legacy"]


def test_an_unavailable_brain_recovers_once_into_the_original_audience(brains, monkeypatch):
    brains.down.add(SWARM)
    client(monkeypatch, SWARM, swarm=True)
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    assert writer._drain_outbox(str(brains.outbox)) == 0

    client(monkeypatch, PERSONAL)
    assert writer._drain_outbox(str(brains.outbox)) == 0
    assert brains.received[PERSONAL] == []

    brains.down.clear()
    client(monkeypatch, SWARM, swarm=True)
    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert writer._drain_outbox(str(brains.outbox)) == 0
    assert [content for content, _ in brains.received[SWARM]] == [LESSON]


def test_a_swapped_route_never_drains_another_brain_backlog(brains, monkeypatch):
    brains.down.add(SWARM)
    client(monkeypatch, SWARM, swarm=True)
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    brains.down.clear()

    client(monkeypatch, PERSONAL, swarm=True)
    assert writer._drain_outbox(str(brains.outbox)) == 0
    assert brains.received[PERSONAL] == []

    client(monkeypatch, SWARM, swarm=True)
    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert len(brains.received[SWARM]) == 1


def test_a_key_rotation_replays_once_with_the_recorded_key(brains, monkeypatch):
    client(monkeypatch, SWARM, swarm=True, token="first")
    brains.down.add(SWARM)
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    [written] = [json.loads(f.read_text()) for f in brains.outbox.rglob("*.json")]
    brains.down.clear()

    client(monkeypatch, SWARM, swarm=True, token="rotated")
    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert brains.received[SWARM] == [(LESSON, written["idempotency_key"])]


def test_a_changed_client_reference_never_replays_the_old_reference_markers(brains, monkeypatch):
    client(monkeypatch, SWARM, swarm=True)
    brains.down.add(SWARM)
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    brains.down.clear()

    client(monkeypatch, SWARM, swarm=True, reference="SWARM_BRAIN_API_TOKEN_NEXT")
    assert writer._drain_outbox(str(brains.outbox)) == 0
    assert brains.received[SWARM] == []


def test_a_personal_marker_records_its_route_credential_reference(brains, monkeypatch):
    from hooks.context import brain_routes

    route = {"route": "work", "api": PERSONAL, "token_env": "WORK_BRAIN_TOKEN"}
    monkeypatch.setattr(brain_routes, "resolve", lambda environ: route)
    monkeypatch.setattr(brain_http, "brain_http_enabled", lambda: True)
    client(monkeypatch, PERSONAL)
    brains.down.add(PERSONAL)
    writer._write_to_outbox([MARKER], "personal-session", str(brains.outbox))
    [written] = [json.loads(f.read_text()) for f in brains.outbox.rglob("*.json")]
    assert written["destination"] == {
        "brain": brain_adapter.brain_id(),
        "audience": "personal",
        "reference": "WORK_BRAIN_TOKEN",
    }
    brains.down.clear()

    route["token_env"] = "WORK_BRAIN_TOKEN_NEXT"
    assert writer._drain_outbox(str(brains.outbox)) == 0
    route["token_env"] = "WORK_BRAIN_TOKEN"
    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert brains.received[PERSONAL] == [(LESSON, written["idempotency_key"])]


def test_a_refused_binding_never_lands_markers_on_the_personal_path(brains, monkeypatch):
    client(monkeypatch, SWARM)
    refused = {"status": brain_binding.REFUSED, "reason": "no binding", "api": SWARM}
    monkeypatch.setenv(brain_binding.VARIABLE, json.dumps(refused))
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    [written] = list(brains.outbox.rglob("*.json"))
    assert written.parent.name == "swarm-none"
    assert json.loads(written.read_text())["destination"] == {"brain": "none", "audience": "swarm", "reference": ""}

    monkeypatch.setattr(brain_http, "brain_http_enabled", lambda: True)
    client(monkeypatch, PERSONAL)
    assert writer._drain_outbox(str(brains.outbox)) == 0
    assert brains.received[PERSONAL] == []


def test_a_bound_endpoint_with_a_malformed_port_buffers_under_an_invalid_brain(brains, monkeypatch):
    client(monkeypatch, SWARM, swarm=True)
    binding = {"status": brain_binding.BOUND, "api": "https://brain.swarm.example:notaport", "api_env": "SWARM_TOKEN"}
    monkeypatch.setenv(brain_binding.VARIABLE, json.dumps(binding))
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    assert [f.parent.name for f in brains.outbox.rglob("*.json")] == ["swarm-invalid"]


def test_a_swarm_drain_holds_while_the_ambient_brain_differs_from_the_binding(brains, monkeypatch):
    client(monkeypatch, SWARM, swarm=True)
    brains.down.add(SWARM)
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    brains.down.clear()

    monkeypatch.setattr("hooks.config.BRAIN_URL", f"{SWARM}/other")
    assert writer._drain_outbox(str(brains.outbox)) == 0
    monkeypatch.setattr("hooks.config.BRAIN_URL", SWARM)
    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert [content for content, _ in brains.received[SWARM]] == [LESSON]


def test_a_bound_marker_records_the_binding_brain_and_reference(brains, monkeypatch):
    from scripts.swarm_v2.keyspace import brain_identity

    client(monkeypatch, SWARM, swarm=True)
    writer._write_to_outbox([MARKER], "swarm-session", str(brains.outbox))
    [written] = [json.loads(f.read_text()) for f in brains.outbox.rglob("*.json")]
    assert written["destination"] == {
        "brain": brain_identity(url=SWARM),
        "audience": "swarm",
        "reference": "SWARM_BRAIN_API_TOKEN",
    }


@pytest.mark.parametrize("resolved", ["legacy", "refused"])
def test_a_personal_marker_without_a_route_records_the_session_credential(brains, monkeypatch, resolved):
    from hooks.context import brain_routes

    def resolve(environ):
        if resolved == "refused":
            raise brain_routes.Refused("no default brain route")
        return None

    monkeypatch.setattr(brain_routes, "resolve", resolve)
    monkeypatch.setattr(brain_http, "brain_http_enabled", lambda: True)
    client(monkeypatch, PERSONAL)
    writer._write_to_outbox([MARKER], "personal-session", str(brains.outbox))
    [written] = [json.loads(f.read_text()) for f in brains.outbox.rglob("*.json")]
    assert written["destination"] == {
        "brain": brain_adapter.brain_id(),
        "audience": "personal",
        "reference": "BRAIN_HTTP_TOKEN",
    }


def test_a_foreign_marker_sorted_first_never_stops_the_drain(brains, monkeypatch):
    from hooks.context import brain_routes

    route = {"route": "work", "api": PERSONAL, "token_env": "OLD_BRAIN_TOKEN"}
    monkeypatch.setattr(brain_routes, "resolve", lambda environ: route)
    monkeypatch.setattr(brain_http, "brain_http_enabled", lambda: True)
    client(monkeypatch, PERSONAL)
    writer._write_to_outbox([{**MARKER, "content": "old reference"}], "personal-session", str(brains.outbox))
    [old] = list(brains.outbox.rglob("*.json"))
    old.rename(old.with_name("00000000T000000-lesson-aaaaaaaa.json"))
    route["token_env"] = "NEW_BRAIN_TOKEN"
    writer._write_to_outbox([MARKER], "personal-session", str(brains.outbox))

    assert writer._drain_outbox(str(brains.outbox)) == 1
    assert [content for content, _ in brains.received[PERSONAL]] == [LESSON]


def test_the_publish_hash_survives_a_missing_state_folder(brains, monkeypatch, tmp_path):
    monkeypatch.setattr(brain_adapter, "_HASH_CACHE_FILE", tmp_path / "state" / "brain" / "brain_feed_hash")
    client(monkeypatch, SWARM, swarm=True)
    brain_adapter._save_persisted_hash("swarm-hash")
    assert brain_adapter._load_persisted_hash() == "swarm-hash"


def test_the_publish_span_names_the_scoped_feed_channel(brains, monkeypatch):
    import contextlib

    seen = []

    @contextlib.contextmanager
    def span_ctx(name, attrs):
        seen.append((name, attrs.get("channel")))
        yield type("Span", (), {"set_attrs": lambda self, attrs: None})()

    monkeypatch.setattr("hooks.telemetry.span_ctx", span_ctx)
    two_feeds(brains)
    publish(brains, monkeypatch, SWARM, swarm=True)
    assert [entry for entry in seen if entry[0] == "brain.inject"] == [("brain.inject", brain_adapter.feed_channel())]
    assert brain_adapter.feed_channel() == f"brain@{brain_adapter.brain_id()}"


ALERT: dict[str, object] = {
    "active": True,
    "severity": "critical",
    "title": "Disk full",
    "content": "vault disk full",
}
QUIET: dict[str, object] = {"active": False}
Signals = dict[str, dict[str, object] | None]


@pytest.fixture
def signals(brains: Brains, monkeypatch: pytest.MonkeyPatch) -> Signals:
    found: Signals = {PERSONAL: QUIET, SWARM: QUIET}

    def get(path: str, **kw: object) -> dict[str, object] | None:
        from hooks.config import BRAIN_URL

        assert path == "/signal"
        return found[BRAIN_URL]

    monkeypatch.setattr(brain_http, "get", get)
    return found


def prompt(monkeypatch: pytest.MonkeyPatch, url: str) -> list[str]:
    client(monkeypatch, url, swarm=url == SWARM)
    amygdala_hook.check_amygdala(f"session-{url}")
    return [m["message"] for m in broadcast.get_pending_broadcasts(f"session-{url}")]


@pytest.mark.feature("brain-alert-scope")
@pytest.mark.parametrize("subscribed", [("brain", "amygdala"), ("*",)])
def test_an_alert_reaches_only_the_sessions_of_the_brain_that_raised_it(
    signals: Signals, monkeypatch: pytest.MonkeyPatch, subscribed: tuple[str, ...]
) -> None:
    monkeypatch.setattr(broadcast, "BASE_CHANNELS", subscribed)
    signals[PERSONAL] = ALERT
    signals[SWARM] = None

    assert prompt(monkeypatch, PERSONAL) == ["[Disk full]\n\nvault disk full"]
    assert prompt(monkeypatch, SWARM) == []


@pytest.mark.feature("brain-alert-scope")
@pytest.mark.parametrize("url, subscribed", [("", ("*",)), (PERSONAL, ("brain",))])
def test_a_session_without_a_brain_or_an_alert_subscription_sees_no_alert(
    signals: Signals, monkeypatch: pytest.MonkeyPatch, url: str, subscribed: tuple[str, ...]
) -> None:
    monkeypatch.setattr(amygdala_hook, "_SIGNAL_PATH", "")
    signals[PERSONAL] = ALERT
    assert prompt(monkeypatch, PERSONAL) != []

    monkeypatch.setattr(broadcast, "BASE_CHANNELS", subscribed)
    assert prompt(monkeypatch, url) == []


@pytest.mark.feature("brain-alert-scope")
def test_only_the_brain_that_raised_an_alert_clears_it(signals: Signals, monkeypatch: pytest.MonkeyPatch) -> None:
    signals[PERSONAL] = ALERT
    raised = prompt(monkeypatch, PERSONAL)

    prompt(monkeypatch, SWARM)
    signals[PERSONAL] = None
    assert prompt(monkeypatch, PERSONAL) == raised != []

    signals[PERSONAL] = QUIET
    assert prompt(monkeypatch, PERSONAL) == []


@pytest.mark.feature("brain-alert-scope")
@pytest.mark.parametrize("answer", [ALERT, QUIET])
def test_no_brain_clears_an_alert_sent_to_the_whole_fleet(
    signals: Signals, monkeypatch: pytest.MonkeyPatch, answer: dict[str, object]
) -> None:
    broadcast.create_broadcast("fleet halt", severity="critical", channel="amygdala")
    broadcast.create_broadcast("no master for thirty minutes", severity="critical", source="swarm")
    signals[PERSONAL] = answer

    prompt(monkeypatch, PERSONAL)

    assert prompt(monkeypatch, SWARM) == ["fleet halt", "no master for thirty minutes"]


@pytest.mark.feature("brain-alert-scope")
def test_two_signal_files_are_two_brains(signals: Signals, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raised, quiet = tmp_path / "raised.md", tmp_path / "quiet.md"
    raised.write_text("---\ntitle: Disk full\n---\nvault disk full")

    monkeypatch.setattr(amygdala_hook, "_SIGNAL_PATH", str(raised))
    assert prompt(monkeypatch, "") == ["[Disk full]\n\nvault disk full"]
    monkeypatch.setattr(amygdala_hook, "_SIGNAL_PATH", str(quiet))
    assert prompt(monkeypatch, "") == []

    monkeypatch.setattr(amygdala_hook, "_SIGNAL_PATH", str(raised))
    client(monkeypatch, "")
    assert [m["message"] for m in broadcast.get_pending_broadcasts("reader")] == ["[Disk full]\n\nvault disk full"]


@pytest.mark.feature("brain-alert-scope")
def test_an_unscoped_alert_of_an_older_install_goes_once_a_brain_answers(
    signals: Signals, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = {"message": "older alert", "severity": "critical", "persistent": True, "source": "amygdala-hook"}
    broadcast.reconcile_channel_broadcasts("amygdala", [older])

    signals[SWARM] = None
    assert prompt(monkeypatch, SWARM) == ["older alert"]
    signals[SWARM] = ALERT
    assert prompt(monkeypatch, SWARM) == ["[Disk full]\n\nvault disk full"]
