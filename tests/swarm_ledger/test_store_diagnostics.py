import importlib
import json
import re
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.events.bus import StateEntry
from scripts.events.config import BusConfig
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.api.errors import APIError


@pytest.fixture
def reader() -> Any:
    return importlib.import_module("scripts.swarm_ledger.api.diagnostics")


@pytest.fixture
def connection(reader: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock]:
    state = Mock(get_bounded=Mock(return_value=StateEntry("known", b"null", 7)))
    bus = Mock(swarm_state=Mock(return_value=state), state=Mock(return_value=state))
    opener = Mock(return_value=bus)
    monkeypatch.setattr(reader, "open_bus", opener)
    monkeypatch.setattr(reader.BusConfig, "from_environ", lambda: BusConfig(backend="nats", scoped=True))
    return opener, state


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize("bucket", ["execution-starts", "hive-presence", "hub-outages"])
def test_one_key_uses_explicit_scope_without_provisioning(
    reader: Any, connection: tuple[Mock, Mock], bucket: str
) -> None:
    opener, state = connection
    result = reader.read("test-swarm", bucket, "known")
    config = opener.call_args.args[0]
    assert not config.provision and not config.reconnect
    assert config.connect_s == 2
    assert config.scoped == (bucket != "hub-outages")
    bus = opener.return_value
    if bucket == "hub-outages":
        bus.state.assert_called_once_with(bucket)
        bus.swarm_state.assert_not_called()
    else:
        bus.swarm_state.assert_called_once_with("test-swarm", bucket)
        bus.state.assert_not_called()
    state.get_bounded.assert_called_once_with("known", 65536)
    state.get.assert_not_called()
    bus.for_swarm.assert_not_called()
    bus.close.assert_called_once_with()
    assert result["data"] == {"bucket": bucket, "key": "known", "present": True, "revision": 7, "value": None}
    assert isinstance(result["read_at_ms"], int)


@pytest.mark.feature("service-store-diagnostics")
def test_only_approved_fields_survive_the_projection(reader: Any, connection: tuple[Mock, Mock]) -> None:
    _, state = connection
    payload = {
        "time": 200,
        "author": "hive-one",
        "data": {"name": "engineer-one", "hive": "hive-one", "claim_key": "opaque", "credentials": "opaque"},
        "token": "opaque",
        "empty": "",
    }
    state.get_bounded.return_value = StateEntry("known", json.dumps(payload).encode(), 8)
    value = reader.read("test-swarm", "execution-starts", "known")["data"]["value"]
    assert value == {
        "time": 200,
        "author": "hive-one",
        "data": {"name": "engineer-one", "hive": "hive-one", "claim_key": "set", "credentials": "set"},
        "token": "set",
        "empty": "unset",
    }
    assert "task" not in value["data"]
    assert "opaque" not in json.dumps(value)


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize("key", ["*", ">", "a..b", "../known", "a%2fb", "", "x" * 257])
def test_unknown_stores_and_unsafe_keys_fail_before_connecting(
    reader: Any, connection: tuple[Mock, Mock], key: str
) -> None:
    opener, _ = connection
    with pytest.raises(APIError) as error:
        reader.read("test-swarm", "execution-starts", key)
    assert error.value.status == 400
    with pytest.raises(APIError):
        reader.read("test-swarm", "credentials", "known")
    opener.assert_not_called()


@pytest.mark.feature("service-store-diagnostics")
def test_absent_failed_malformed_and_oversized_reads_close_the_connection(
    reader: Any, connection: tuple[Mock, Mock]
) -> None:
    opener, state = connection
    state.get_bounded.return_value = None
    assert reader.read("test-swarm", "hive-presence", "known")["data"]["present"] is False
    for raw, status in [(b"[", 502), (b" " * 65537, 413)]:
        state.get_bounded.return_value = StateEntry("known", raw, 9)
        with pytest.raises(APIError) as error:
            reader.read("test-swarm", "hive-presence", "known")
        assert error.value.status == status
    state.get_bounded.side_effect = PermissionError("remote detail")
    with pytest.raises(APIError) as error:
        reader.read("test-swarm", "hive-presence", "known")
    assert error.value.status == 503
    assert "remote detail" not in str(error.value)
    assert opener.return_value.close.call_count == 4


