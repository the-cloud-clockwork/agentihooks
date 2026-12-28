import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
TARGET = "tests/inbox/test_codex_pump.py::test_an_open_server_request_holds_a_nudge_too"
NEIGHBOURS = (HERE / "alarm_replay_order.txt").read_text().splitlines()
CASES = {
    "alone": ([], "", range(0, 1400, 2)),
    "alone-with-a-planted-coroutine": ([], "1", range(0, 1400, 2)),
    **{f"after-its-neighbours-{part}": (NEIGHBOURS, "", range(part, 7700, 88)) for part in range(0, 88, 11)},
}


@pytest.mark.parametrize("case", CASES)
def test_the_codex_pump_test_never_stands(case: str, tmp_path: Path) -> None:
    before, plant, phases = CASES[case]
    out = tmp_path / "out.txt"
    env = {key: value for key, value in os.environ.items() if key != "PYTEST_ADDOPTS" and "XDIST" not in key}
    env.update(REPLAY_OUT=str(out), REPLAY_PLANT=plant, REPLAY_PHASES=",".join(map(str, phases)))
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "tests.inbox.alarm_replay"]
    run = subprocess.run(
        [*command, *before, TARGET], cwd=HERE.parents[1], env=env, capture_output=True, text=True, timeout=600
    )
    written = out.read_text()
    report = f"REPLAY {case} exit {run.returncode}\n{written}\n{run.stdout[-3000:]}\n{run.stderr[-3000:]}"
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / f"replay-{case}.txt").write_text(report)
    print(report[-12000:])
    assert '"stood": 0' in written, f"{case} stood"
