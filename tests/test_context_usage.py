import json

import pytest

pytestmark = pytest.mark.unit

_CONTEXT_WINDOW = {"used_percentage": 25.0, "context_window_size": 200000}


def test_record_writes_snapshot_and_reader_returns_used_tokens(monkeypatch, tmp_path):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    context_usage.record_context_usage("session-1", _CONTEXT_WINDOW)

    snapshot = json.loads((tmp_path / "context_usage" / "session-1.json").read_text())
    assert snapshot["used_tokens"] == 50000
    assert snapshot["context_window_size"] == 200000
    assert snapshot["used_pct"] == 25.0
    assert isinstance(snapshot["updated_at"], float)
    assert context_usage.used_tokens("session-1") == 50000


def test_reader_returns_latest_value(monkeypatch, tmp_path):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    context_usage.record_context_usage("session-1", _CONTEXT_WINDOW)
    context_usage.record_context_usage("session-1", {"used_percentage": 50, "context_window_size": 200000})

    assert context_usage.used_tokens("session-1") == 100000


def test_reader_returns_none_without_snapshot(monkeypatch, tmp_path):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)

    assert context_usage.used_tokens("missing") is None
    assert context_usage.used_tokens("") is None


@pytest.mark.parametrize(
    "session_id,window", [("", _CONTEXT_WINDOW), ("s", {}), ("s", {"used_percentage": 5}), ("s", None)]
)
def test_record_ignores_unusable_input(monkeypatch, tmp_path, session_id, window):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    context_usage.record_context_usage(session_id, window)

    assert not (tmp_path / "context_usage").exists()


def test_record_keeps_session_cost_and_reader_returns_it(monkeypatch, tmp_path):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    assert context_usage.session_cost("session-1") is None
    context_usage.record_context_usage("session-1", _CONTEXT_WINDOW, 2.5)
    assert context_usage.session_cost("session-1") == 2.5
    context_usage.record_context_usage("session-1", _CONTEXT_WINDOW)
    assert context_usage.session_cost("session-1") is None


_FIRST_PONG = {
    "used_percentage": 8,
    "context_window_size": 1000000,
    "current_usage": {
        "input_tokens": 2,
        "cache_creation_input_tokens": 48916,
        "cache_read_input_tokens": 21846,
        "output_tokens": 5,
    },
}


@pytest.mark.feature("context-tokens-as-counted")
def test_the_snapshot_keeps_the_tokens_the_harness_counted_not_its_rounded_percent(monkeypatch, tmp_path):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    context_usage.record_context_usage("session-1", _FIRST_PONG)

    assert context_usage.used_tokens("session-1") == 70764
    assert context_usage.left_pct("session-1") == 92.0


@pytest.mark.feature("context-tokens-as-counted")
@pytest.mark.parametrize(
    "usage", [None, {}, {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}]
)
def test_a_window_without_counted_tokens_keeps_the_percent_of_its_size(monkeypatch, tmp_path, usage):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    context_usage.record_context_usage("session-1", {**_FIRST_PONG, "current_usage": usage})

    assert context_usage.used_tokens("session-1") == 80000


@pytest.mark.feature("compaction-handoff")
def test_the_snapshot_keeps_the_window_the_harness_of_the_session_runs_with(monkeypatch, tmp_path):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setenv(context_usage.WINDOW_VARIABLE, "933000")
    context_usage.record_context_usage("session-1", _CONTEXT_WINDOW)

    assert context_usage.WINDOW_VARIABLE == "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
    assert json.loads((tmp_path / "context_usage" / "session-1.json").read_text())["harness_window"] == 933_000
    assert context_usage.harness_window("session-1") == 933_000
    assert context_usage.used_tokens("session-1") == 50000
    assert context_usage.harness_window("session-2") is None


@pytest.mark.feature("compaction-handoff")
@pytest.mark.parametrize("value", [None, "", "many", "0", "-633000", "633000.5"])
def test_a_harness_that_names_no_usable_window_leaves_none_in_the_snapshot(monkeypatch, tmp_path, value):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setenv(context_usage.WINDOW_VARIABLE, "933000")
    context_usage.record_context_usage("session-1", _CONTEXT_WINDOW)
    if value is None:
        monkeypatch.delenv(context_usage.WINDOW_VARIABLE)
    else:
        monkeypatch.setenv(context_usage.WINDOW_VARIABLE, value)
    context_usage.record_context_usage("session-1", _CONTEXT_WINDOW)

    assert "harness_window" not in json.loads((tmp_path / "context_usage" / "session-1.json").read_text())
    assert context_usage.harness_window("session-1") is None
    assert context_usage.used_tokens("session-1") == 50000


@pytest.mark.feature("compaction-handoff")
@pytest.mark.parametrize(
    "snapshot", ['{"used_tokens": 5, "harness_window": true}', '{"harness_window": "633000"}', "[]"]
)
def test_a_snapshot_whose_window_is_no_whole_number_reads_as_none(monkeypatch, tmp_path, snapshot):
    import hooks.context.context_usage as context_usage

    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path)
    (tmp_path / "context_usage").mkdir()
    (tmp_path / "context_usage" / "session-1.json").write_text(snapshot)

    assert context_usage.harness_window("session-1") is None
