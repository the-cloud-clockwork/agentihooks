from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import mcp_daemon
from scripts.feature_checks import mcp_missing_state
from scripts.mcp_serving import abandoned

pytestmark = pytest.mark.wall_clock


@pytest.mark.feature("mcp-missing-state")
def test_a_detached_server_keeps_a_client_then_ends_after_its_own_folder_is_removed() -> None:
    assert mcp_missing_state.holds()


@pytest.mark.feature("mcp-missing-state")
def test_an_unmarked_shared_server_stays_when_its_state_folder_is_removed() -> None:
    assert mcp_missing_state.unmarked()


@pytest.mark.feature("mcp-missing-state")
def test_a_detached_launch_captures_its_own_absolute_state_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_HOME", "state")
    monkeypatch.setenv("AGENTIHOOKS_MCP_DETACHED_STATE", str(tmp_path / "another"))
    with patch.object(mcp_daemon.subprocess, "Popen") as start:
        mcp_daemon._spawn_detached("python", "http", str(tmp_path))
    assert start.call_args.kwargs["env"]["AGENTIHOOKS_MCP_DETACHED_STATE"] == str(tmp_path / "state")


@pytest.mark.feature("mcp-missing-state")
def test_the_fresh_check_detects_a_server_that_keeps_watching_after_folder_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        mcp_missing_state,
        "BOOTSTRAP",
        mcp_missing_state.BOOTSTRAP + "\nwatch._watch = lambda mcp: asyncio.sleep(3600)\n",
    )
    assert mcp_missing_state.holds() is False


@pytest.mark.feature("mcp-missing-state")
def test_a_changed_caller_home_does_not_replace_the_captured_launch_folder() -> None:
    extra = '\nimport os\nos.environ["AGENTIHOOKS_HOME"] = os.path.join(os.environ["HOME"], "another")\n'
    with mcp_missing_state.serving(extra=extra) as (state, _port, server):
        assert state.is_dir()
        assert mcp_missing_state.alive(server)


@pytest.mark.feature("mcp-missing-state")
def test_a_live_folder_needs_no_socket_inspection() -> None:
    with mcp_missing_state.serving() as (_state, _port, server):
        assert mcp_missing_state.alive(server)


@pytest.mark.feature("mcp-missing-state")
def test_uncertain_socket_evidence_keeps_the_server() -> None:
    extra = '\nfrom pathlib import Path\n_original = Path.read_text\nPath.read_text = lambda path, *args, **kwargs: (_ for _ in ()).throw(PermissionError()) if str(path).startswith("/proc/self/net/tcp") else _original(path, *args, **kwargs)\n'
    with mcp_missing_state.serving(extra=extra) as (state, _port, server):
        state.rename(state.with_name("removed"))
        assert mcp_missing_state.alive(server)


@pytest.mark.feature("mcp-missing-state")
@pytest.mark.parametrize("mode", ["0", "false", "no", "off"])
def test_sessionful_http_keeps_the_server_when_connection_absence_cannot_prove_no_client(mode: str) -> None:
    extra = f'\nimport os\nos.environ["MCP_STATELESS_HTTP"] = {mode!r}\n'
    with mcp_missing_state.serving(extra=extra) as (state, _port, server):
        state.rename(state.with_name("removed"))
        assert mcp_missing_state.alive(server)


@pytest.mark.feature("mcp-missing-state")
@pytest.mark.parametrize("table", ["", "header\nbroken", "header\n0: bad 0 0 0 0 0 0 0 0"])
def test_unknown_kernel_connection_rows_keep_the_server(table: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "read_text", lambda *args, **kwargs: table)
    assert abandoned.connected(8765) is None


@pytest.mark.feature("mcp-missing-state")
def test_the_registered_check_uses_the_owned_outer_runner() -> None:
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["mcp-missing-state"] is mcp_missing_state.read
    with patch.object(mcp_missing_state, "run", return_value=True) as run:
        assert mcp_missing_state.read()
    run.assert_called_once_with(mcp_missing_state.__name__, owned=True)
