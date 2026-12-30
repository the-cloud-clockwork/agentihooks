import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config
from hooks.connectors import discovery
from hooks.connectors.settings import settings
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("connector-discovery")
def test_project_rules_is_a_package_entry_point() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["entry-points"][discovery.GROUP]["project-rules"] == "hooks.connectors.project_rules:connector"


@pytest.mark.feature("connector-discovery")
def test_project_rules_is_enabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_CONNECTORS", raising=False)
    assert "project-rules" in settings(None)
    assert hasattr(config, "AGENTIHOOKS_CONNECTORS")


@pytest.mark.feature("connector-discovery")
def test_default_selection_reaches_the_shared_server_home(home: Homes, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.mcp import _library

    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "project-rules")
    root = home()
    assert _library._load(root, "now").connectors == frozenset({"project-rules"})
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "off")
    assert _library._load(root, "now").connectors == frozenset()


@pytest.mark.feature("connector-discovery")
def test_discovery_reads_profile_lists_and_environment(tmp_path: Path, install: Install) -> None:
    fake, extra = Fake(), Fake()
    install(fake=fake, extra=extra)
    (tmp_path / "profile.yml").write_text("connectors: [fake]\n")
    assert discovery.discover([("profile", tmp_path)], {"AGENTIHOOKS_CONNECTORS": "extra"}) == {
        "fake": fake,
        "extra": extra,
    }


@pytest.mark.feature("connector-discovery")
def test_unknown_and_broken_connectors_are_skipped_and_logged(
    tmp_path: Path, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Fake()
    install(fake=fake, broken=object())
    (tmp_path / "profile.yml").write_text("connectors: [missing, broken, fake]\n")
    logged = Mock()
    monkeypatch.setattr(discovery, "log", logged)
    assert discovery.discover([("profile", tmp_path)], {"AGENTIHOOKS_CONNECTORS": ""}) == {"fake": fake}
    assert {call.args[1]["connector"] for call in logged.call_args_list} >= {"missing", "broken"}


@pytest.mark.feature("connector-discovery")
@pytest.mark.parametrize("value", ["off", "false", "0"])
def test_global_switch_disables_discovery_and_host_settings(
    value: str, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(fake=Fake())
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", value)
    assert discovery.discover([], {"AGENTIHOOKS_CONNECTORS": value}) == {}
    assert settings(None) == {}
