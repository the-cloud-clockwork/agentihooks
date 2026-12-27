from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from scripts.feature_checks import invite_lan_endpoints
from scripts.hive import auth, invite
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _unchanged(request: invite.Request, _environ: object) -> invite.Request:
    return request


def _never_refused(request: invite.Request, _environ: object) -> invite.Request:
    return replace(request, url=invite_lan_endpoints.URL, swarm_url=invite_lan_endpoints.LEDGER)


def _always_refused(_request: invite.Request, _environ: object) -> invite.Request:
    raise auth.HiveError("refused")


@pytest.mark.feature("hive-invite-lan-endpoints")
def test_the_registered_check_holds_on_the_command_as_it_is() -> None:
    assert fresh_proof.CHECKS["hive-invite-lan-endpoints"] is invite_lan_endpoints.holds
    assert invite_lan_endpoints.probe()


@pytest.mark.feature("hive-invite-lan-endpoints")
@pytest.mark.parametrize("fault", [_unchanged, _never_refused, _always_refused])
def test_the_check_fails_once_a_lan_invite_loses_its_endpoints_or_its_refusal(
    monkeypatch: pytest.MonkeyPatch, fault: Callable[[invite.Request, object], invite.Request]
) -> None:
    monkeypatch.setattr(invite, "on_lan", fault)
    assert not invite_lan_endpoints.probe()


@pytest.mark.feature("hive-invite-lan-endpoints")
def test_the_check_fails_once_a_tailnet_invite_takes_the_lan_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    request = invite.Request

    def always_lan(*args: Any, **fields: Any) -> invite.Request:
        return replace(request(*args, **fields), url=invite_lan_endpoints.URL)

    monkeypatch.setattr(invite, "Request", always_lan)
    assert not invite_lan_endpoints.probe()
