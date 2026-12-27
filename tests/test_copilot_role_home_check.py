from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("copilot-role-home")
def test_the_registered_check_reads_a_rendered_role_in_a_new_process() -> None:
    assert "copilot-role-home" in fresh_proof.CHECKS
    check = import_module("scripts.feature_checks.copilot_role_home")
    assert fresh_proof.CHECKS["copilot-role-home"] is check.read
    assert check.read() is True


@pytest.mark.feature("copilot-role-home")
@pytest.mark.parametrize("broken", ["none", "header", "caller", "content", "unnamed"])
def test_the_check_requires_the_rendered_home_identity_and_its_content(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    from hooks.mcp import _library, _session
    from scripts.feature_checks import copilot_role_home
    from scripts.profiles import render

    folder = Path.home()
    monkeypatch.setenv("AGENTIHOOKS_BUNDLE_PATH", str(folder / "bundle"))
    if broken == "header":
        original = render._copilot_config

        def missing(*args: Any, **kwargs: Any) -> dict[str, Any]:
            config = original(*args, **kwargs)
            config["mcpServers"]["agentihooks"]["headers"].pop(_session.header(_library.OWN_HOME["copilot"]), None)
            return config

        monkeypatch.setattr(render, "_copilot_config", missing)
    elif broken == "caller":
        monkeypatch.setattr(_library, "caller_root", lambda: folder / ".copilot")
    elif broken in ("content", "unnamed"):

        async def changed(_server: Any, headers: dict[str, str]) -> dict[str, str]:
            if broken == "unnamed":
                return copilot_role_home.DOCS
            if _session.header(_library.OWN_HOME["copilot"]) in headers:
                return dict.fromkeys(copilot_role_home.DOCS, "another home's content")
            return {}

        monkeypatch.setattr(copilot_role_home, "_answers", changed)

    assert copilot_role_home.played(folder) is (broken == "none")


@pytest.mark.feature("copilot-role-home")
def test_the_check_refuses_another_home_before_writing(tmp_path: Path) -> None:
    from scripts.feature_checks import copilot_role_home

    folder = tmp_path / "elsewhere"

    assert copilot_role_home.played(folder) is False
    assert not folder.exists()
