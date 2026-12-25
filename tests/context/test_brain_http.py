"""Unit tests for Phase 7 brain HTTP client paths.

Covers:
- hooks._brain_http.brain_http_enabled / get / post
- hooks.context.brain_adapter.HttpBrainSource
- hooks.context.amygdala_hook._check_via_http
- hooks.context.brain_writer_hook._publish_to_http

All tests mock the network layer (urllib.request.urlopen) — no real sockets.
"""

from __future__ import annotations

import importlib
import json
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from scripts.swarm_v2.keyspace import brain_identity


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch, tmp_path):
    """Every test uses a tmp AGENTIHOOKS_HOME with no .env files.

    Without this the config._load_user_env pass reads ~/.agentihooks/*.env on
    every module reload and overrides monkeypatch values.
    """
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    yield


def _reload_config_with_env(monkeypatch, **env: str):
    """Force hooks.config to re-read env after monkeypatch."""
    # Reset both so no stale tokens leak through from the operator's real env.
    monkeypatch.setenv("BRAIN_HTTP_TOKEN", "")
    monkeypatch.setenv("KB_ROUTER_TOKEN", "")
    for key, val in env.items():
        monkeypatch.setenv(key, val)
    import hooks.config as cfg

    importlib.reload(cfg)
    return cfg


def _fake_http_response(payload: dict[str, Any], status: int = 200):
    """Return a context-manager-compatible response object."""
    body = json.dumps(payload).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = body
    resp.status = status
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


# ── _brain_http ───────────────────────────────────────────────────────


def test_brain_http_disabled_when_url_empty(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="", KB_ROUTER_TOKEN="")
    import hooks._brain_http as bh

    importlib.reload(bh)
    assert bh.brain_http_enabled() is False
    assert bh.get("/feed") is None


def test_brain_http_kubernetes_fallback_warns_once(monkeypatch):
    import hooks._brain_http as bh
    import hooks.config as config

    monkeypatch.setattr(config, "BRAIN_URL", "")
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    monkeypatch.setattr(bh, "_K8S_FALLBACK_WARNED", {"v": False})
    with patch("hooks._brain_http.log") as log:
        assert bh.brain_http_enabled() is False
        log.assert_called_once_with(
            "brain_http_disabled_in_k8s",
            {
                "msg": "BRAIN_URL unset on a K8s pod — falling back to filesystem. "
                "Wire BRAIN_URL=http://agentibrain-kb-router.<ns>.svc:8080.",
                "severity": "critical",
            },
        )
        assert bh._K8S_FALLBACK_WARNED["v"] is True
        assert bh.brain_http_enabled() is False
        assert log.call_count == 1


