"""Brain reader and writer must default on for the deployment that configures them.

Both defaults used to be derived from evidence that an HTTP deployment never
produces: the reader from `.md` files under `$AGENTIHOOKS_HOME/brain-feed`, the
writer from a bare "false". In an HTTP deployment the feed is served by
brain-api out of the vault and no local feed directory is ever created, so a
machine wired correctly — BRAIN_URL set, token published, profile linked —
resolved both flags false and injected nothing while reporting no error.

The legacy filesystem default is kept: a brain-feed directory with content
still enables the reader on its own.
"""

import importlib
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

_BRAIN_KEYS = (
    "BRAIN_URL",
    "BRAIN_ENABLED",
    "BRAIN_WRITER_ENABLED",
    "BRAIN_HTTP_TOKEN",
    "KB_ROUTER_TOKEN",
    "BRAIN_SOURCE_PATH",
    "BRAIN_SOURCE_TYPE",
    "BRAIN_CHANNEL",
    "BRAIN_HTTP_TIMEOUT",
    "BRAIN_PAYLOAD_MAX_BYTES",
)


@pytest.fixture
def brain_env(tmp_path, monkeypatch):
    """A throwaway AGENTIHOOKS_HOME with every brain key cleared."""
    saved = dict(os.environ)
    home = tmp_path / ".agentihooks"
    home.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    for key in _BRAIN_KEYS:
        monkeypatch.delenv(key, raising=False)

    def _load():
        import hooks.config as config

        return importlib.reload(config)

    yield home, _load
    # hooks.config writes .env values into os.environ, which monkeypatch never recorded.
    os.environ.clear()
    os.environ.update(saved)
    monkeypatch.undo()
    import hooks.config as config

    importlib.reload(config)


@pytest.mark.parametrize("preset", [{}, {"BRAIN_CHANNEL": "operator"}], ids=["unset", "set"])
def test_no_brain_setting_outlives_the_fixture(tmp_path, preset):
    root = Path(__file__).resolve().parent.parent
    expected = {key: preset.get(key) for key in _BRAIN_KEYS}
    after = tmp_path / "test_after_brain_defaults.py"
    after.write_text(
        "import os\n\n\n"
        "def test_environment_is_clean():\n"
        f"    assert {{k: os.environ.get(k) for k in {list(_BRAIN_KEYS)!r}}} == {expected!r}\n"
    )
    home = tmp_path / "home"
    home.mkdir()
    dropped = {*_BRAIN_KEYS, "AGENTIHOOKS_HOME", "AGENTIBRAIN_HOME", "PYTEST_ADDOPTS"}
    env = {k: v for k, v in os.environ.items() if k not in dropped} | {"HOME": str(home)} | preset
    leaker = f"{Path(__file__).resolve()}::{test_brain_owned_client_policy_is_loaded_from_agentibrain.__name__}"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:xdist", "-p", "no:cacheprovider"]
        + ["-c", str(root / "pyproject.toml"), "--rootdir", str(root), leaker, str(after)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]


def test_both_off_without_a_brain_url(brain_env):
    _, load = brain_env
    config = load()

    assert config.BRAIN_ENABLED is False
    assert config.BRAIN_WRITER_ENABLED is False


def test_brain_url_turns_reader_and_writer_on(brain_env, monkeypatch):
    _, load = brain_env
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    config = load()

    assert config.BRAIN_ENABLED is True
    assert config.BRAIN_WRITER_ENABLED is True


@pytest.mark.parametrize("flag", ["BRAIN_ENABLED", "BRAIN_WRITER_ENABLED"])
def test_explicit_false_beats_the_url_default(brain_env, monkeypatch, flag):
    _, load = brain_env
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    monkeypatch.setenv(flag, "false")

    assert getattr(load(), flag) is False


def test_legacy_feed_directory_still_enables_the_reader(brain_env):
    home, load = brain_env
    feed = home / "brain-feed"
    feed.mkdir()
    (feed / "hot-arcs.md").write_text("# hot arcs\n")

    config = load()
    assert config.BRAIN_ENABLED is True
    # No URL, so the writer has nowhere to POST and stays off.
    assert config.BRAIN_WRITER_ENABLED is False


