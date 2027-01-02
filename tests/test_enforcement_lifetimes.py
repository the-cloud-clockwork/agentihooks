"""An enforcement ends seven days after it is set by default; one can be given any time up to 90 days, and never to
expire is a setting of its own: on the command line, in the tool and in the file kept in git."""

import json
import sys
from functools import partial
from pathlib import Path
from typing import Any

import anyio
import pytest

from hooks.context import enforcement
from hooks.mcp import enforcement as tools
from scripts import install, ttl

NOW = ttl.SHIPPED_AT_MS + ttl.DAY_MS
YEARS_AHEAD = NOW + 10 * 366 * ttl.DAY_MS


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "enforcements.json"
    monkeypatch.setattr(enforcement, "_store_path", lambda: path)
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(enforcement, "_get_active_profile", lambda: None)
    monkeypatch.setattr(enforcement, "_now_ms", lambda: NOW)
    monkeypatch.setattr("hooks.context.conditions.hive_configured", lambda: False)
    return path


def _operator(monkeypatch: pytest.MonkeyPatch, holds: bool) -> None:
    monkeypatch.setattr(ttl, "is_operator", lambda environ=None: holds)


def _run(monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["agentihooks", *args])
    install.main()


def _stored(store: Path) -> list[dict[str, Any]]:
    return json.loads(store.read_text())["enforcements"] if store.exists() else []


def _live_at(monkeypatch: pytest.MonkeyPatch, now_ms: int) -> list[str]:
    monkeypatch.setattr(enforcement, "_now_ms", lambda: now_ms)
    return sorted(str(entry["id"]) for entry in enforcement.load_all_enforcements())


def _tool(**arguments: Any) -> dict[str, Any]:
    return json.loads(anyio.run(partial(tools.enforcement_ttl, **arguments)))


