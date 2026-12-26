"""The images of the ledger compose file reach the runner after collection, outside the time of every test."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASE = "tests/test_ledger_compose_tls.py::test_local_front_renders_listener_for_certificate_pair[http]"
STACK = {
    "services": {
        "ledger": {"environment": {}},
        "api": {"environment": {}},
        "front": {"restart": "unless-stopped", "volumes": []},
    }
}
DOCKER = """#!{python}
import json
import os
import sys

with open(os.environ["DOCKER_CALLS"], "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if "pull" in sys.argv:
    sys.stderr.write(os.environ["PULL_FAULT"])
    sys.exit(bool(os.environ["PULL_FAULT"]))
if "config" in sys.argv:
    print({stack!r})
sys.exit("up" in sys.argv)
"""


def docker_calls(tmp_path: Path, *options: str, fault: str = "") -> tuple[list[list[str]], str]:
    """The docker calls and the output of a pytest run of one compose case. Its docker command is a stand-in that
    records each call and fails every `up`, so the case ends once its stack should start."""
    folder = tmp_path / "bin"
    folder.mkdir()
    docker = folder / "docker"
    docker.write_text(DOCKER.format(python=sys.executable, stack=json.dumps(STACK)))
    docker.chmod(0o755)
    calls = tmp_path / "calls.jsonl"
    calls.touch()
    environ = {
        **os.environ,
        "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}",
        "DOCKER_CALLS": str(calls),
        "PULL_FAULT": fault,
    }
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--tb=short"]
    done = subprocess.run([*command, *options, CASE], cwd=ROOT, env=environ, capture_output=True, text=True, timeout=50)
    return [json.loads(line) for line in calls.read_text().splitlines()], done.stdout + done.stderr


@pytest.mark.feature("compose-images-before-tests")
def test_the_images_are_pulled_once_before_the_case_whose_stack_starts_with_pulls_off(tmp_path: Path) -> None:
    calls, output = docker_calls(tmp_path)

    assert [index for index, call in enumerate(calls) if "pull" in call] == [0], output
    assert calls[0][:3] == ["compose", "-f", str(ROOT / "deploy/compose/ledger.yaml")]
    assert calls[0][calls[0].index("--policy") + 1] == "missing"
    started = next(call for call in calls if "up" in call)
    assert started[started.index("--pull") + 1] == "never"


@pytest.mark.feature("compose-images-before-tests")
def test_a_collection_only_run_calls_docker_not_at_all(tmp_path: Path) -> None:
    calls, output = docker_calls(tmp_path, "--collect-only")

    assert calls == []
    assert CASE.rpartition("::")[2] in output


@pytest.mark.feature("compose-images-before-tests")
def test_a_failed_pull_fails_the_case_with_its_words_and_starts_no_stack(tmp_path: Path) -> None:
    calls, output = docker_calls(tmp_path, fault="no route to the registry")

    assert "no route to the registry" in output
    assert "1 error" in output
    assert not any("up" in call for call in calls)