def test_reload_agrees_with_boot(brain_env, monkeypatch):
    _, load = brain_env
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    config = load()

    reloaded = config.reload_brain_env(force=True)
    assert reloaded["brain_enabled"] is True
    assert reloaded["brain_writer_enabled"] is True


def test_env_file_url_turns_them_on_too(brain_env, monkeypatch, tmp_path):
    """The token and URL usually arrive as a file, not as shell env."""
    _, load = brain_env
    brain_home = tmp_path / ".agentibrain"
    brain_home.mkdir()
    monkeypatch.setenv("AGENTIBRAIN_HOME", str(brain_home))
    (brain_home / ".env").write_text("BRAIN_URL=http://127.0.0.1:8103\nBRAIN_HTTP_TOKEN=t0ken\n")

    config = load()
    assert config.BRAIN_ENABLED is True
    assert config.BRAIN_WRITER_ENABLED is True


def test_managed_legacy_projection_is_a_temporary_fallback(brain_env, monkeypatch, tmp_path):
    home, load = brain_env
    monkeypatch.setenv("AGENTIBRAIN_HOME", str(tmp_path / "missing-brain-home"))
    (home / "agentibrain.env").write_text(
        "# Managed by `agentibrain install` — legacy compatibility\n"
        "BRAIN_URL=http://127.0.0.1:8103\n"
        "BRAIN_HTTP_TOKEN=t0ken\n"
    )

    assert load().BRAIN_URL == "http://127.0.0.1:8103"


@pytest.mark.feature("brain-settings-handed-on")
def test_brain_owned_client_policy_is_loaded_from_agentibrain(brain_env, monkeypatch, tmp_path):
    hooks_home, load = brain_env
    brain_home = tmp_path / ".agentibrain"
    brain_home.mkdir()
    monkeypatch.setenv("AGENTIBRAIN_HOME", str(brain_home))
    (hooks_home / ".env").write_text("BRAIN_CHANNEL=wrong-owner\n")
    (brain_home / ".env").write_text(
        "BRAIN_SOURCE_TYPE=file\nBRAIN_CHANNEL=memory\nBRAIN_HTTP_TIMEOUT=4\nBRAIN_PAYLOAD_MAX_BYTES=2048\n"
    )

    config = load()

    assert config.BRAIN_SOURCE_TYPE == "file"
    assert config.BRAIN_CHANNEL == "memory"
    assert config.BRAIN_HTTP_TIMEOUT == 4
    assert config.BRAIN_PAYLOAD_MAX_BYTES == 2048


