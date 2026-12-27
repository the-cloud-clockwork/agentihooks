import json
import socket
import threading
from typing import Any

import pytest

from scripts.hive import auth, server
from tests.joined_server import joined


@pytest.fixture
def admin():
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def port(admin):
    httpd = joined(server.make_server(admin, "127.0.0.1", 0))
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _post(port, path, body):
    payload = json.dumps(body).encode()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(b"POST %s HTTP/1.0\r\nContent-Length: %d\r\n\r\n%s" % (path.encode(), len(payload), payload))
        reply = b""
        while chunk := conn.recv(65536):
            reply += chunk
    head, _, rest = reply.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(rest)


def test_signed_refresh_delivers_the_bus_address(admin: Any) -> None:
    from dataclasses import replace

    from tests.hive.test_nats_grant import _offline_signer, _refresh

    member = auth.mint(admin, "worker")
    signer = replace(_offline_signer(), member_swarms={member["id"]: ("rig",)})
    grant = _refresh(admin, signer, member["ledger_credential"])
    assert grant["bus_url"] == "nats://hub:4222"
    assert grant["nats_credentials"]
    assert grant["bus_scoped"] is True


def _raises(error):
    def operation(*_, **__):
        raise error

    return operation


def _wrapped(cause):
    try:
        raise auth.HiveError("the hive state store refused the new member") from cause
    except auth.HiveError as exc:
        return exc


@pytest.mark.parametrize("kind", ["StoreSilent", "StoreGone"])
@pytest.mark.parametrize("wrap", [False, True])
def test_a_store_that_does_not_answer_gets_a_fixed_503(port, kind, wrap, monkeypatch):
    from scripts.storage import errors

    error = getattr(errors, kind)("Timeout reading from socket")
    monkeypatch.setattr(auth, "refresh", _raises(_wrapped(error) if wrap else error))

    assert _post(port, server.REFRESH_PATH, {"ledger_credential": "any"}) == (503, {"error": server.STORE_STALLED})


def test_a_refusal_with_another_cause_stays_a_403(port, monkeypatch):
    monkeypatch.setattr(auth, "refresh", _raises(_wrapped(ValueError())))

    assert _post(port, server.REFRESH_PATH, {"ledger_credential": "any"}) == (
        403,
        {"error": "the hive state store refused the new member"},
    )


def test_any_store_error_on_the_credential_lookup_is_a_refusal(admin, port, monkeypatch):
    from scripts.storage.errors import StoreError

    monkeypatch.setattr(admin, "hget", _raises(StoreError("unknown reply from the server")))

    assert _post(port, server.REFRESH_PATH, {"ledger_credential": "any"}) == (
        403,
        {"error": "the hive state store refused the refreshed member"},
    )


@pytest.mark.parametrize("kind", ["StoreSilent", "StoreGone"])
def test_a_stalled_credential_lookup_stays_a_503(admin, port, kind, monkeypatch):
    from scripts.storage import errors

    monkeypatch.setattr(admin, "hget", _raises(getattr(errors, kind)("Timeout reading from socket")))

    assert _post(port, server.REFRESH_PATH, {"ledger_credential": "any"}) == (503, {"error": server.STORE_STALLED})


@pytest.mark.feature("starters-wait-for-the-record-gate")
@pytest.mark.parametrize("kind", ["LoginRefused", "NoSettings"])
@pytest.mark.parametrize("wrap", [False, True])
def test_a_store_that_refuses_the_endpoint_itself_is_a_refusal_no_join_waits_on(port, kind, wrap, monkeypatch, capsys):
    from scripts.storage import errors

    error = getattr(errors, kind)("the store takes no login of this endpoint")
    monkeypatch.setattr(auth, "refresh", _raises(_wrapped(error) if wrap else error))

    assert _post(port, server.REFRESH_PATH, {"ledger_credential": "any"}) == (403, {"error": server.STORE_SHUT})
    assert "the store takes no login of this endpoint" in capsys.readouterr().err
