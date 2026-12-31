"""The brain package beside agentihooks: one lock names it, and the images and the test environment install that one."""

from __future__ import annotations

import json
import re
from importlib.metadata import distribution
from pathlib import Path

import pytest

from hooks.connectors import discovery

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
LOCK = "scripts/packaging/brain.lock"
ARCHIVE = "https://github.com/the-cloud-clockwork/agentibrain-kernel/archive"
PINNED = re.compile(rf"agentibrain @ ({re.escape(ARCHIVE)}/[0-9a-f]{{40}}\.tar\.gz) --hash=sha256:[0-9a-f]{{64}}\n")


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
def test_the_test_environment_runs_the_brain_the_lock_names() -> None:
    origin = json.loads(distribution("agentibrain").read_text("direct_url.json") or "{}")
    assert origin["url"] == _address()
    assert {"agentibrain", "brain"} <= set(discovery.installed())
