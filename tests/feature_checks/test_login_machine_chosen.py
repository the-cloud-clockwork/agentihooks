from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts import master_login_browser, master_login_profiles
from scripts.feature_checks import login_machine_chosen
from scripts.routing import login_clock_state
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("login-machine-chosen")
@pytest.mark.parametrize("broken", ["", "folder", "choice", "lease"])
def test_the_registered_check_fails_once_a_part_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    if broken == "folder":
        monkeypatch.setattr(master_login_profiles, "CHROME_FOLDER", "NO_SUCH_SETTING")
    elif broken == "choice":
        monkeypatch.setattr(master_login_browser, "held", lambda account, environ: True)
    elif broken == "lease":
        monkeypatch.setattr(login_clock_state, "alone", nullcontext)
    assert fresh_proof.CHECKS["login-machine-chosen"] is login_machine_chosen.chosen
    assert login_machine_chosen.chosen() is not bool(broken)
    assert not (tmp_path / "ah").exists()
