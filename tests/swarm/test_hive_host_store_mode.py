import importlib
import os
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import fakeredis
import pytest

from scripts import deps_preflight, skill_links, tool_deps
from scripts.swarm import store
from scripts.swarm_ledger import ledger_link
from scripts.swarm_v2.herdr import operator_setup

HIVE_URL = "redis://hive-member@hive-node:6379/9"
CURRENT_URL = "redis://hive-member@current-node:6379/9"
SWARM_URL = "redis://swarm-node:6379/4"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "agentihooks"
    root.mkdir()
    return root


def saved_hive(home: Path, url: str = HIVE_URL) -> None:
    (home / "hive.env").write_text(
        f"AGENTIHOOKS_HIVE_REDIS_URL={url}\nAGENTIHOOKS_HIVE_ID=joined\nAGENTIHOOKS_HIVE_URL=https://hive.example\n"
    )


@pytest.mark.feature("hive-host-store-mode")
@pytest.mark.parametrize("saved", [False, True])
def test_without_a_saved_hive_address_preserves_local_defaults(home: Path, saved: bool) -> None:
    if saved:
        saved_hive(home, "")
    environ = {"AGENTIHOOKS_HOME": str(home)}
    assert ledger_link.local_mode(environ)
    assert store.redis_url(environ) == store.DEFAULT_URL
    environ["AGENTIHOOKS_SWARM_REDIS_URL"] = SWARM_URL
    assert store.redis_url(environ) == SWARM_URL


@pytest.mark.feature("hive-host-store-mode")
def test_saved_hive_address_selects_distributed_mode_and_redis(home: Path) -> None:
    saved_hive(home)
    environ = {"AGENTIHOOKS_HOME": str(home), "AGENTIHOOKS_SWARM_REDIS_URL": SWARM_URL}
    assert not ledger_link.local_mode(environ)
    assert store.redis_url(environ) == HIVE_URL


@pytest.mark.feature("hive-host-store-mode")
@pytest.mark.parametrize("mode", ["local", "distributed", ""])
def test_explicit_mode_wins_over_saved_hive(home: Path, mode: str) -> None:
    saved_hive(home)
    environ = {
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_DEPLOYMENT": mode,
        "AGENTIHOOKS_SWARM_REDIS_URL": SWARM_URL,
        "LEDGER_URL": "https://ledger.example",
    }
    assert ledger_link.local_mode(environ) is (mode == "local")
    assert store.redis_url(environ) == (SWARM_URL if mode == "local" else HIVE_URL)


@pytest.mark.feature("hive-host-store-mode")
@pytest.mark.parametrize("extra", [{"LEDGER_URL": "https://ledger.example"}, {"AGENTIHOOKS_DEPLOYMENT": "distributed"}])
def test_distributed_mode_without_saved_hive_keeps_swarm_redis(home: Path, extra: dict[str, str]) -> None:
    environ = {"AGENTIHOOKS_HOME": str(home), "AGENTIHOOKS_SWARM_REDIS_URL": SWARM_URL, **extra}
    assert not ledger_link.local_mode(environ)
    assert store.redis_url(environ) == SWARM_URL


@pytest.mark.feature("hive-host-store-mode")
def test_current_hive_address_remains_ahead_of_saved_address(home: Path) -> None:
    saved_hive(home)
    environ = {"AGENTIHOOKS_HOME": str(home), "AGENTIHOOKS_HIVE_REDIS_URL": CURRENT_URL}
    assert store.redis_url(environ) == CURRENT_URL


@pytest.mark.feature("hive-host-store-mode")
def test_client_adopts_saved_membership_when_current_address_is_missing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_hive(home)
    environ = {"AGENTIHOOKS_HOME": str(home)}
    pinged = Mock(return_value=object())
    monkeypatch.setattr(store, "_pinged", pinged)
    assert store.redis_client(environ) is pinged.return_value
    assert pinged.call_args.args[1] == HIVE_URL
    assert environ["AGENTIHOOKS_HIVE_ID"] == "joined"
    assert environ["AGENTIHOOKS_HIVE_REDIS_URL"] == HIVE_URL


@pytest.fixture
def login_shell(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Mock]:
    importlib.import_module("hooks.config")
    saved_hive(home)
    with patch.dict(os.environ):
        for name in (
            "AGENTIHOOKS_DEPLOYMENT",
            "LEDGER_URL",
            "AGENTIHOOKS_HIVE_REDIS_URL",
            "AGENTIHOOKS_HIVE_ID",
            "AGENTIHOOKS_SWARM_REDIS_URL",
        ):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
        monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
        monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_STATE_BACKEND", "redis")
        pinged = Mock(return_value=fakeredis.FakeRedis(decode_responses=True))
        monkeypatch.setattr(store, "_pinged", pinged)
        monkeypatch.setattr(operator_setup, "scheduled", Mock(return_value=True))
        monkeypatch.setattr(operator_setup, "_unit_dir", lambda: home / "units")
        yield pinged


@pytest.mark.feature("hive-host-store-mode")
def test_swarm_terminal_check_from_plain_login_uses_hive_redis(home: Path, login_shell: Mock) -> None:
    assert operator_setup.main(["install", "--check"], home=home) == 0
    assert login_shell.call_args.args[1] == HIVE_URL
    assert os.environ["AGENTIHOOKS_HIVE_ID"] == "joined"


@pytest.mark.feature("hive-host-store-mode")
def test_deps_check_reaches_hive_redis_through_terminal_check(
    home: Path, login_shell: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script = textwrap.dedent("""
        import os
        from pathlib import Path

        assert "AGENTIHOOKS_DEPLOYMENT" not in os.environ
        assert "LEDGER_URL" not in os.environ
        assert "AGENTIHOOKS_HIVE_REDIS_URL" not in os.environ

        import fakeredis
        from scripts.swarm import store
        from scripts.swarm_v2.herdr import operator_setup

        root = Path(os.environ["AGENTIHOOKS_HOME"])

        def pinged(module: object, url: str) -> fakeredis.FakeRedis:
            assert url == "redis://hive-member@hive-node:6379/9"
            return fakeredis.FakeRedis(decode_responses=True)

        store._pinged = pinged
        operator_setup.scheduled = lambda *args: True
        operator_setup._unit_dir = lambda: root / "units"
        assert operator_setup.main(["install", "--check"], home=root) == 0
        assert os.environ["AGENTIHOOKS_HIVE_ID"] == "joined"
    """)
    dep = deps_preflight.Dep(id="swarm-terminal", kind="system", check=(sys.executable, "-c", script))
    monkeypatch.setattr(deps_preflight, "declared", lambda: [dep])
    monkeypatch.setattr(skill_links, "dangling", lambda: [])
    monkeypatch.setattr(tool_deps, "missing_here", lambda: [])
    assert deps_preflight.main(["check"]) == 0
    assert "deps: all satisfied" in capsys.readouterr().out
    login_shell.assert_not_called()
