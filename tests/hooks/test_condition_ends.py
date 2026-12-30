"""A condition shipped in git ends seven days after its row's day; the operator's words keep it longer."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hooks.context import conditions
from scripts import ttl

SHIPPED = 1_798_070_400_000
DAY = ttl.DAY_MS
ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "profiles" / "package"


@pytest.fixture(autouse=True)
def real_end_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttl, "STANDING_SHIPPED_AT_MS", SHIPPED)


def _clock(monkeypatch: pytest.MonkeyPatch, days: float) -> None:
    monkeypatch.setattr(conditions.time, "time", lambda: (SHIPPED + days * DAY) / 1000)


def _folder(root: Path, *names: str) -> Path:
    folder = root / "profiles" / "role" / ".claude" / "conditions"
    folder.mkdir(parents=True)
    for name in names:
        (folder / name).write_text("exit 0\n")
    return folder


def _files(folder: Path) -> list[str]:
    return sorted(entry["file"] for entry in conditions.scan_layers([("profile:role", folder)])[0])


@pytest.mark.feature("standing-instructions-end")
def test_an_ended_shipped_condition_is_not_run_and_a_forced_one_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "pre-Bash-ended.sh", "pre-Bash-forced.sh", "pre-Bash-unforced.sh")
    rows = {
        "pre-Bash-ended.sh": {"at": "2026-12-24"},
        "pre-Bash-forced.sh": {"at": "2026-12-24", "ends_at": "2027-12-18", "forced": "one year for these"},
        "pre-Bash-unforced.sh": {"at": "2026-12-24", "ends_at": "2027-12-18"},
    }
    (tmp_path / conditions.ENDS_FILE).write_text(json.dumps({"conditions": rows}))
    _clock(monkeypatch, 6.9)
    assert _files(folder) == sorted(rows)
    _clock(monkeypatch, 7)
    assert _files(folder) == ["pre-Bash-forced.sh"]


@pytest.mark.feature("standing-instructions-end")
def test_an_unreadable_table_leaves_every_shipped_condition_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "pre-Bash-kept.sh")
    (tmp_path / conditions.ENDS_FILE).write_text("{")
    _clock(monkeypatch, 400)
    assert _files(folder) == ["pre-Bash-kept.sh"]


@pytest.mark.feature("standing-instructions-end")
def test_the_cached_index_lapses_when_the_next_live_condition_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "pre-Bash-first.sh", "pre-Bash-second.sh")
    rows = {"pre-Bash-first.sh": {"at": "2026-12-24"}, "pre-Bash-second.sh": {"at": "2026-12-26"}}
    (tmp_path / conditions.ENDS_FILE).write_text(json.dumps({"conditions": rows}))
    monkeypatch.setattr(conditions, "layer_dirs", lambda state, cwd=None: ([("profile:role", folder)], []))
    monkeypatch.setattr(conditions, "_fresh", lambda sig, now_ns: False)
    scanned: list[float] = []
    scan = conditions.scan_layers
    monkeypatch.setattr(conditions, "scan_layers", lambda layers: (scanned.append(1), scan(layers))[1])

    def run_files() -> list[str]:
        return [entry["file"] for entry in conditions.matching("pre", "Bash", {})]

    _clock(monkeypatch, 1)
    assert run_files() == run_files() == ["pre-Bash-first.sh", "pre-Bash-second.sh"]
    assert len(scanned) == 1
    _clock(monkeypatch, 8)
    assert run_files() == run_files() == ["pre-Bash-second.sh"]
    assert len(scanned) == 2


@pytest.mark.feature("standing-instructions-end")
def test_every_shipped_package_condition_has_a_row_with_its_day_and_his_words_beside_a_longer_end() -> None:
    rows = json.loads((PACKAGE / conditions.ENDS_FILE).read_text())["conditions"]
    shipped = {
        path.name
        for folder in PACKAGE.rglob("conditions")
        if folder.is_dir()
        for path in folder.iterdir()
        if path.is_file() and not conditions.is_ignored(path.name)
    }
    assert set(rows) == set(conditions.package_row_keys(sorted(shipped)).values())
    today = datetime.now(timezone.utc).date().isoformat()
    for name, row in rows.items():
        assert row["at"] <= max(today, "2026-12-24"), name
        assert "ends_at" not in row or ttl.forced(row), name


@pytest.mark.feature("standing-instructions-end")
def test_a_package_condition_is_found_by_its_short_name_with_its_last_day() -> None:
    folder = PACKAGE / "roles" / "master" / ".claude" / "conditions"
    filename = next(path.name for path in folder.iterdir() if path.name.endswith("-no_dev_pull_request.py"))

    assert conditions.short_name(filename) == "no_dev_pull_request.py"
    ends = conditions.shipped_ends(folder)
    assert ttl.iso(ends[filename]) == "2027-12-18T00:00:00Z"


@pytest.mark.feature("shipped-guards-judged")
def test_no_shipped_condition_is_renewed_from_a_day_to_come() -> None:
    rows = json.loads((PACKAGE / conditions.ENDS_FILE).read_text())["conditions"]
    today = datetime.now(timezone.utc).date().isoformat()
    assert [name for name, row in rows.items() if row.get("renewed_at", "") > today] == []


@pytest.mark.feature("quiet-gate-knows-steady-work")
def test_the_quiet_condition_still_records_after_the_last_day_of_december() -> None:
    row = json.loads((PACKAGE / conditions.ENDS_FILE).read_text())["conditions"]["quiet_claim.sh"]
    renewed = datetime.fromisoformat(row["renewed_at"]).replace(tzinfo=timezone.utc)
    assert renewed <= datetime.now(timezone.utc)
    for role in ("engineer", "cicd", "qa", "reviewer"):
        ends = conditions.shipped_ends(PACKAGE / "roles" / role / ".claude" / "conditions")["pre-any-quiet_claim.sh"]
        assert ends == int(renewed.timestamp() * 1000) + 7 * DAY
        assert ends > SHIPPED + 7 * DAY, "it would end on 31 December 2026"
