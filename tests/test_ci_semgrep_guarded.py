import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github/scripts/semgrep-guarded.sh"
STUB = r"""#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

root = Path(os.environ["RUNNER_TEMP"])
mode = "thread" if Path(sys.argv[0]).name == "python" else "outage"
(root / f"{mode}.args").write_text(json.dumps(sys.argv[1:]))
(root / f"{mode}.started").touch()
other = "outage" if mode == "thread" else "thread"
deadline = time.monotonic() + 10
if os.environ["PARALLEL"] == "yes":
    while not (root / f"{other}.started").exists():
        if time.monotonic() > deadline:
            sys.exit(88)
        time.sleep(0.01)
    if mode != os.environ["FIRST"]:
        while not (root / f"{other}.done").exists():
            if time.monotonic() > deadline:
                sys.exit(89)
            time.sleep(0.01)
if mode == "thread":
    Path(sys.argv[sys.argv.index("--report") + 1]).write_text('{"complete": true}')
(root / f"{mode}.done").touch()
print(f"{mode} complete", flush=True)
sys.exit(7 if os.environ["FAIL"] == mode else 0)
"""


def _run(
    tmp_path: Path, mode: str = "parallel", fail: str = "", first: str = "thread", script: Path = SCRIPT
) -> subprocess.CompletedProcess[str]:
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for command in ("python", "semgrep"):
        executable = binaries / command
        executable.write_text(STUB)
        executable.chmod(0o755)
    git = binaries / "git"
    git.write_text("#!/usr/bin/env bash\nset -euo pipefail\nprintf '%s\\n' fixed-merge-base\n")
    git.chmod(0o755)
    grader = tmp_path / "grader"
    (grader / "scripts").mkdir(parents=True)
    (grader / "scripts/ci_thread_patches.py").touch()
    for rule in ("one", "two"):
        path = grader / f".semgrep-incidents/{rule}.yml"
        path.parent.mkdir(exist_ok=True)
        path.touch()
    return subprocess.run(
        ["bash", str(script), mode],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "BASE": "caller-base",
            "RULES": ".semgrep-incidents/one.yml .semgrep-incidents/two.yml",
            "PARALLEL": "yes" if mode == "parallel" else "no",
            "FIRST": first,
            "FAIL": fail,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.feature("semgrep-guarded-scans-concurrent")
@pytest.mark.parametrize("first", ["thread", "outage"])
@pytest.mark.parametrize("fail", ["", "thread", "outage"])
def test_both_scans_start_and_finish_before_either_failure_is_propagated(tmp_path: Path, first: str, fail: str) -> None:
    result = _run(tmp_path, fail=fail, first=first)
    assert (result.returncode != 0) == bool(fail), result.stdout + result.stderr
    for mode in ("thread", "outage"):
        assert (tmp_path / f"{mode}.done").exists(), result.stdout + result.stderr
        assert f"{mode} complete" in result.stdout
    assert json.loads((tmp_path / "thread-patches.json").read_text()) == {"complete": True}


@pytest.mark.feature("semgrep-guarded-scans-concurrent")
@pytest.mark.parametrize("mode", ["thread", "outage"])
def test_independent_modes_keep_protected_inputs_and_failure_status(tmp_path: Path, mode: str) -> None:
    result = _run(tmp_path, mode=mode, fail=mode)
    assert result.returncode == 7, result.stdout + result.stderr
    args = json.loads((tmp_path / f"{mode}.args").read_text())
    if mode == "thread":
        assert args[0] == str(tmp_path / "grader/scripts/ci_thread_patches.py")
        assert args[args.index("--base") + 1] == "fixed-merge-base"
        assert args.count("--rule") == 2
        assert str(tmp_path / "grader/.semgrep-incidents/hive-thread-mock-alive-leaks.yml") in args
    else:
        assert args[:9] == [
            "scan",
            "--error",
            "--strict",
            "--timeout",
            "30",
            "--metrics",
            "off",
            "--x-ignore-semgrepignore-files",
            "--config",
        ]
        assert args.count("--config") == 4
        assert args[-1] == "tests"


@pytest.mark.feature("semgrep-guarded-scans-concurrent")
def test_workflow_keeps_the_scans_separate_and_always_retains_the_thread_report() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/semgrep.yml").read_text())
    steps = workflow["jobs"]["gates"]["steps"]
    thread = next(
        step for step in steps if step.get("name") == "Shared Thread patches keep an exact shrinking baseline"
    )
    outage = next(step for step in steps if step.get("name") == "Outage rules for tests hold on every test file")
    assert thread["env"] == {"BASE": "${{ inputs.base }}"}
    assert "grader=scripts/ci_thread_patches.py" in thread["run"]
    assert '--report "$RUNNER_TEMP/thread-patches.json"' in thread["run"]
    assert len(outage["env"]["RULES"].split()) >= 10
    assert "semgrep scan --error --strict --timeout 30" in outage["run"]
    report = next(step for step in steps if step.get("name") == "Retain every shared Thread patch identity")
    assert report["if"] == "always()"
    assert report["with"]["if-no-files-found"] == "error"
    assert steps.index(thread) < steps.index(report) < steps.index(outage)


@pytest.mark.feature("semgrep-guarded-scans-concurrent")
def test_failure_regression_rejects_a_mutant_that_discards_wait_status(tmp_path: Path) -> None:
    source = SCRIPT.read_text()
    needle = 'wait "$pid" || status=1'
    assert source.count(needle) == 1
    mutant = tmp_path / "mutant.sh"
    mutant.write_text(source.replace(needle, 'wait "$pid" || true'))
    result = _run(tmp_path, fail="outage", script=mutant)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "thread.done").exists()
    assert (tmp_path / "outage.done").exists()
