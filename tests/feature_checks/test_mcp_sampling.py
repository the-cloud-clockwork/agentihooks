from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-doctrine-brief")
def test_registered_sampling_check_passes() -> None:
    from scripts.feature_checks import mcp_sampling
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["mcp-sampling"] is mcp_sampling.read
    assert mcp_sampling.read() is True


@pytest.mark.feature("mcp-doctrine-brief")
@pytest.mark.parametrize("where", ["hook", "worker"])
def test_sampling_check_refuses_an_optional_kit_import(
    where: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_sampling

    if where == "hook":
        (tmp_path / "sampling_plant.py").write_text("import mcp\n")
        planted = f"import hooks\nhooks.__path__.insert(0, {str(tmp_path)!r})\n"
    else:
        (tmp_path / "start.py").write_text("import fastmcp\n")
        planted = f"import scripts.swarm_v2.worker\nscripts.swarm_v2.worker.__path__.insert(0, {str(tmp_path)!r})\n"
    monkeypatch.setattr(
        mcp_sampling, "IMPORTS", mcp_sampling.IMPORTS.replace("import hooks\n", planted + "import hooks\n")
    )
    assert mcp_sampling.probe() is False


@pytest.mark.feature("mcp-doctrine-brief")
def test_sampling_check_refuses_an_enabled_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import mcp_sampling
    from scripts.mcp_serving import sampler

    monkeypatch.setattr(sampler, "configured", lambda _settings: sampler.CallerSampler())
    assert mcp_sampling.probe() is False


@pytest.mark.feature("mcp-doctrine-brief")
def test_sampling_check_refuses_a_default_brief(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.mcp import disclosure
    from scripts.feature_checks import mcp_sampling

    original = disclosure.register

    def enabled(server: Any) -> None:
        original(server)

        @server.resource("doctrine://brief{?q}", name="doctrine-brief")
        def brief(q: str = "") -> str:
            return "enabled"

    monkeypatch.setattr(disclosure, "register", enabled)
    assert mcp_sampling.probe() is False
