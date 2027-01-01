from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from scripts import owned_exec, owned_launches

pytestmark = pytest.mark.xdist_group("mcp-sdk")


@pytest.mark.parametrize("project", [False, True])
@pytest.mark.feature("owned-resource-provenance")
def test_serena_sdk_transport_reserves_the_exact_owner_and_wraps_the_original_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project: bool
) -> None:
    from hooks.serena_router.pool import BackendConfig

    home = tmp_path / "registry"
    root = tmp_path / "project" if project else None
    if root is not None:
        root.mkdir()
    monkeypatch.setattr(owned_launches, "state_home", lambda value=None: home if value is None else value)
    config = BackendConfig(("provider", "--stdio"), env={"SERENA_TEST_SETTING": "retained"})
    transport = config.transport(root)
    records = owned_launches.read_records(home)
    assert len(records) == 1
    record = records[0]
    assert record["kind"] == "serena-server" and record["identity"] is None
    expected = owned_launches.identity(os.getpid(), Path("/proc"))
    assert record["owner"] == expected
    assert transport.command == sys.executable
    assert transport.args == ["-m", "scripts.owned_exec", "--", "provider", "--stdio"] + (
        ["--project", str(root)] if root else []
    )
    assert transport.env is not None
    assert transport.env["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
    assert transport.env["SERENA_TEST_SETTING"] == "retained"
    assert transport.cwd == str(Path(owned_exec.__file__).resolve().parent.parent)
    assert transport.keep_alive is False
