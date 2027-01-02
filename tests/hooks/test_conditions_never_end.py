"""Conditions are guardrails and never expire: no condition of any layer ends, is skipped or is deleted because time
has passed, whatever an old table of ends, an old record of ends or the age of its file says."""

import json
import os
from pathlib import Path

import pytest

from hooks.context import conditions
from scripts import ttl

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "profiles" / "package"
DECEMBER_S = 1_798_160_000.0
YEARS_AHEAD_S = 1_798_848_000.0 + 5 * 366 * 86_400
WRITTEN_S = 1_790_000_000
LAYERS = ("package", "bundle", "profile:role", "runtime", "directory")
TARGETS = ("claude", "codex", "copilot")
OLD_TABLE = "condition-ends.json"
OLD_RECORD = ".ttl.json"
GONE = ("runtime_ends", "shipped_ends", "expire_runtime", "ends_table", "TTL_FILE")
LEFT_TO_END = (
    "bias.filter.yaml",
    "blind.filter.yaml",
    "relevance.filter.yaml",
    "identity_pin.py",
    "no_shell_writes.py",
)
QUIET_ROLES = ("engineer", "cicd", "qa", "reviewer")
EMPTY_STEP: dict[str, object] = {"any": [], "exact": {}, "mcp": [], "mcp_server": {}, "cli": {}}


def _years_ahead(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conditions.time, "time", lambda: YEARS_AHEAD_S)


def _guard(root: Path) -> Path:
    folder = root / "layer" / ".claude" / "conditions"
    folder.mkdir(parents=True)
    guard = folder / "pre-Bash-guard.sh"
    guard.write_text("exit 0\n")
    os.utime(guard, (WRITTEN_S, WRITTEN_S))
    return guard


def _old_rule(root: Path, guard: Path, row: bool) -> None:
    rows = {guard.name: {"at": "2026-12-24", "ended": "an agent let it end"}} if row else {}
    (root / OLD_TABLE).write_text(json.dumps({"conditions": rows}))
    (guard.parent / OLD_RECORD).write_text(json.dumps({guard.name: 1} if row else {}))


def _package_folders() -> list[tuple[str, Path]]:
    folders = sorted(folder for folder in PACKAGE.rglob("conditions") if folder.is_dir())
    return [
        ("package" if folder.parent == PACKAGE else f"profile:{folder.parents[1].name}", folder) for folder in folders
    ]


def _cached(monkeypatch: pytest.MonkeyPatch, guard: Path) -> list[int]:
    monkeypatch.setattr(conditions, "layer_dirs", lambda state, cwd=None: ([("profile:role", guard.parent)], []))
    monkeypatch.setattr(conditions, "_fresh", lambda sig, now_ns: False)
    scanned: list[int] = []
    scan = conditions.scan_layers
    monkeypatch.setattr(conditions, "scan_layers", lambda layers: (scanned.append(1), scan(layers))[1])
    return scanned


def _run_files() -> list[str]:
    return [entry["file"] for entry in conditions.matching("pre", "Bash", {})]


def _cache_file(target: str) -> Path:
    found = sorted((conditions.runtime_dir().parent / "cache").glob(f"conditions-index.{target}.*.json"))
    assert len(found) == 1, found
    return found[0]


@pytest.mark.feature("instruction-ttl-conditions")
@pytest.mark.parametrize("row", [True, False], ids=["old row", "no row"])
@pytest.mark.parametrize("source", LAYERS)
def test_a_condition_of_every_layer_still_runs_years_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, row: bool
) -> None:
    guard = _guard(tmp_path)
    _old_rule(tmp_path, guard, row)
    _years_ahead(monkeypatch)
    entries, invalid = conditions.scan_layers([(source, guard.parent)])
    assert [(entry["source"], entry["file"]) for entry in entries] == [(source, guard.name)]
    assert invalid == []
    assert "ends" not in entries[0]
    assert guard.is_file()


