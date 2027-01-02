"""The canary command of a built package finds every case and stand in with no checkout beside it."""

import json
import subprocess
from pathlib import Path

import pytest

from scripts.doctrine import canary
from tests.test_clean_install_version import _run, _tagged_wheel, _venv_with

LOADED = """
import json, runpy
from scripts.doctrine import canary
for stub in (canary.BROWSER, canary.HANDOFF):
    runpy.run_path(str(canary.CASES / stub))
print(json.dumps([str(canary.CASES), [case.name for case in canary.load_all(canary.CASES)]]))
"""


@pytest.mark.feature("doctrine-canary")
@pytest.mark.network
def test_the_command_of_a_built_package_lists_and_loads_every_case(tmp_path: Path) -> None:
    bin_dir = _venv_with(tmp_path, _tagged_wheel(tmp_path))
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    names = [path.stem for path in sorted(canary.CASES.glob("*.yaml"))]
    assert names

    asked = ["doctrine", "canary", "--profile", "engineer", "--case", "absent", "--out", "/nowhere/out"]
    told = subprocess.run(
        [str(bin_dir / "agentihooks"), *asked], cwd=home, env=env, capture_output=True, text=True, timeout=120
    )
    assert told.returncode == 1
    assert f"no case absent; known: {', '.join(names)}" in told.stderr

    folder, loaded = json.loads(_run([str(bin_dir / "python"), "-c", LOADED], cwd=home, env=env))
    assert Path(folder).is_relative_to(tmp_path / "venv")
    assert loaded == names
