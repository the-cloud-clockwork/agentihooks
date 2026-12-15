"""A runtime store condition ends seven days after it is written; conditions in git never end."""

import json
import os
import time
from pathlib import Path

import pytest

from hooks.context import conditions
from scripts import ttl


def _old(path: Path, days: int) -> None:
    then = time.time() - days * 86400
    os.utime(path, (then, then))


@pytest.mark.feature("instruction-ttl-conditions")
def test_a_runtime_condition_records_an_end_seven_days_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conditions, "hive_configured", lambda: False)
    conditions.arm_gate("s1")
    before = int(time.time() * 1000)
    made = conditions.create_condition(step="pre", matcher="Bash", name="probe", script="exit 0", session_id="s1")
    assert made["layer"] == "runtime"
    end = json.loads((conditions.runtime_dir() / conditions.TTL_FILE).read_text())[made["file"]]
    assert before + ttl.DEFAULT_TTL_MS <= end <= int(time.time() * 1000) + ttl.DEFAULT_TTL_MS


@pytest.mark.feature("instruction-ttl-conditions")
def test_the_scan_skips_ended_runtime_conditions_and_keeps_git_ones(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    bundle = tmp_path / "bundle"
    runtime.mkdir()
    bundle.mkdir()
    for directory in (runtime, bundle):
        for name in ("pre-Bash-fresh.sh", "pre-Bash-stale.sh"):
            (directory / name).write_text("exit 0\n")
    _old(runtime / "pre-Bash-stale.sh", 8)
    _old(bundle / "pre-Bash-stale.sh", 8)
    entries, _invalid = conditions.scan_layers([("bundle", bundle), ("runtime", runtime)])
    found = sorted((entry["source"], entry["file"]) for entry in entries)
    assert ("runtime", "pre-Bash-fresh.sh") in found
    assert ("runtime", "pre-Bash-stale.sh") not in found
    assert ("bundle", "pre-Bash-stale.sh") in found


@pytest.mark.feature("instruction-ttl-conditions")
def test_an_explicit_end_overrides_the_file_age(tmp_path: Path) -> None:
    (tmp_path / "pre-Bash-kept.sh").write_text("exit 0\n")
    _old(tmp_path / "pre-Bash-kept.sh", 30)
    now = int(time.time() * 1000)
    (tmp_path / conditions.TTL_FILE).write_text(json.dumps({"pre-Bash-kept.sh": now + ttl.DAY_MS}))
    assert conditions.runtime_ends(tmp_path) == {"pre-Bash-kept.sh": now + ttl.DAY_MS}


@pytest.mark.feature("instruction-ttl-conditions")
def test_expire_runtime_deletes_ended_condition_files() -> None:
    directory = conditions.runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "pre-Bash-live.sh").write_text("exit 0\n")
    (directory / "pre-Bash-gone.sh").write_text("exit 0\n")
    _old(directory / "pre-Bash-gone.sh", 8)
    assert conditions.expire_runtime(int(time.time() * 1000)) == ["pre-Bash-gone.sh"]
    assert sorted(p.name for p in directory.iterdir() if not p.name.startswith(".")) == ["pre-Bash-live.sh"]
