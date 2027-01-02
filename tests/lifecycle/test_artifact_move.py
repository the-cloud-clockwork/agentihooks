from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import cli_delegates
from scripts.lifecycle import artifact_library as library

pytestmark = [pytest.mark.feature("durable-html-pages"), pytest.mark.xdist_group("mcp-sdk")]


@pytest.fixture
def workbench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ANTON_ARTIFACTS_INTERNAL_URL", library.INTERNAL)
    monkeypatch.setenv("ANTON_ARTIFACTS_SIGNER", "workbench")
    monkeypatch.setenv("ANTON_ARTIFACTS_SSH_KEY", "~/publisher")
    monkeypatch.setenv("AGENTIHOOKS_ARTIFACTS_ADDRESS", "192.0.2.10")
    (tmp_path / "publisher").touch(mode=0o600)
    request = Mock(return_value=b'{"slug":"demo","container":"studio","url":"https://example.org/a/demo"}')
    monkeypatch.setattr(library, "request", request)
    return request


@pytest.mark.feature("durable-html-pages")
def test_only_the_local_move_is_exposed(tmp_path: Path, workbench: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp import Client

    from scripts.lifecycle import artifact_move

    assert cli_delegates.delegated_cli(["mcp", "artifact-move"]) is artifact_move.main
    assert library.configured()
    assert library.key_path() == tmp_path / "publisher"
    data = {"slug": "demo", "from_container": "inputs", "to_container": "studio"}

    async def verify() -> None:
        async with Client(artifact_move.build_server()) as client:
            tools = await client.list_tools()
            assert [t.name for t in tools] == ["move_artifact"]
            annotations = tools[0].annotations
            assert annotations is not None and annotations.read_only_hint is False
            schema = tools[0].input_schema
            assert set(schema["properties"]) == set(schema["required"]) == set(data)
            assert schema["additionalProperties"] is False
            result = await client.call_tool("move_artifact", data)
            assert result.structured_content is not None
            assert result.structured_content["container"] == "studio"
            for name in ("delete_artifact", "rename_artifact", "search_artifacts", "upload", "tools/call"):
                assert (await client.call_tool(name, data, raise_on_error=False)).is_error
            for extra in (
                {"slug": "../bad"},
                {"from_container": ""},
                {"to_container": "https://bad"},
                {"name": "rename"},
            ):
                assert (await client.call_tool("move_artifact", {**data, **extra}, raise_on_error=False)).is_error
            monkeypatch.setenv("ANTON_ARTIFACTS_SIGNER", "agent")
            assert (await client.call_tool("move_artifact", data, raise_on_error=False)).is_error

    asyncio.run(verify())
    workbench.assert_called_once()
    assert workbench.call_args.args[:2] == ("POST", "/move")
    assert json.loads(workbench.call_args.args[2]) == data


@pytest.mark.feature("durable-html-pages")
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ANTON_ARTIFACTS_INTERNAL_URL", "http://127.0.0.1:8123"),
        ("ANTON_ARTIFACTS_INTERNAL_URL", "https://example.org"),
        ("ANTON_ARTIFACTS_SSH_KEY", "~/absent"),
        ("ANTON_ARTIFACTS_SIGNER", "fleet"),
        ("ANTON_ARTIFACTS_SIGNER", ""),
        ("AGENTIHOOKS_ARTIFACTS_ADDRESS", ""),
    ],
)
def test_unprovisioned_clients_cannot_move(
    workbench: Mock, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    from fastmcp import Client

    from scripts.lifecycle import artifact_move

    monkeypatch.setenv(name, value)

    async def verify() -> None:
        async with Client(artifact_move.build_server()) as client:
            assert not await client.list_tools()
            assert (await client.call_tool("move_artifact", {}, raise_on_error=False)).is_error

    asyncio.run(verify())
    if name == "ANTON_ARTIFACTS_SSH_KEY":
        assert not library.configured()
        local = {"url": "http://127.0.0.1:8767/demo"}
        assert library.save_remote(local) is local
    workbench.assert_not_called()


def test_workbench_requires_an_owner_only_regular_file(tmp_path: Path, workbench: Mock) -> None:
    key = tmp_path / "publisher"
    key.chmod(0o644)
    assert not library.configured()
    key.chmod(0o600)
    key.rename(tmp_path / "other")
    key.symlink_to(tmp_path / "other")
    assert not library.configured()
    workbench.assert_not_called()