@pytest.mark.feature("brain-settings-handed-on")
def test_a_pace_an_older_brain_file_still_names_is_not_handed_on(
    brain_env: tuple[Path, Callable[[], ModuleType]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, load = brain_env
    monkeypatch.delenv("BRAIN_REFRESH_TOOL_CALLS", raising=False)
    monkeypatch.setenv("AGENTIBRAIN_HOME", str(tmp_path))
    (tmp_path / ".env").write_text("BRAIN_REFRESH_TOOL_CALLS=17\nBRAIN_CHANNEL=memory\n")

    assert load().BRAIN_CHANNEL == "memory"
    assert "BRAIN_REFRESH_TOOL_CALLS" not in os.environ


class _StubSource:
    def fetch(self):
        return []


def _adapter_with_stub_source(monkeypatch):
    import hooks.context.brain_adapter as adapter

    importlib.reload(adapter)
    monkeypatch.setattr(adapter, "_get_source", lambda: _StubSource())
    return adapter


def test_status_warns_when_a_source_resolved_but_the_adapter_is_off(brain_env, monkeypatch):
    """The failure that reads as health: every field correct, nothing injected."""
    _, load = brain_env
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    monkeypatch.setenv("BRAIN_HTTP_TOKEN", "t0ken")
    monkeypatch.setenv("BRAIN_ENABLED", "false")
    load()

    status = _adapter_with_stub_source(monkeypatch).get_status()

    assert status["enabled"] is False
    assert any("BRAIN_ENABLED is false" in w for w in status["warnings"])


def test_status_warns_when_a_url_carries_no_token(brain_env, monkeypatch):
    _, load = brain_env
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    load()

    status = _adapter_with_stub_source(monkeypatch).get_status()

    assert any("401" in w for w in status["warnings"])


def test_status_is_quiet_when_correctly_wired(brain_env, monkeypatch):
    _, load = brain_env
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    monkeypatch.setenv("BRAIN_HTTP_TOKEN", "t0ken")
    load()

    status = _adapter_with_stub_source(monkeypatch).get_status()

    assert status["warnings"] == []


@pytest.mark.feature("connector-tools")
def test_brain_compatibility_reads_connector_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from hooks import config
    from hooks.connectors import host

    settings = Mock(return_value={"BRAIN_ENABLED": True, "BRAIN_CHANNEL": "brain"})
    monkeypatch.setattr(host, "connector_settings", settings, raising=False)
    logged = Mock()
    monkeypatch.setattr(config, "_BRAIN_COMPAT_WARNED", False, raising=False)
    monkeypatch.setattr("hooks.common.log", logged)
    assert "BRAIN_ENABLED" not in vars(config)
    assert config.BRAIN_ENABLED is True
    assert config.BRAIN_CHANNEL == "brain"
    assert settings.call_count == 2
    assert logged.call_count == 1
    with pytest.raises(AttributeError):
        getattr(config, "UNKNOWN_BRAIN_SETTING")


@pytest.mark.feature("connector-tools")
def test_brain_compatibility_reload_delegates_to_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from hooks import config
    from hooks.connectors import host

    reload = Mock(return_value={"reloaded": True})
    monkeypatch.setattr(host, "reload_settings", reload, raising=False)
    assert config.reload_brain_env(force=True) == {"reloaded": True}
    reload.assert_called_once_with(force=True)


class _Without:
    """A connector of a package that is older than the settings reader."""

    every = 0


@pytest.mark.feature("brain-settings-without-connector")
@pytest.mark.parametrize("offered", [{}, {"agentibrain": _Without()}], ids=["not installed", "older"])
def test_a_brain_no_connector_tells_of_is_off_and_nothing_breaks(
    offered: dict[str, object], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from unittest.mock import Mock

    from hooks import config
    from hooks.connectors import brain, discovery, host
    from hooks.context import project_cache

    logged = Mock()
    monkeypatch.setenv("BRAIN_URL", "http://127.0.0.1:8103")
    monkeypatch.setattr(discovery, "installed", lambda: offered)
    monkeypatch.setattr(discovery, "load", offered.__getitem__)
    monkeypatch.setattr(host, "log", logged)

    assert (config.BRAIN_ENABLED, config.BRAIN_WRITER_ENABLED) == (False, False)
    assert (config.BRAIN_URL, config.BRAIN_SOURCE_TYPE) == ("", "none")
    assert config.BRAIN_WRITER_OUTBOX == str(config.AGENTIHOOKS_HOME / "brain-outbox")
    assert brain.brain_id() == project_cache.namespace().brain == "none"
    assert brain.feed_file().is_relative_to(config.AGENTIHOOKS_HOME)
    reloaded = config.reload_brain_env(force=True)
    assert (reloaded["brain_enabled"], reloaded["brain_writer_enabled"]) == (False, False)
    logged.assert_not_called()
    with pytest.raises(AttributeError):
        getattr(config, "BRAIN_NO_SUCH_SETTING")


@pytest.mark.feature("brain-settings-without-connector")
def test_what_a_connector_leaves_unsaid_keeps_its_off_value(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from hooks import config
    from hooks.connectors import discovery

    told = SimpleNamespace(settings=lambda: {"BRAIN_ENABLED": True, "BRAIN_URL": "http://brain"})
    monkeypatch.setattr(discovery, "installed", lambda: {"agentibrain": told})
    monkeypatch.setattr(discovery, "load", lambda name: told)

    assert (config.BRAIN_ENABLED, config.BRAIN_URL) == (True, "http://brain")
    assert (config.BRAIN_WRITER_ENABLED, config.BRAIN_CHANNEL) == (False, "brain")
