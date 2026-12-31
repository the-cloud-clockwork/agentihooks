from unittest.mock import Mock
from urllib.error import URLError

import pytest


@pytest.mark.parametrize(
    "enabled, session_id, recall",
    [(True, "session", "task recall"), (True, "session", ""), (True, "", ""), (False, "session", "")],
)
def test_brain_session_start_controls_refresh_and_task_recall(
    enabled: bool, session_id: str, recall: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks import config
    from hooks.context import brain_adapter

    monkeypatch.setattr(config, "BRAIN_ENABLED", enabled)
    refresh = Mock(return_value=True)
    monkeypatch.setattr(brain_adapter, "force_refresh", refresh)
    project = Mock(return_value="project")
    monkeypatch.setattr("hooks.context.project_identity.resolve_project", project)
    record = Mock()
    monkeypatch.setattr("hooks.context.project_sessions.record_session", record)
    lookup = Mock(return_value=recall)
    monkeypatch.setattr(brain_adapter, "task_recall", lookup)
    inject = Mock()
    monkeypatch.setattr("hooks.common.inject_context", inject)

    assert brain_adapter.inject_on_session_start(session_id, "repo") is enabled

    if enabled:
        refresh.assert_called_once_with()
    else:
        refresh.assert_not_called()
    if enabled and session_id:
        project.assert_called_once_with("repo")
        record.assert_called_once_with(session_id, "project")
        lookup.assert_called_once_with(session="project")
    else:
        project.assert_not_called()
        record.assert_not_called()
        lookup.assert_not_called()
    if recall:
        inject.assert_called_once_with(recall, skip_compression=True, kind="brain")
    else:
        inject.assert_not_called()


def test_brain_http_without_authentication(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.connectors import host

    monkeypatch.setattr(
        host,
        "connector_settings",
        lambda name="agentibrain": {
            "BRAIN_HTTP_TOKEN_ENV": "BRAIN_HTTP_TOKEN",
            "BRAIN_HTTP_TOKEN_SET": False,
        },
    )
    assert config.BRAIN_HTTP_TOKEN_ENV == "BRAIN_HTTP_TOKEN"
    assert config.BRAIN_HTTP_TOKEN_SET is False
    with pytest.raises(AttributeError):
        config.__getattr__("BRAIN_HTTP_TOKEN")


def test_brain_http_url_error_is_logged_and_returns_no_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import _brain_http

    monkeypatch.setenv("BRAIN_URL", "http://brain.invalid")
    monkeypatch.setenv("BRAIN_HTTP_TIMEOUT", "1")
    request = Mock(side_effect=URLError("offline"))
    monkeypatch.setattr("agentibrain.connector.source.urlopen", request)
    logged = Mock()
    monkeypatch.setattr("hooks.common.log", logged)

    assert _brain_http.get("/feed") is None
    request.assert_called_once()
    assert request.call_args.args[0].full_url == "http://brain.invalid/feed"
    assert request.call_args.kwargs == {"timeout": 1.0}
    logged.assert_any_call(
        "brain_http: url error",
        {
            "method": "GET",
            "url": "http://brain.invalid/feed",
            "error": "offline",
        },
    )


@pytest.mark.parametrize("content", ["", '{"type": "session_meta"}\n', '{"rate_limits": null}\n'])
def test_codex_rollout_without_quota_returns_none(tmp_path, content):
    from scripts.codex_quota import _last_in

    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(content)

    assert _last_in(rollout) is None
