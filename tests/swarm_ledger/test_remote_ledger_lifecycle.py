import io
import json
import os
import urllib.error
from unittest.mock import patch

import pytest

from scripts.swarm import lease
from scripts.swarm.ledger_client import LedgerClient, LedgerRefused, LedgerUnreachable
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import api_service
from scripts.swarm_ledger.api import admin
from scripts.swarm_ledger.api.errors import APIError
from scripts.swarm_ledger.repository import bin_storage
from tests.swarm_ledger.test_ledger_authority import MASTER, SLUG, WORKER, core, send, server
from tests.swarm_ledger.test_ledger_authority import cli_ledger as ledger
from tests.swarm_ledger.test_ledger_authority import live as authority_live
from tests.swarm_ledger.test_remote_ledger_client import CREDENTIAL
from tests.swarm_ledger.test_remote_ledger_client import hive as remote_hive

hive = remote_hive
live = authority_live


@pytest.mark.parametrize("mode", ["compose", "distributed"])
def test_the_active_check_of_a_client_is_set_and_read_on_the_server(live: dict[str, str], mode: str) -> None:
    bin_storage.restore(SLUG)
    with (
        patch.dict(os.environ, {"AGENTIHOOKS_DEPLOYMENT": mode}),
        patch.object(ledger, "credentials", return_value={"X-Ledger-Token": live["admin"]}),
    ):
        client = LedgerClient()
        client.set_active(SLUG, True)
        assert (client.active(SLUG), SLUG in bin_storage.marks().active) == (True, True)
        client.set_active(SLUG, False)
        assert (client.active(SLUG), SLUG in bin_storage.marks().active) == (False, False)


@pytest.mark.parametrize("mode", ["compose", "distributed"])
def test_remote_reopen_restores_on_the_server(live, mode):
    original = bin_storage.restore
    calls: list[tuple[object, ...]] = []

    def server_restore(*args: object, **kwargs: object) -> bool:
        calls.append(args)
        return original(*args, **kwargs)

    core.sync(SLUG, ops=[{"op": "close", "id": "close-for-remote", "by": "operator"}])
    bin_storage.delete(SLUG)
    with (
        patch.dict(os.environ, {"AGENTIHOOKS_DEPLOYMENT": mode}),
        patch.object(ledger, "credentials", return_value={"X-Ledger-Token": live["admin"]}),
        patch.object(bin_storage, "restore", server_restore),
    ):
        client = LedgerClient()
        client.reopen(SLUG, "operator")
        assert client.closed(SLUG) is False
        assert client.binned(SLUG) is False
    assert calls == [(SLUG,)]
    assert SLUG not in bin_storage.entries()


@pytest.mark.parametrize("mode", ["compose", "distributed"])
def test_remote_local_storage_calls_name_the_server_route(mode):
    import ledger_bin

    with (
        patch.dict(os.environ, {"AGENTIHOOKS_DEPLOYMENT": mode}),
        patch.object(bin_storage, "_transaction", side_effect=AssertionError("client opened storage")),
        pytest.raises(SystemExit, match=f"/api/v1/ledgers/{SLUG}/lifecycle/actions"),
    ):
        ledger_bin.restore(SLUG)


def test_remote_lifecycle_refusals_use_swarm_errors(live):
    with (
        patch.dict(
            os.environ,
            {
                "AGENTIHOOKS_DEPLOYMENT": "compose",
                "AGENTIHOOKS_SWARM": "rig-grade-swarm",
                "AGENTIHOOKS_AGENT_NAME": WORKER,
            },
        ),
        pytest.raises(LedgerRefused, match="403"),
    ):
        LedgerClient().set_active(SLUG, True)


def test_displaced_controller_cannot_set_the_active_check(live):
    bin_storage.restore(SLUG)
    token = lease.EPOCH.set(7)
    try:
        with (
            patch.dict(os.environ, {"AGENTIHOOKS_DEPLOYMENT": "compose"}),
            patch.object(ledger, "credentials", return_value={"X-Ledger-Token": live["admin"]}),
            patch.object(server.authority, "fence", side_effect=SwarmError("stale controller")),
            pytest.raises(LedgerRefused, match="stale controller"),
        ):
            LedgerClient().set_active(SLUG, True)
    finally:
        lease.EPOCH.reset(token)
    assert SLUG not in bin_storage.marks().active


@pytest.mark.parametrize("mode", ["compose", "distributed"])
def test_remote_agent_can_reopen_but_cannot_set_the_active_check(live, hive, mode):
    core.sync(SLUG, ops=[{"op": "join", "id": f"join-remote-{mode}", "by": WORKER}])
    bin_storage.delete(SLUG)
    with patch.dict(
        os.environ,
        {
            "AGENTIHOOKS_DEPLOYMENT": mode,
            "AGENTIHOOKS_SWARM": SLUG,
            "AGENTIHOOKS_AGENT_NAME": WORKER,
            "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": CREDENTIAL,
        },
    ):
        os.environ.pop("AGENTIHOOKS_LEDGER_AGENT_TOKEN", None)
        client = LedgerClient()
        client.reopen(SLUG, WORKER)
        assert client.binned(SLUG) is False
        with pytest.raises(LedgerRefused, match="403"):
            client.set_active(SLUG, True)
        assert client.active(SLUG) is False


