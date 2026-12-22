"""A quick swarm's handoff in real herdr panes, in the worker image with no network and no Redis. The claude program is a
stand-in that calls the real hooks, so this proves the panes, the hooks, the closing and the restart, not Claude itself.

Run it in GitHub: gh workflow run proofs.yml --ref BRANCH -f proof=tests-docker
-f tests=tests/integration/quick_handoff/real_panes.py
"""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
IMAGE = os.environ.get("WORKER_IMAGE", "ghcr.io/the-cloud-clockwork/agentihooks-worker:dev")
CHECKOUT = "/home/worker/checkout"
ENVIRONMENT = {
    "PATH": "/home/worker/bin:/opt/venv/bin:/usr/local/bin:/usr/bin:/bin",
    "PYTHONPATH": CHECKOUT,
    "PYTHONDONTWRITEBYTECODE": "",
    "PYTHONPYCACHEPREFIX": "/tmp/bytecode",
    "SHELL": "/bin/bash",
    "TERM": "xterm-256color",
}


def _docker(*arguments: str, stdin: bytes | None = None, check: bool = True) -> str:
    done = subprocess.run(["docker", *arguments], input=stdin, capture_output=True, timeout=400)
    text = done.stdout.decode(errors="replace")
    assert done.returncode == 0 or not check, f"docker {arguments[0]}: {text}{done.stderr.decode(errors='replace')}"
    return text


def test_a_handoff_starts_the_successor_in_its_real_pane_without_redis() -> None:
    parts = ("hooks", "scripts", "profiles", "tests/integration/quick_handoff")
    archive = ["git", "-C", str(ROOT), "archive", "--prefix=checkout/", "HEAD", *parts]
    checkout = subprocess.run(archive, capture_output=True, check=True).stdout
    variables = [part for name, value in ENVIRONMENT.items() for part in ("--env", f"{name}={value}")]
    program = ["-g", "--", "python", f"{CHECKOUT}/tests/integration/quick_handoff/computer.py"]
    created = _docker("create", "--network", "none", *variables, "--entrypoint", "/usr/bin/tini", IMAGE, *program)
    container = created.split()[-1]
    try:
        _docker("cp", "-", f"{container}:/home/worker", stdin=checkout)
        output = _docker("start", "--attach", container, check=False)
    finally:
        _docker("rm", "--force", container)
    print(output)
    report = json.loads(output.splitlines()[-1])
    assert "failure" not in report, report["failure"]
    assert report["routes"] == []
    assert "the hourly round could not be installed" in report["up"]["error"]
    assert list(report["successors"]) == ["master", "eng-1"]
    for successor in report["successors"].values():
        assert successor["old_session_ended"] and successor["new_session_runs"] and successor["handoff_in_opening"]
        assert len(set(successor["panes"])) == 1
