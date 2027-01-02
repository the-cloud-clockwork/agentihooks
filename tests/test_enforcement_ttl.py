"""Every enforcement ends at its ends_at: seven days by default, longer only for the operator, the same on hives."""

import json
import sys
from pathlib import Path

import pytest

from hooks.context import enforcement
from scripts import install, ttl

NOW = ttl.SHIPPED_AT_MS + ttl.DAY_MS


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "enforcements.json"
    monkeypatch.setattr(enforcement, "_store_path", lambda: path)
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(enforcement, "_get_active_profile", lambda: None)
    monkeypatch.setattr(enforcement, "_now_ms", lambda: NOW)
    monkeypatch.setattr("hooks.context.conditions.hive_configured", lambda: False)
    return path


def _run(monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["agentihooks", *args])
    install.main()


@pytest.mark.feature("instruction-ttl-enforcements")
def test_a_new_enforcement_ends_seven_days_after_it_is_set(store: Path) -> None:
    eid = enforcement.add_enforcement("no patches", 5)
    entry = json.loads(store.read_text())["enforcements"][0]
    assert entry["id"] == eid
    assert ttl.to_ms(entry["ends_at"]) == NOW + 7 * ttl.DAY_MS


@pytest.mark.feature("instruction-ttl-enforcements")
def test_an_entry_that_keeps_its_times_as_epoch_milliseconds_ends_by_them() -> None:
    assert ttl.ends({"ends_at": NOW}) == NOW
    assert ttl.ends({"at": NOW}) == NOW + 7 * ttl.DAY_MS
    assert ttl.expired({"created_at": NOW}, NOW + 7 * ttl.DAY_MS)
    assert not ttl.expired({"created_at": NOW}, NOW + 7 * ttl.DAY_MS - 1)
    assert ttl.ends({"at": True}) == ttl.SHIPPED_AT_MS + 7 * ttl.DAY_MS


@pytest.mark.feature("instruction-ttl-enforcements")
def test_the_loader_drops_ended_entries_from_every_layer(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    rows = [
        {"id": "kept", "message": "m", "cadence": 3, "ends_at": ttl.iso(NOW + ttl.DAY_MS)},
        {"id": "ended", "message": "m", "cadence": 3, "ends_at": ttl.iso(NOW - 1)},
        {"id": "undated", "message": "m", "cadence": 3},
    ]
    (bundle / "enforcements.json").write_text(json.dumps({"enforcements": rows}))
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: bundle)
    store.write_text(
        json.dumps(
            {"enforcements": [{"id": "old", "message": "m", "cadence": 3, "created_at": ttl.iso(NOW - 8 * ttl.DAY_MS)}]}
        )
    )
    assert sorted(e["id"] for e in enforcement.load_all_enforcements()) == ["kept", "undated"]
    monkeypatch.setattr(enforcement, "_now_ms", lambda: ttl.SHIPPED_AT_MS + 8 * ttl.DAY_MS)
    assert [e["id"] for e in enforcement.load_all_enforcements()] == []


@pytest.mark.feature("instruction-ttl-enforcements")
def test_expire_runtime_deletes_ended_entries(store: Path) -> None:
    store.write_text(
        json.dumps(
            {
                "enforcements": [
                    {"id": "live", "message": "m", "cadence": 3, "created_at": ttl.iso(NOW)},
                    {"id": "gone", "message": "m", "cadence": 3, "created_at": ttl.iso(NOW - 8 * ttl.DAY_MS)},
                ]
            }
        )
    )
    assert enforcement.expire_runtime(NOW) == ["gone"]
    assert [e["id"] for e in json.loads(store.read_text())["enforcements"]] == ["live"]


@pytest.mark.feature("instruction-ttl-enforcements")
def test_a_ttl_above_seven_days_is_refused_for_an_agent(
    store: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ttl, "is_operator", lambda environ=None: False)
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "enforcement", "set", "long rule", "--ttl", "30d")
    assert exc.value.code == 1
    assert ttl.REFUSAL in capsys.readouterr().err
    assert not store.exists()


