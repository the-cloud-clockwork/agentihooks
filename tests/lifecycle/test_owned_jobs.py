from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import owned_launches, process_launch_inventory

HERE = owned_launches.identity(os.getpid(), Path("/proc"))
START = "subprocess.Popen(['child'], start_new_session=True)"
HEAD = "import subprocess\nfrom scripts import owned_launches\n"


def records() -> list[dict[str, Any]]:
    return owned_launches.read_records(owned_launches.state_home())


def kept(name: str, kind: str = "bounded-child", **changes: Any) -> str:
    record_id = name * 32
    record = {
        "id": record_id,
        "kind": kind,
        "identity": {**(HERE or {}), "start_time": 1},
        "owner": None,
        "created_at": 1000,
        "scope": "",
        "protected": False,
        "phase": "running",
        **changes,
    }
    home = owned_launches.state_home()
    owned_launches.atomic(owned_launches.record_path(home, record_id), record)
    return record_id


@pytest.mark.feature("owned-script-jobs")
def test_a_job_is_recorded_before_it_starts_with_a_time_limit_as_its_owner() -> None:
    before: list[dict[str, Any]] = []
    child = Mock(pid=os.getpid())

    def start() -> Any:
        before.extend(records())
        return child

    assert owned_launches.job(start, seconds=300) is child
    [pending] = before
    assert (pending["kind"], pending["phase"], pending["owner"]["kind"]) == ("bounded-child", "pending", "execution")
    uptime = float(Path("/proc/uptime").read_text().split()[0])
    assert 240 < pending["owner"]["deadline"] - uptime <= 300
    [after] = records()
    assert (after["id"], after["phase"], after["identity"]) == (pending["id"], "running", HERE)


@pytest.mark.feature("owned-script-jobs")
def test_a_job_drops_the_records_of_ended_jobs_and_keeps_every_other() -> None:
    kept("a")
    kept("b", identity={**(HERE or {}), "pid": 2**22 + 1})
    others = {
        kept("c", identity=HERE),
        kept("d", kind="hook-helper"),
        kept("e", identity=None, phase="pending"),
    }
    owned_launches.job(lambda: Mock(pid=os.getpid()), seconds=300)
    found = {row["id"] for row in records()}
    assert others < found
    assert len(found) == len(others) + 1


@pytest.mark.feature("owned-script-jobs")
def test_a_job_whose_starter_returns_no_process_keeps_an_unclaimed_ticket() -> None:
    nothing: Any = None
    assert owned_launches.job(lambda: nothing, seconds=300) is None
    assert [(row["phase"], row["identity"]) for row in records()] == [("pending", None)]


@pytest.mark.feature("owned-script-jobs")
@pytest.mark.parametrize("fails", [False, True])
def test_a_waited_start_is_owned_by_its_caller_and_leaves_no_record_once_reaped(fails: bool) -> None:
    def run() -> None:
        with owned_launches.waited(lambda: subprocess.Popen([sys.executable, "-c", "pass"])) as child:
            [record] = records()
            assert (record["kind"], record["phase"], record["owner"]) == ("bounded-child", "running", HERE)
            assert record["identity"]["pid"] == child.pid
            child.wait(30)
            if fails:
                raise RuntimeError("the caller failed")

    if fails:
        with pytest.raises(RuntimeError, match="the caller failed"):
            run()
    else:
        run()
    assert records() == []


@pytest.mark.feature("owned-script-jobs")
def test_a_waited_start_its_caller_left_running_keeps_its_record() -> None:
    with owned_launches.waited(lambda: subprocess.Popen(["sleep", "60"])) as child:
        pass
    try:
        assert [row["identity"]["pid"] for row in records()] == [child.pid]
    finally:
        child.kill()
        child.wait(30)


def errors(root: Path, body: str, kind: str) -> list[str]:
    folder = root / "scripts"
    folder.mkdir(exist_ok=True)
    (folder / "example.py").write_text(HEAD + body)
    [site] = process_launch_inventory.collect(root)
    return process_launch_inventory.check(root, {site.key: kind})


@pytest.mark.feature("owned-script-jobs")
@pytest.mark.parametrize(
    ("body", "kind", "refused"),
    [
        pytest.param(f"def go():\n    {START}\n", "bounded-child", True, id="no record"),
        pytest.param(f"{START}\n", "hook-helper", True, id="no record at the top of a module"),
        pytest.param(
            f"def other():\n    owned_launches.job(1)\ndef go():\n    {START}\n",
            "bounded-child",
            True,
            id="another function records",
        ),
        pytest.param(f"def go():\n    owned_launches.job(lambda: {START})\n", "bounded-child", False, id="a job"),
        pytest.param(
            f"def go():\n    with owned_launches.waited(lambda: {START}):\n        pass\n",
            "bounded-child",
            False,
            id="waited",
        ),
        pytest.param(f"def go():\n    {START}\n", "agent", False, id="an agent the sweep never ends"),
        pytest.param("def go():\n    subprocess.Popen(['child'])\n", "bounded-child", False, id="not detached"),
    ],
)
def test_a_detached_start_without_a_record_fails_the_inventory(
    tmp_path: Path, body: str, kind: str, refused: bool
) -> None:
    found = errors(tmp_path, body, kind)
    assert [error.split(":")[0] for error in found] == (["detached launch without a record"] if refused else [])


@pytest.mark.feature("owned-script-jobs")
def test_a_start_covered_elsewhere_names_how_and_still_exists() -> None:
    root = Path(__file__).resolve().parents[2]
    files = {key.partition(":")[0] for key in process_launch_inventory.COVERED}
    keys = {site.key for name in files for site in process_launch_inventory.python_starts(root, name)}
    assert process_launch_inventory.COVERED
    for key, how in process_launch_inventory.COVERED.items():
        assert key in keys and how