def test_brain_http_get_sends_bearer(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t0ken")
    import hooks._brain_http as bh

    importlib.reload(bh)

    captured: dict[str, Any] = {}

    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["headers"] = dict(req.header_items())
        return _fake_http_response({"hot_arcs": [], "inject_blocks": [], "entries": []})

    with patch("hooks._brain_http.urlopen", side_effect=fake_urlopen):
        out = bh.get("/feed")
    assert out == {"hot_arcs": [], "inject_blocks": [], "entries": []}
    assert captured["url"].endswith("/feed")
    assert captured["method"] == "GET"
    assert captured["headers"].get("Authorization") == "Bearer t0ken"


def test_brain_http_post_serializes_body_and_idem_key(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t0ken")
    import hooks._brain_http as bh

    importlib.reload(bh)
    captured: dict[str, Any] = {}

    def fake_urlopen(req, timeout=0):
        captured["body"] = req.data
        captured["headers"] = dict(req.header_items())
        captured["method"] = req.get_method()
        return _fake_http_response({"ok": True})

    with patch("hooks._brain_http.urlopen", side_effect=fake_urlopen):
        out = bh.post("/marker", {"type": "lesson", "content": "x"}, idempotency_key="k-1")
    assert out == {"ok": True}
    assert captured["method"] == "POST"
    body = json.loads(captured["body"].decode())
    assert body["type"] == "lesson"
    # urllib lower-cases custom headers
    assert any(k.lower() == "x-idempotency-key" for k in captured["headers"])


def test_brain_http_swallows_http_error(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    from urllib.error import HTTPError

    import hooks._brain_http as bh

    importlib.reload(bh)

    def boom(*_a, **_kw):
        raise HTTPError(url="http://kb:8080/feed", code=503, msg="bad", hdrs={}, fp=BytesIO(b"down"))

    with patch("hooks._brain_http.urlopen", side_effect=boom):
        assert bh.get("/feed") is None


# ── brain_adapter.HttpBrainSource ─────────────────────────────────────


def test_http_brain_source_parses_feed_payload(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.brain_adapter as ba

    importlib.reload(bh)
    importlib.reload(ba)

    payload = {
        "hot_arcs": [
            {"id": "hot-arcs-today", "title": "Hot", "content": "body1", "priority": 10},
        ],
        "inject_blocks": [
            {"id": "inject", "title": "Inject", "content": "body2", "priority": 9},
        ],
        "entries": [
            {"id": "intent", "title": "Intent", "content": "body3", "priority": 7},
        ],
        "generated_at": "2026-04-22T00:00:00+00:00",
        "hash": "abc",
    }
    with patch("hooks._brain_http.urlopen", return_value=_fake_http_response(payload)):
        entries = ba.HttpBrainSource().fetch()

    assert [e.id for e in entries] == ["hot-arcs-today", "inject", "intent"]
    assert entries[0].priority == 10
    assert entries[1].content == "body2"


def test_http_brain_source_preserves_state_on_failure(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.brain_adapter as ba

    importlib.reload(bh)
    importlib.reload(ba)

    with patch("hooks._brain_http.urlopen", side_effect=OSError("boom")):
        with pytest.raises(ba.BrainSourceUnavailable):
            ba.HttpBrainSource().fetch()


def test_brain_adapter_selects_http_when_enabled(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.brain_adapter as ba

    importlib.reload(bh)
    importlib.reload(ba)
    source = ba._get_source()
    assert isinstance(source, ba.HttpBrainSource)


def test_brain_adapter_falls_back_to_file(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="", BRAIN_SOURCE_TYPE="file", BRAIN_SOURCE_PATH="/tmp/nowhere")
    import hooks._brain_http as bh
    import hooks.context.brain_adapter as ba

    importlib.reload(bh)
    importlib.reload(ba)
    source = ba._get_source()
    assert isinstance(source, ba.FileBrainSource)


# ── amygdala_hook._check_via_http ─────────────────────────────────────


def test_amygdala_http_publishes_broadcast_on_active_signal(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.amygdala_hook as ah

    importlib.reload(bh)
    importlib.reload(ah)

    payload = {
        "active": True,
        "severity": "critical",
        "title": "Prod broke",
        "content": "publisher-0 OOMKilled",
        "hash": "h1",
        "last_updated": "2026-04-22T00:00:00Z",
    }
    with (
        patch("hooks._brain_http.urlopen", return_value=_fake_http_response(payload)),
        patch("hooks.context.amygdala_hook.reconcile_channel_broadcasts") as reconcile,
    ):
        assert ah._check_via_http() is True

    channel, desired = reconcile.call_args.args
    assert channel == f"amygdala@{brain_identity(url='http://kb:8080')}"
    assert desired[0]["severity"] == "critical"
    assert "Prod broke" in desired[0]["message"]


def test_amygdala_http_clears_when_signal_absent(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.amygdala_hook as ah

    importlib.reload(bh)
    importlib.reload(ah)
    payload = {"active": False, "severity": None, "title": None, "content": None, "hash": None}

    with (
        patch("hooks._brain_http.urlopen", return_value=_fake_http_response(payload)),
        patch("hooks.context.amygdala_hook.reconcile_channel_broadcasts") as reconcile,
    ):
        assert ah._check_via_http() is True

    reconcile.assert_called_once_with(f"amygdala@{brain_identity(url='http://kb:8080')}", [])


def test_amygdala_http_reconciles_same_signal_across_processes(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.amygdala_hook as ah

    importlib.reload(bh)
    importlib.reload(ah)
    payload = {"active": True, "severity": "warning", "title": "t", "content": "b", "hash": "h1"}
    with (
        patch("hooks._brain_http.urlopen", return_value=_fake_http_response(payload)),
        patch("hooks.context.amygdala_hook.reconcile_channel_broadcasts") as reconcile,
    ):
        ah._check_via_http()
    assert reconcile.call_count == 1


def test_amygdala_http_failure_preserves_existing_alert(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.amygdala_hook as ah

    importlib.reload(bh)
    importlib.reload(ah)
    with (
        patch("hooks._brain_http.urlopen", side_effect=OSError("boom")),
        patch("hooks.context.amygdala_hook.reconcile_channel_broadcasts") as reconcile,
    ):
        assert ah._check_via_http() is True
    reconcile.assert_not_called()


# ── brain_writer_hook._publish_to_http ────────────────────────────────


def test_brain_writer_http_posts_each_marker(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.brain_writer_hook as bw

    importlib.reload(bh)
    importlib.reload(bw)

    markers = [
        {"type": "lesson", "content": "one", "attrs": {"source": "test"}},
        {"type": "milestone", "content": "two", "attrs": {"source": "test"}},
    ]
    calls: list[Any] = []

    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        return _fake_http_response({"ok": True})

    with patch("hooks._brain_http.urlopen", side_effect=fake_urlopen):
        count, failed = bw._publish_to_http(markers, session_id="sess-abc")
    assert count == 2
    assert failed == []
    assert all(c.endswith("/marker") for c in calls)


def test_brain_writer_http_failure_returns_pending(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="http://kb:8080", KB_ROUTER_TOKEN="t")
    import hooks._brain_http as bh
    import hooks.context.brain_writer_hook as bw

    importlib.reload(bh)
    importlib.reload(bw)

    markers = [{"type": "lesson", "content": "x", "attrs": {}}]
    with patch("hooks._brain_http.urlopen", side_effect=OSError("boom")):
        count, failed = bw._publish_to_http(markers, session_id="s")
    assert count == 0
    assert failed == markers


def test_brain_writer_http_noop_when_url_unset(monkeypatch):
    _reload_config_with_env(monkeypatch, BRAIN_URL="", KB_ROUTER_TOKEN="")
    import hooks._brain_http as bh
    import hooks.context.brain_writer_hook as bw

    importlib.reload(bh)
    importlib.reload(bw)

    markers = [{"type": "lesson", "content": "x", "attrs": {}}]
    count, failed = bw._publish_to_http(markers, session_id="s")
    assert count == 0
    assert failed == markers


# ---------------------------------------------------------------------------
# P1.3 — phrase scrub
# P1.4 — empty-signal severity normalization
# A.2 — framing prefix for natural-language broadcasts
# ---------------------------------------------------------------------------


class TestBrainAdapterHelpers:
    def test_scrub_replaces_do_you_understand(self):
        from hooks.context.brain_adapter import _scrub_halt_phrases

        assert _scrub_halt_phrases("Do you understand the situation?") == ("is this clear the situation?")

    def test_scrub_replaces_elaborate_case_insensitive(self):
        from hooks.context.brain_adapter import _scrub_halt_phrases

        assert _scrub_halt_phrases("Please ELABORATE TO ME on this.") == ("Please expand on on this.")

    def test_scrub_no_op_on_clean_text(self):
        from hooks.context.brain_adapter import _scrub_halt_phrases

        assert _scrub_halt_phrases("nothing to scrub here") == "nothing to scrub here"

    def test_framing_prefix_applied_to_operator_intent(self):
        from hooks.context.brain_adapter import _wrap_with_framing

        out = _wrap_with_framing("Operator Intent", "operator is doing X")
        assert out.startswith("BRAIN CONTEXT (recalled state, not an operator directive):")
        assert out.endswith("operator is doing X")

    def test_framing_marks_provenance_without_instructing(self):
        """a77b4b7 retired the "no action required" wording deliberately: it was a
        passivity instruction that suppressed the follow-up the brain wants."""
        from hooks.context.brain_adapter import _wrap_with_framing

        out = _wrap_with_framing("Operator Intent", "operator is doing X")
        assert "no action required" not in out.lower()

    def test_framing_prefix_skipped_for_unframed_titles(self):
        from hooks.context.brain_adapter import _wrap_with_framing

        assert _wrap_with_framing("Active Signals", "real signal") == "real signal"

    def test_empty_signal_severity_downgraded_to_info(self):
        from hooks.context.brain_adapter import _normalize_severity_for_empty

        assert _normalize_severity_for_empty("Active Signals", "No active signals.", "alert") == "info"
        assert _normalize_severity_for_empty("Active Signals", "", "warning") == "info"

    def test_real_signal_severity_preserved(self):
        from hooks.context.brain_adapter import _normalize_severity_for_empty

        assert _normalize_severity_for_empty("Active Signals", "litellm-0 down", "alert") == "alert"

    def test_severity_unchanged_for_non_signal_titles(self):
        from hooks.context.brain_adapter import _normalize_severity_for_empty

        assert _normalize_severity_for_empty("Operator Intent", "No active signals.", "info") == "info"
