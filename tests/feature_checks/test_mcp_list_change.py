import asyncio
import signal
import socket
import subprocess
import threading
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.feature("mcp-layer-lifespan"), pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-layer-lifespan")
def test_the_list_change_check_is_registered_and_holds() -> None:
    from scripts.feature_checks import mcp_list_change

    assert fresh_proof.CHECKS["mcp-list-change-told"] is mcp_list_change.read
    assert mcp_list_change.read() is True


@pytest.mark.feature("mcp-layer-lifespan")
def test_the_list_change_check_refuses_missing_notifications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import mcp_list_change
    from scripts.mcp_serving import lifespan

    monkeypatch.setattr(lifespan, "NOTIFICATIONS", ())
    assert mcp_list_change.probe(tmp_path) is False


@pytest.mark.feature("mcp-layer-lifespan")
def test_the_list_change_check_refuses_a_server_that_never_answers_and_leaves_no_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_list_change

    piped = mcp_list_change.owned_exec.piped
    started: list[subprocess.Popen[str]] = []

    def recorded(command: list[str], **options: Any) -> subprocess.Popen[str]:
        started.append(piped(command, **options))
        return started[-1]

    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"http://127.0.0.1:{silent.getsockname()[1]}/mcp"
        monkeypatch.setattr(mcp_list_change, "_served", lambda _server: nullcontext(url))
        monkeypatch.setattr(mcp_list_change.owned_exec, "piped", recorded)
        monkeypatch.setattr(mcp_list_change, "TOLD_SECONDS", 0.2)
        assert mcp_list_change.probe(tmp_path) is False

    assert [client.returncode for client in started] == [-signal.SIGKILL] * 2


@pytest.mark.feature("mcp-list-change-once-without-sessions")
def test_the_list_change_check_refuses_a_server_that_tells_a_client_with_every_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_list_change
    from scripts.mcp_serving import lifespan

    async def another() -> str:
        return uuid4().hex

    monkeypatch.setattr(lifespan, "calling_client", another)
    assert mcp_list_change.probe(tmp_path) is False


@pytest.mark.feature("mcp-layer-lifespan")
@pytest.mark.parametrize("leaving", [None, RuntimeError, asyncio.CancelledError])
async def test_the_client_of_the_list_change_check_is_ended_and_waited_for_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leaving: type[BaseException] | None
) -> None:
    from scripts.feature_checks import mcp_list_change

    piped = mcp_list_change.owned_exec.piped
    started: list[subprocess.Popen[str]] = []
    waited_on: list[int] = []

    def silent(_command: list[str], **options: Any) -> subprocess.Popen[str]:
        process = piped(["sleep", "60"], **options)
        communicate = process.communicate

        def waited() -> tuple[str, str]:
            waited_on.append(threading.get_ident())
            return communicate()

        monkeypatch.setattr(process, "communicate", waited)
        started.append(process)
        return process

    monkeypatch.setattr(mcp_list_change.owned_exec, "piped", silent)
    alive = asyncio.Event()

    async def opened() -> None:
        async with mcp_list_change._opened("http://127.0.0.1:9/mcp", tmp_path, "legacy") as ask:
            assert started[0].poll() is None
            alive.set()
            if leaving is asyncio.CancelledError:
                await ask()
            if leaving is not None:
                raise leaving

    leaves = asyncio.create_task(opened())
    if leaving is asyncio.CancelledError:
        await alive.wait()
        await asyncio.sleep(0)
        leaves.cancel()
    with pytest.raises(leaving) if leaving else nullcontext():
        await leaves

    assert started[0].returncode == -signal.SIGKILL
    assert len(waited_on) == 1
    assert waited_on[0] != threading.get_ident()