@pytest.mark.feature("service-store-diagnostics")
def test_authenticated_exact_get_is_the_only_route_to_the_reader(reader: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    selected = Mock(return_value={"data": "answer"})
    monkeypatch.setattr(reader, "read", selected)
    request = cast(
        Any,
        SimpleNamespace(
            headers={"Host": "h"},
            path="/api/v1/ledgers/test-swarm/diagnostics/store/execution-starts/known",
            command="GET",
            exists=lambda slug: True,
        ),
    )
    caller = Mock(return_value=None)
    services = cast(
        Any,
        SimpleNamespace(
            policy=SimpleNamespace(allowed_hosts={"h"}, allowed_origins=set()),
            ledger=SimpleNamespace(
                core=SimpleNamespace(SLUG_RE=re.compile(r"[a-z0-9-]+")),
                authority=SimpleNamespace(caller=caller, controller=lambda credential: False),
            ),
            repository=SimpleNamespace(token=lambda slug: "test-token"),
        ),
    )
    with pytest.raises(APIError) as error:
        routes.dispatch(request, services)
    assert error.value.status == 403
    selected.assert_not_called()
    caller.return_value = "engineer"
    assert routes.dispatch(request, services) == {"data": "answer"}
    selected.assert_called_once_with("test-swarm", "execution-starts", "known")
    selected.reset_mock()
    request.path += "?limit=1"
    with pytest.raises(APIError) as error:
        routes.dispatch(request, services)
    assert error.value.status == 400
    selected.assert_not_called()


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize(
    ("bucket", "payload", "expected"),
    [
        ("execution-starts", None, None),
        (
            "execution-starts",
            {
                "id": "started:one",
                "time": 200,
                "author": "hive-one",
                "data": {"name": "engineer-one", "hive": "hive-one", "generation": 2},
            },
            {
                "id": "set",
                "time": 200,
                "author": "hive-one",
                "data": {"name": "engineer-one", "hive": "hive-one", "generation": "set"},
            },
        ),
        (
            "hive-presence",
            {
                "heartbeat_ms": 200,
                "expires_ms": 300,
                "member": "hive-pod",
                "machine": "worker-one",
                "booted_s": 1,
                "boot_id": "boot",
            },
            {
                "heartbeat_ms": 200,
                "expires_ms": "set",
                "member": "hive-pod",
                "machine": "set",
                "booted_s": "set",
                "boot_id": "set",
            },
        ),
        ("hive-presence", {"heartbeat_ms": 200, "expires_ms": 300}, {"heartbeat_ms": 200, "expires_ms": "set"}),
        (
            "hub-outages",
            {
                "boots": {"hive-one": {"machine": "worker-one", "booted_s": 1}},
                "open": {
                    "first_boot_s": 1,
                    "newest_boot_s": 2,
                    "opened_ms": 2000,
                    "machines": {"worker-one": 1},
                    "hives": {"hive-one": 3000, "hive-two": None},
                },
            },
            {
                "boots": 1,
                "open": {
                    "first_boot_s": 1,
                    "newest_boot_s": 2,
                    "opened_ms": 2000,
                    "machines": "set",
                    "hives": {"hive-one": 3000, "hive-two": None},
                },
            },
        ),
        ("hub-outages", {"boots": {}, "open": None}, {"boots": 0, "open": None}),
    ],
)
def test_projection_matches_real_writer_shapes(
    reader: Any, connection: tuple[Mock, Mock], bucket: str, payload: Any, expected: Any
) -> None:
    _, state = connection
    state.get_bounded.return_value = StateEntry("known", json.dumps(payload).encode(), 8)
    result = reader.read("test-swarm", bucket, "known")["data"]
    assert result["present"] is True
    assert result["value"] == expected


@pytest.mark.feature("service-store-diagnostics")
def test_approved_fields_cannot_carry_nested_or_arbitrary_text(reader: Any, connection: tuple[Mock, Mock]) -> None:
    _, state = connection
    payload = {
        "time": {"token": "opaque"},
        "author": "line one\nline two",
        "data": {"name": ["opaque"], "hive": "hive-one"},
    }
    state.get_bounded.return_value = StateEntry("known", json.dumps(payload).encode(), 8)
    value = reader.read("test-swarm", "execution-starts", "known")["data"]["value"]
    assert value == {"time": "set", "author": "set", "data": {"name": "set", "hive": "hive-one"}}


@pytest.mark.feature("service-store-diagnostics")
def test_bounded_decoder_errors_are_sanitized(reader: Any, connection: tuple[Mock, Mock]) -> None:
    from scripts.events.bus import PayloadTooLarge

    opener, state = connection
    for failure, status in [(PayloadTooLarge("remote detail"), 413), (ValueError("remote detail"), 502)]:
        state.get_bounded.side_effect = failure
        with pytest.raises(APIError) as error:
            reader.read("test-swarm", "hive-presence", "known")
        assert error.value.status == status
        assert "remote detail" not in str(error.value)
    assert opener.return_value.close.call_count == 2


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize("bucket", ["execution-starts", "hive-presence", "hub-outages"])
def test_documented_command_accepts_a_known_entry(bucket: str) -> None:
    from scripts.swarm_ledger import ledger

    path = f"diagnostics/store/{bucket}/known"
    args = ledger.build_parser().parse_args(["--slug", "test-swarm", "get", path])
    assert args.item == path


@pytest.mark.feature("service-store-diagnostics")
def test_documented_command_keeps_the_read_time(
    reader: Any, connection: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_ledger import ledger

    client = Mock()
    client.request.return_value = reader.read("test-swarm", "execution-starts", "known")
    monkeypatch.setattr(ledger, "client", lambda *args: client)
    args = SimpleNamespace(slug="test-swarm", item="diagnostics/store/execution-starts/known", limit=None)
    ledger.cmd_get(cast(Any, args))
    printed = json.loads(capsys.readouterr().out)
    assert isinstance(printed["read_at_ms"], int)
    assert printed["present"] is True


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize("bucket", ["execution-starts", "hive-presence"])
def test_legacy_storage_mode_is_not_changed(
    reader: Any, connection: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch, bucket: str
) -> None:
    opener, _ = connection
    monkeypatch.setattr(reader.BusConfig, "from_environ", lambda: BusConfig(backend="nats", scoped=False))
    reader.read("test-swarm", bucket, "known")
    assert opener.call_args.args[0].scoped is False


@pytest.mark.feature("service-store-diagnostics")
def test_unknown_field_names_are_not_disclosed(reader: Any, connection: tuple[Mock, Mock]) -> None:
    _, state = connection
    payload = {
        "time": 200,
        "private-label": "opaque",
        "empty-label": "",
        "data": {"name": "engineer-one", "private-nested-label": "opaque"},
    }
    state.get_bounded.return_value = StateEntry("known", json.dumps(payload).encode(), 8)
    value = reader.read("test-swarm", "execution-starts", "known")["data"]["value"]
    assert value == {
        "time": 200,
        "data": {"name": "engineer-one", "redacted": {"set": 1}},
        "redacted": {"set": 1, "unset": 1},
    }
    assert "private" not in json.dumps(value)