@pytest.mark.feature("instruction-ttl-conditions")
def test_the_expiry_job_deletes_no_runtime_condition() -> None:
    directory = conditions.runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    guard = directory / "pre-Bash-guard.sh"
    guard.write_text("exit 0\n")
    os.utime(guard, (WRITTEN_S, WRITTEN_S))
    (directory / OLD_RECORD).write_text(json.dumps({guard.name: 1}))
    assert ttl.expire_local(int(YEARS_AHEAD_S * 1000)) == {"enforcements": []}
    assert guard.is_file()


@pytest.mark.feature("instruction-ttl-conditions")
def test_a_created_runtime_condition_records_no_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conditions, "hive_configured", lambda: False)
    made = conditions.create_condition(step="pre", matcher="Bash", name="probe", script="exit 0")
    assert made["layer"] == "runtime"
    assert not (conditions.runtime_dir() / OLD_RECORD).exists()
    _years_ahead(monkeypatch)
    entries, _invalid = conditions.scan_layers([("runtime", conditions.runtime_dir())])
    assert [entry["file"] for entry in entries] == [made["file"]]


@pytest.mark.feature("instruction-ttl-conditions")
@pytest.mark.parametrize("target", TARGETS)
def test_the_cached_index_holds_no_end_and_never_lapses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    guard = _guard(tmp_path)
    _old_rule(tmp_path, guard, True)
    scanned = _cached(monkeypatch, guard)
    monkeypatch.setattr(conditions.time, "time", lambda: DECEMBER_S)
    assert _run_files() == [guard.name]
    record = _cache_file(target).read_text()
    assert '"expires"' not in record
    assert '"ends"' not in record
    _years_ahead(monkeypatch)
    assert _run_files() == _run_files() == [guard.name]
    assert len(scanned) == 1


@pytest.mark.feature("instruction-ttl-conditions")
def test_an_index_cached_under_the_old_rule_is_built_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    guard = _guard(tmp_path)
    scanned = _cached(monkeypatch, guard)
    assert _run_files() == [guard.name]
    cache = _cache_file("claude")
    record = json.loads(cache.read_text())
    cache.write_text(json.dumps({**record, "version": 6, "index": {"pre": EMPTY_STEP}, "expires": None}))
    assert _run_files() == [guard.name]
    assert len(scanned) == 2


@pytest.mark.feature("instruction-ttl-conditions")
def test_every_condition_the_package_ships_still_runs_years_later(monkeypatch: pytest.MonkeyPatch) -> None:
    _years_ahead(monkeypatch)
    folders = _package_folders()
    assert folders
    for source, folder in folders:
        shipped = sorted(
            path.name for path in folder.iterdir() if path.is_file() and not conditions.is_ignored(path.name)
        )
        entries, invalid = conditions.scan_layers([(source, folder)])
        assert sorted(entry["file"] for entry in entries) == shipped, folder
        assert invalid == [], folder


@pytest.mark.feature("instruction-ttl-conditions")
def test_the_five_conditions_that_were_left_to_end_run_again() -> None:
    running = {
        conditions.short_name(entry["file"])
        for source, folder in _package_folders()
        for entry in conditions.scan_layers([(source, folder)])[0]
    }
    assert sorted(set(LEFT_TO_END) - running) == []


@pytest.mark.feature("instruction-ttl-conditions")
def test_the_conditions_module_keeps_no_path_that_ends_one() -> None:
    assert [name for name in GONE if hasattr(conditions, name)] == []


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_the_quiet_condition_still_records_years_later(monkeypatch: pytest.MonkeyPatch) -> None:
    _years_ahead(monkeypatch)
    for role in QUIET_ROLES:
        folder = PACKAGE / "roles" / role / ".claude" / "conditions"
        entries, _invalid = conditions.scan_layers([(f"profile:{role}", folder)])
        assert "pre-any-quiet_claim.sh" in [entry["file"] for entry in entries], role