@pytest.mark.feature("instruction-ttl-enforcements")
def test_the_operator_sets_a_ttl_above_seven_days(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttl, "is_operator", lambda environ=None: True)
    _run(monkeypatch, "enforcement", "set", "long rule", "--ttl", "30d")
    entry = json.loads(store.read_text())["enforcements"][0]
    assert ttl.to_ms(entry["ends_at"]) == NOW + 30 * ttl.DAY_MS


@pytest.mark.feature("instruction-ttl-enforcements")
def test_a_global_set_with_a_hive_goes_to_the_bundle(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.setattr("hooks.context.conditions.hive_configured", lambda: True)
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: bundle)
    eid = enforcement.add_enforcement("hive wide", 5)
    assert [e["id"] for e in json.loads((bundle / "enforcements.json").read_text())["enforcements"]] == [eid]
    assert not store.exists()


@pytest.mark.feature("instruction-ttl-enforcements")
def test_a_global_set_with_a_hive_and_no_bundle_is_refused(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.conditions.hive_configured", lambda: True)
    with pytest.raises(enforcement.EnforcementError, match="hive"):
        enforcement.add_enforcement("hive wide", 5)
    assert not store.exists()


@pytest.mark.feature("instruction-ttl-enforcements")
def test_list_local_only_exits_one_on_a_runtime_entry(
    store: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as clean:
        _run(monkeypatch, "enforcement", "list", "--local-only")
    assert clean.value.code == 0
    eid = enforcement.add_enforcement("workstation only", 5)
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, "enforcement", "list", "--local-only")
    assert exc.value.code == 1
    assert eid is not None
    assert eid in capsys.readouterr().out


@pytest.mark.feature("instruction-ttl-enforcements")
def test_the_operator_check_fails_closed_when_the_store_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from scripts.gates import base
    from scripts.swarm import store
    from scripts.swarm.store import Unreachable

    reached: list[object] = []

    def down(environ: object = None) -> None:
        reached.append(environ)
        raise Unreachable("redis down")

    monkeypatch.setattr(base.Who, "from_env", lambda environ=None: SimpleNamespace(name="", swarm=""))
    monkeypatch.setattr(store, "connect", down)
    assert ttl.is_operator({}) is False
    assert reached == [{}]


@pytest.mark.feature("instruction-ttl-enforcements")
def test_the_operator_check_fails_closed_when_the_identity_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.gates import base
    from scripts.swarm import store

    read: list[object] = []
    connected: list[object] = []

    def unread(environ: object = None) -> None:
        read.append(environ)
        raise RuntimeError("no session")

    monkeypatch.setattr(base.Who, "from_env", unread)
    monkeypatch.setattr(store, "connect", lambda environ=None: connected.append(environ))
    assert ttl.is_operator({}) is False
    assert read == [{}]
    assert connected == []


@pytest.mark.feature("instruction-ttl-enforcements")
def test_the_operator_check_fails_closed_when_its_modules_cannot_be_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.gates

    monkeypatch.delattr(scripts.gates, "base", raising=False)
    monkeypatch.setitem(sys.modules, "scripts.gates.base", None)
    assert ttl.is_operator({}) is False


@pytest.mark.feature("instruction-ttl-enforcements")
@pytest.mark.parametrize("words", [["--ttl", "30d", "long rule"], ["long rule", "--ttl", "30d"]])
def test_enforcement_set_takes_the_ttl_flag_before_or_after_the_text(
    store: Path, monkeypatch: pytest.MonkeyPatch, words: list[str]
) -> None:
    monkeypatch.setattr(ttl, "is_operator", lambda environ=None: True)
    _run(monkeypatch, "enforcement", "set", *words)
    entry = json.loads(store.read_text())["enforcements"][0]
    assert entry["message"] == "long rule"
    assert ttl.to_ms(entry["ends_at"]) == NOW + 30 * ttl.DAY_MS