@pytest.mark.feature("enforcement-lifetimes")
def test_without_a_setting_an_enforcement_ends_after_seven_days(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _operator(monkeypatch, True)
    _run(monkeypatch, "enforcement", "set", "plain rule")
    entry = _stored(store)[0]
    assert ttl.to_ms(entry["ends_at"]) == NOW + 7 * ttl.DAY_MS
    assert ttl.NEVER not in entry
    assert _live_at(monkeypatch, NOW + 7 * ttl.DAY_MS - 1) == [entry["id"]]
    assert _live_at(monkeypatch, NOW + 7 * ttl.DAY_MS) == []


@pytest.mark.feature("enforcement-lifetimes")
def test_the_operator_sets_ninety_days_on_one(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _operator(monkeypatch, True)
    _run(monkeypatch, "enforcement", "set", "long rule", "--ttl", "90d")
    entry = _stored(store)[0]
    assert ttl.to_ms(entry["ends_at"]) == NOW + 90 * ttl.DAY_MS
    assert _live_at(monkeypatch, NOW + 90 * ttl.DAY_MS - 1) == [entry["id"]]
    assert _live_at(monkeypatch, NOW + 90 * ttl.DAY_MS) == []


@pytest.mark.feature("enforcement-lifetimes")
def test_ninety_one_days_is_refused_with_both_ways_named(
    store: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _operator(monkeypatch, True)
    with pytest.raises(SystemExit):
        _run(monkeypatch, "enforcement", "set", "longer rule", "--ttl", "91d")
    said = capsys.readouterr().err
    assert "90 days" in said
    assert "--never" in said
    assert _stored(store) == []


@pytest.mark.feature("enforcement-lifetimes")
def test_never_is_a_setting_of_its_own_and_stands_years_later(
    store: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _operator(monkeypatch, True)
    _run(monkeypatch, "enforcement", "set", "standing rule", "--never")
    _run(monkeypatch, "enforcement", "set", "plain rule")
    standing, plain = _stored(store)
    assert standing[ttl.NEVER] is True
    assert "ends_at" not in standing
    capsys.readouterr()
    _run(monkeypatch, "enforcement", "list")
    listed = capsys.readouterr().out
    assert "Ends: never" in listed
    assert f"Ends: {plain['ends_at']}" in listed
    assert _live_at(monkeypatch, YEARS_AHEAD) == [standing["id"]]
    assert enforcement.expire_runtime(YEARS_AHEAD) == [plain["id"]]
    assert [entry["id"] for entry in _stored(store)] == [standing["id"]]


@pytest.mark.feature("enforcement-lifetimes")
@pytest.mark.parametrize("words", [["--never"], ["--ttl", "30d"]])
def test_an_agent_sets_neither_never_nor_more_than_seven_days(
    store: Path, monkeypatch: pytest.MonkeyPatch, words: list[str]
) -> None:
    _operator(monkeypatch, False)
    with pytest.raises(SystemExit):
        _run(monkeypatch, "enforcement", "set", "agent rule", *words)
    assert _stored(store) == []


@pytest.mark.feature("enforcement-lifetimes")
def test_never_and_a_time_to_live_together_are_refused(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _operator(monkeypatch, True)
    with pytest.raises(SystemExit):
        _run(monkeypatch, "enforcement", "set", "both", "--never", "--ttl", "30d")
    assert _stored(store) == []


@pytest.mark.feature("enforcement-lifetimes")
def test_never_in_the_file_kept_in_git_stands_and_a_kept_longer_end_is_not_cut(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    rows = [
        {"id": "standing", "message": "m", "cadence": 3, ttl.NEVER: True},
        {
            "id": "a-year",
            "message": "m",
            "cadence": 3,
            "ends_at": ttl.iso(NOW + 365 * ttl.DAY_MS),
            "forced": "365 days",
        },
        {"id": "plain", "message": "m", "cadence": 3, "ends_at": ttl.iso(NOW + 7 * ttl.DAY_MS)},
        {"id": "never-in-words-only", "message": "m", "cadence": 3, ttl.NEVER: "true"},
    ]
    (bundle / "enforcements.json").write_text(json.dumps({"enforcements": rows}))
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: bundle)
    assert _live_at(monkeypatch, NOW + 300 * ttl.DAY_MS) == ["a-year", "standing"]
    assert _live_at(monkeypatch, YEARS_AHEAD) == ["standing"]


@pytest.mark.feature("enforcement-lifetimes")
def test_the_tool_sets_a_time_up_to_ninety_days_or_never_on_one(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _operator(monkeypatch, True)
    eid = enforcement.add_enforcement("tool rule", 5)
    assert _tool(enforcement_id=eid, ttl="90d") == {
        "success": True,
        "enforcement_id": eid,
        "ends": _stored(store)[0]["ends_at"],
    }
    assert ttl.to_ms(_stored(store)[0]["ends_at"]) == NOW + 90 * ttl.DAY_MS
    refused = _tool(enforcement_id=eid, ttl="91d")
    assert refused["success"] is False
    assert "90 days" in refused["error"] and "never" in refused["error"]
    assert ttl.to_ms(_stored(store)[0]["ends_at"]) == NOW + 90 * ttl.DAY_MS
    assert _tool(enforcement_id=eid, never=True) == {"success": True, "enforcement_id": eid, "ends": "never"}
    assert _stored(store)[0][ttl.NEVER] is True
    assert "ends_at" not in _stored(store)[0]
    assert _tool(enforcement_id=eid, ttl="7d")["success"] is True
    assert ttl.NEVER not in _stored(store)[0]
    assert _tool(enforcement_id="absent", ttl="7d")["success"] is False
    assert _tool(enforcement_id=eid)["success"] is False
    assert _tool(enforcement_id=eid, ttl="7d", never=True)["success"] is False


@pytest.mark.feature("enforcement-lifetimes")
@pytest.mark.parametrize("arguments", [{"never": True}, {"ttl": "8d"}])
def test_the_tool_refuses_an_agent_never_and_more_than_seven_days(
    store: Path, monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any]
) -> None:
    _operator(monkeypatch, False)
    eid = enforcement.add_enforcement("agent rule", 5)
    before = _stored(store)
    assert _tool(enforcement_id=eid, **arguments)["success"] is False
    assert _stored(store) == before
    assert _tool(enforcement_id=eid, ttl="7d")["success"] is True


@pytest.mark.feature("enforcement-lifetimes")
def test_the_tool_list_shows_an_enforcement_that_never_expires(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _operator(monkeypatch, True)
    eid = enforcement.add_enforcement("standing rule", 5) or ""
    assert enforcement.set_never(eid, operator=True)
    listed = json.loads(anyio.run(tools.enforcement_list))["enforcements"]
    assert [(entry["id"], entry[ttl.NEVER], "ends_at" in entry) for entry in listed] == [(eid, True, False)]
    with pytest.raises(enforcement.EnforcementError):
        enforcement.set_never(eid, operator=False)


@pytest.mark.feature("enforcement-lifetimes")
def test_the_live_check_is_registered_and_fails_once_a_lifetime_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import enforcement_lifetimes
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["enforcement-lifetimes-hold"] is enforcement_lifetimes.holds
    assert enforcement_lifetimes.holds()
    with monkeypatch.context() as lost:
        lost.setattr(ttl, "never", lambda entry: False)
        assert not enforcement_lifetimes.holds()
    with monkeypatch.context() as lost:
        lost.setattr(ttl, "within_max", lambda ttl_ms: ttl_ms)
        assert not enforcement_lifetimes.holds()
    with monkeypatch.context() as lost:
        lost.setattr(ttl, "DEFAULT_TTL_MS", 8 * ttl.DAY_MS)
        assert not enforcement_lifetimes.holds()
    assert enforcement_lifetimes.holds()
