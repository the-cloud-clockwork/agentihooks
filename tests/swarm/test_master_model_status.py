"""Swarm status names the model every Claude master launches on."""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import commands
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.swarm import test_cli

env = test_cli.env
pytestmark = pytest.mark.unit


@pytest.mark.feature("master-model-setting")
def test_status_names_the_effective_master_model(
    env: tuple[RedisStore, Any, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    test_cli.run("sw", "create", "--repo", "/repo")
    capsys.readouterr()
    test_cli.run("sw", "status")
    assert "  master model fable  repo /repo" in capsys.readouterr().out
    with patch("scripts.swarm.model_catalog.catalog", return_value={"claude": [{"model": "sonnet"}], "codex": []}):
        assert test_cli.run("sw", "set", "master-model=sonnet") == 0
    capsys.readouterr()
    test_cli.run("sw", "status")
    assert "  master model sonnet  repo /repo" in capsys.readouterr().out


@pytest.mark.feature("master-model-setting")
@pytest.mark.parametrize(
    ("stored", "shown"), [("auto", "fable"), ("", "fable"), ("sonnet", "sonnet"), ("gpt-6-sol", "fable")]
)
def test_the_config_of_the_page_carries_the_master_model_as_stored_now(stored: str, shown: str) -> None:
    published = SwarmConfig("sw", "/repo", 1, 1, claude_model="opus")
    config = replace(published, lanes={"master": {"agent": "auto", "model": stored, "effort": "auto"}})
    view = commands.live_config({"config": published.__dict__}, config)
    assert (view["master_model"], view["claude_model"]) == (shown, "opus")