@pytest.mark.parametrize("status", [None, 400, 500])
def test_remote_lifecycle_outages_use_swarm_errors(live, status):
    from scripts.tick.adapters import database_ledger

    failure = (
        OSError("offline")
        if status is None
        else urllib.error.HTTPError("", status, "outage", {}, io.BytesIO(b"outage"))
    )
    with (
        patch.dict(os.environ, {"AGENTIHOOKS_DEPLOYMENT": "compose"}),
        patch.object(database_ledger, "request", side_effect=failure),
        pytest.raises(SwarmError) as caught,
    ):
        LedgerClient().set_active(SLUG, True)
    assert type(caught.value) is {None: LedgerUnreachable, 400: LedgerRefused, 500: SwarmError}[status]
    expected = "offline" if status is None else f"server refused: {status} outage"
    assert str(caught.value) == f"ledger {SLUG}: {expected}"


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        1,
        "bin_closed",
        {},
        {"action": "delete"},
        {"action": "bin_closed"},
        {"action": "bin_closed", "closed_at": 0},
        {"action": "bin_closed", "closed_at": True},
        {"action": "restore", "closed_at": 1},
        {"action": "binned", "controller_epoch": "7"},
        {"action": "bin_closed", "closed_at": 1, "extra": True},
        {"action": "bin_closed", "closed_at": "1"},
        {"action": "bin_closed", "closed_at": 1, "controller_epoch": "1"},
        {"action": "bin_closed", "closed_at": 1, "controller_epoch": 0},
        {"action": "restore", "controller_epoch": 0},
        {"action": "bin_closed", "closed_at": 1, "controller_epoch": True},
        {"action": "binned", "controller_epoch": True},
    ],
)
def test_lifecycle_schema_refusals_leave_storage_unchanged(live, payload):
    before = bin_storage.entries()
    with pytest.raises(APIError) as caught:
        admin.lifecycle(api_service.services(), "", SLUG, payload)
    assert caught.value.status == 400
    status, _, _ = send(
        live,
        "POST",
        f"/api/v1/ledgers/{SLUG}/lifecycle/actions",
        json.dumps(payload).encode(),
        **{"X-Ledger-Token": live["admin"], "Content-Type": "application/json"},
    )
    assert status == 400
    assert bin_storage.entries() == before


def test_lifecycle_action_results_and_authority(live):
    bin_storage.restore(SLUG)
    payload = {"action": "bin_closed", "closed_at": core.now_ms() + 1}
    services = api_service.services()
    assert admin.lifecycle(services, "", SLUG, payload) == {"data": False}
    assert admin.lifecycle(services, "", SLUG, {"action": "binned"}) == {"data": False}
    for leave in (bin_storage.delete, bin_storage.archive):
        leave(SLUG)
        assert admin.lifecycle(services, WORKER, SLUG, {"action": "binned"}) == {"data": True}
        assert admin.lifecycle(services, WORKER, SLUG, {"action": "restore"}) == {"data": True}
        assert admin.lifecycle(services, "", SLUG, {"action": "restore"}) == {"data": False}
        assert admin.lifecycle(services, "", SLUG, {"action": "binned"}) == {"data": False}
    with pytest.raises(APIError) as caught:
        admin.lifecycle(api_service.services(), WORKER, SLUG, payload)
    assert caught.value.status == 403
    assert caught.value.envelope() == {
        "error": {
            "code": "forbidden",
            "message": "Conditional binning needs the operator or controller credential",
        },
    }


@pytest.mark.feature("ledger-active-check-authority")
def test_only_the_operator_and_a_master_set_the_active_check(live: dict[str, str]) -> None:
    services = api_service.services()
    for principal in ("", MASTER):
        assert admin.lifecycle(services, principal, SLUG, {"action": "activate"}) == {"data": True}
        assert SLUG in bin_storage.marks().active
        assert admin.lifecycle(services, principal, SLUG, {"action": "deactivate"}) == {"data": False}
        assert SLUG not in bin_storage.marks().active
    for lane in ("engineer", "ci", "planner", "dispatcher", "slave"):
        with pytest.raises(APIError) as caught:
            admin.lifecycle(services, f"{lane}@323133-0009", SLUG, {"action": "activate"})
        assert (caught.value.status, caught.value.code) == (403, "forbidden")
    assert SLUG not in bin_storage.marks().active


@pytest.mark.parametrize("action", ["bin_closed", "restore", "binned"])
def test_lifecycle_controller_epoch_is_checked_before_storage(live, action):
    payload = {"action": action, "controller_epoch": 1}
    if action == "bin_closed":
        payload["closed_at"] = 1
    with patch.object(server.authority, "fence") as fence:
        admin.lifecycle(api_service.services(), "", SLUG, payload)
    fence.assert_called_once_with(SLUG, 1)
    with (
        patch.object(server.authority, "fence", side_effect=SwarmError("stale controller")),
        patch.object(bin_storage, "_transaction", side_effect=AssertionError("stale controller reached storage")),
        pytest.raises(APIError) as caught,
    ):
        admin.lifecycle(api_service.services(), "", SLUG, payload)
    assert caught.value.status == 409
    assert caught.value.envelope() == {"error": {"code": "stale_controller", "message": "stale controller"}}
