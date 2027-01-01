from __future__ import annotations

import errno
import importlib.util
import shlex
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from scripts import herdr_host, owned_home, owned_launches


def fixture_services() -> ModuleType:
    path = Path(__file__).with_name("workstation_failover") / "services.py"
    spec = importlib.util.spec_from_file_location("owned_failover_services", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.feature("owned-resource-provenance")
def test_read_only_failover_fixture_keeps_actual_herdr_launch_records_in_its_writable_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dockerfile = Path(__file__).with_name("workstation_failover") / "Dockerfile"
    configured = {}
    for line in dockerfile.read_text().splitlines():
        if line.startswith("ENV "):
            for binding in shlex.split(line[4:]):
                key, separator, value = binding.partition("=")
                if separator:
                    configured[key] = value
    container = tmp_path / "container"
    account = container / "home" / "swarm"
    account.mkdir(parents=True)
    (container / "tmp").mkdir()
    monkeypatch.setattr(owned_home, "account_home", lambda: account)
    selected = configured.get("AGENTIHOOKS_OWNED_REGISTRY_HOME")
    if selected:
        path = Path(selected)
        assert path.is_absolute() and path.is_relative_to("/tmp") and not path.is_relative_to("/tmp/herdr")
        monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(container / path.relative_to("/")))
    else:
        monkeypatch.delenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", raising=False)
    atomic = owned_launches.atomic

    def protected_write(path: Path, value: dict[str, Any]) -> None:
        if not path.is_relative_to(container / "tmp"):
            raise OSError(errno.EROFS, "Read-only file system", str(path))
        atomic(path, value)

    monkeypatch.setattr(owned_launches, "atomic", protected_write)
    module = fixture_services()
    monkeypatch.setattr(module, "Path", lambda path: container / Path(path).relative_to("/"))
    response = MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = b"healthy"
    monkeypatch.setattr(module.urllib.request, "urlopen", Mock(return_value=response))

    async def bus() -> dict[str, str]:
        return {"endpoint": "isolated", "receipt": "observed"}

    monkeypatch.setattr(module, "bus", bus)
    started = False
    captured = []
    monkeypatch.setattr(herdr_host, "server_running", lambda env: started)
    monkeypatch.setattr(herdr_host, "binary", lambda: "/usr/bin/herdr")

    def spawn(argv: Sequence[str], **kwargs: Any) -> MagicMock:
        nonlocal started
        [record] = owned_launches.read_records(owned_launches.state_home())
        assert record["kind"] == "operator-session" and record["protected"] is True
        assert record["identity"] is None
        assert kwargs["env"]["AGENTIHOOKS_OWNED_HOME"] == str(owned_launches.state_home())
        assert kwargs["env"]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        captured.append(record)
        started = True
        return MagicMock(pid=99999999)

    monkeypatch.setattr(herdr_host.subprocess, "Popen", spawn)
    result = module.services()
    assert started and len(captured) == 1
    assert result["bus"] == {"endpoint": "isolated", "receipt": "observed"}
    assert owned_launches.state_home().is_relative_to(container / "tmp")
    assert not (account / ".agentihooks").exists()
