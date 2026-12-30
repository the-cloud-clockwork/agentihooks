"""The fresh session check that the ledger page's swarm config names the model a Claude master launches on."""

from typing import Any

import pytest

from scripts.feature_checks import panel_master_model
from scripts.swarm import commands, fresh_proof, model_pick

CHECK = "panel-master-model"


@pytest.mark.feature("panel-master-model-fresh-check")
def test_the_check_is_registered_and_holds_on_this_code() -> None:
    assert fresh_proof.CHECKS[CHECK] is panel_master_model.shown
    assert panel_master_model.shown() is True


@pytest.mark.feature("panel-master-model-fresh-check")
@pytest.mark.parametrize("fault", ["no field", "as last published", "the workers' model", "another harness's model"])
def test_the_check_fails_once_the_page_loses_or_misreads_the_master_model(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    live, effective = commands.live_config, model_pick.master_model

    def without(status: dict[str, Any], config: Any) -> dict[str, Any]:
        return {key: value for key, value in live(status, config).items() if key != "master_model"}

    def stale(status: dict[str, Any], config: Any) -> dict[str, Any]:
        published = type(config)(**status["config"])
        return {**live(status, config), "master_model": effective(published, "claude")}

    if fault == "no field":
        monkeypatch.setattr(commands, "live_config", without)
    if fault == "as last published":
        monkeypatch.setattr(commands, "live_config", stale)
    if fault == "the workers' model":
        monkeypatch.setattr(model_pick, "master_model", lambda config, _harness: config.claude_model)
    if fault == "another harness's model":
        monkeypatch.setattr(model_pick, "suited", lambda _harness, model, _fallback: model)
    assert panel_master_model.shown() is False
