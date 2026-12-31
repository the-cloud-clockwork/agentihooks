"""The brain package beside agentihooks: one lock names it, and the images and the test environment install that one."""

from __future__ import annotations

import json
import os
import re
import subprocess
from importlib.metadata import distribution
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from hooks import _brain_http, config
from hooks.connectors import discovery

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
LOCK = "scripts/packaging/brain.lock"
ARCHIVE = "https://github.com/the-cloud-clockwork/agentibrain-kernel/archive"
PINNED = re.compile(rf"agentibrain @ ({re.escape(ARCHIVE)}/[0-9a-f]{{40}}\.tar\.gz) --hash=sha256:[0-9a-f]{{64}}\n")

RUN_NO_SUITE = {
    "actions/power-cut-whole/action.yml",
    "actions/power-cut/action.yml",
    "actions/tick-scale/action.yml",
    "jobs/chaos/chaos/action.yml",
    "jobs/chaos/restore/action.yml",
    "jobs/proofs/operations-cpu/action.yml",
    "jobs/proofs/operations-receipts/action.yml",
    "jobs/startup-stages/measure/action.yml",
    "jobs/worker-resources/measure/action.yml",
    "workflows/events-smoke.yml",
    "workflows/hierarchy-cpu.yml",
    "workflows/lab-sandbox.yml",
    "workflows/writer-lock.yml",
}


def _address() -> str:
    pinned = PINNED.fullmatch((ROOT / LOCK).read_text())
    assert pinned
    return pinned[1]


@pytest.mark.feature("brain-package-in-images")
def test_the_lock_names_one_commit_of_the_brain_by_its_checksum() -> None:
    assert _address().startswith(ARCHIVE)


@pytest.mark.feature("brain-package-in-images")
@pytest.mark.parametrize("recipe", ["Dockerfile", "deploy/worker/Dockerfile", "docker/ci-lab/Dockerfile"])
def test_every_image_installs_the_brain_from_the_lock(recipe: str) -> None:
    text = re.sub(r"\\\n\s*", " ", (ROOT / recipe).read_text())
    installs = [step for step in re.split(r"&&|;|\n", text) if LOCK in step]
    assert len(installs) == 1
    assert "--no-deps" in installs[0] and "--require-hashes" in installs[0]


@pytest.mark.feature("brain-package-in-images")
def test_every_job_that_runs_the_suite_installs_the_brain_after_its_own_packages() -> None:
    missing: set[str] = set()
    served: set[str] = set()
    for path in sorted((ROOT / ".github").rglob("*.yml")):
        lines = path.read_text().splitlines()
        for line, following in zip(lines, [*lines[1:], ""], strict=True):
            if "install" in line and ".[dev,all]" in line:
                after = line.partition(".[dev,all]")[2] if "--offline" in line else following
                name = path.relative_to(ROOT / ".github").as_posix()
                (served if ".github/scripts/brain-package.sh" in after else missing).add(name)
    assert missing - {"workflows/test.yml", "workflows/proofs.yml"} == RUN_NO_SUITE
    assert {"workflows/test.yml", "workflows/proofs.yml", "workflows/feature-suite.yml"} <= served
    smoke = (ROOT / ".github/workflows/brain-smoke.yml").read_text()
    assert re.search(r'--python (\S+) .*-e "\.\[all\]"\n +bash \.github/scripts/brain-package\.sh \1\n', smoke)


@pytest.mark.feature("brain-package-in-images")
@pytest.mark.parametrize("job", ["unit", "type-gate-tree"])
@pytest.mark.parametrize("wheelhouse", [0, 1], ids=["offline", "index"])
def test_the_full_gate_installs_the_brain_whichever_way_its_packages_came(
    job: str, wheelhouse: int, tmp_path: Path
) -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"][job]["steps"]
    [install] = [step for step in steps if step.get("name") == "Install dependencies"]
    calls = tmp_path / "calls"
    tools = tmp_path / "tools"
    python = tmp_path / "venv/bin/python"
    for tool, text in {
        tools / "uv": f'echo "$*" >> "{calls}"\n[[ "$*" != *--offline* ]] || exit {wheelhouse}\n',
        python: "exit 0\n",
    }.items():
        tool.parent.mkdir(parents=True)
        tool.write_text(f"#!/usr/bin/env bash\n{text}")
        tool.chmod(0o755)
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "HOME": str(tmp_path), "PYTHON_PATH": "python"}
    env |= {"BAKED_VENV": str(tmp_path / "no-venv"), "pythonLocation": ""}
    subprocess.run(["bash", "-e", "-c", install["run"]], cwd=ROOT, env=env, check=True, capture_output=True)
    assert calls.read_text().splitlines()[-1] == (f"pip install --python {python} --no-deps --require-hashes -r {LOCK}")


@pytest.mark.feature("brain-package-in-images")
def test_the_test_environment_runs_the_brain_the_lock_names() -> None:
    origin = json.loads(distribution("agentibrain").read_text("direct_url.json") or "{}")
    assert origin["url"] == _address()
    assert {"agentibrain", "brain"} <= set(discovery.installed())


@pytest.mark.feature("brain-package-in-images")
def test_the_installed_brain_tells_its_settings_and_sends_its_bearer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    monkeypatch.setenv("BRAIN_HTTP_TOKEN", "fixture")
    answer = MagicMock()
    answer.__enter__.return_value.read.return_value = b'{"ok": true}'
    with patch("agentibrain.connector.source.urlopen", return_value=answer) as opened:
        assert _brain_http.post("/marker", {"type": "lesson"}) == {"ok": True}
    assert (config.BRAIN_ENABLED, config.BRAIN_WRITER_ENABLED, config.BRAIN_HTTP_TOKEN_SET) == (True, True, True)
    assert opened.call_args.args[0].get_header("Authorization") == "Bearer fixture"
