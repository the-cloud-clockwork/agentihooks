"""The fresh session check of the timed init answers no once the init starts with a session variable again."""

import os
import subprocess
from pathlib import Path

import pytest

from hooks.lifecycle import reinstall
from scripts.feature_checks import timed_init_env
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("fleet-reinstall-sweep")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["timed-init-env"] is timed_init_env.unset
    assert timed_init_env.unset() is True


@pytest.mark.feature("fleet-reinstall-sweep")
def test_the_check_fails_once_the_two_variables_are_only_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    def removed(python: str, cwd: Path) -> bool:
        env = {key: value for key, value in os.environ.items() if key not in reinstall.BLANKED_ENV}
        return subprocess.run([python, "-m", "scripts.install", "init"], cwd=cwd, env=env).returncode == 0

    monkeypatch.setattr(reinstall, "run_init", removed)
    assert timed_init_env.unset() is False
