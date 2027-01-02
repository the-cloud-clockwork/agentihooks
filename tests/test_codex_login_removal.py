"""The removal of a long expired Codex login spares every login that may still live."""

import fcntl
from pathlib import Path

import pytest

from scripts import agents_quota, codex_refresh, codex_router, codex_slots
from tests.codex_fakes import DAY, NOW, FakeBao, access_token, jwt
from tests.test_codex_refresh import BAO_ENV, FLAG, Grant, _account, _home, _run
from tests.test_codex_refresh import _installed_authority as _installed_authority

pytestmark = pytest.mark.unit
OLD = access_token(-8)


def _take_over(bao: FakeBao) -> int:
    return codex_refresh.take_over(BAO_ENV, codex_refresh.Deps(opener=bao, now=lambda: NOW))


@pytest.mark.feature("balance-living-logins")
def test_an_expired_spelling_never_takes_the_living_one_along() -> None:
    _account("team-a", -8)
    _account("team_a", 8)
    bao = FakeBao({"AH_CX_TOKEN_team_a": access_token(8), "AH_CX_REFRESH_team_a": "rt-team_a"})
    kept = dict(bao.data)
    assert _take_over(bao) == 0
    assert _home("team_a").exists() and _home("team-a").exists()
    assert bao.data == kept


@pytest.mark.feature("balance-living-logins")
def test_every_expired_spelling_leaves_together() -> None:
    _account("team-a", -8)
    _account("team_a", -9)
    assert _take_over(FakeBao({"OTHER": "o"})) == 0
    assert not _home("team_a").exists() and not _home("team-a").exists()


@pytest.mark.feature("balance-living-logins")
def test_a_login_stays_while_openbao_holds_a_newer_one_or_cannot_be_read() -> None:
    _account("alpha", -8)
    assert _take_over(FakeBao({"AH_CX_TOKEN_alpha": access_token(2)})) == 0
    assert _home("alpha").exists()

    def sealed(request: object, timeout: float | None = None) -> object:
        raise OSError("sealed")

    assert _run([], {**FLAG, **BAO_ENV}, Grant(fail=["rt-alpha"]), sealed) == 1
    assert _home("alpha").exists()


@pytest.mark.feature("balance-living-logins")
def test_a_renewal_key_nobody_tried_keeps_the_login() -> None:
    _account("alpha", -8)
    bao = FakeBao({"AH_CX_TOKEN_alpha": OLD, "AH_CX_REFRESH_alpha": "rt-untried"})
    assert _run([], {**FLAG, **BAO_ENV}, Grant(fail=["rt-alpha"]), bao) == 1
    assert _home("alpha").exists() and bao.data["AH_CX_REFRESH_alpha"] == "rt-untried"


@pytest.mark.feature("balance-living-logins")
def test_an_unauthorized_renewal_is_a_refusal_too() -> None:
    def grant(refresh_token: str) -> dict[str, str]:
        raise codex_refresh.GrantError(401, "invalid_token")

    _account("alpha", -8)
    assert _run([], FLAG, grant) == 1
    assert not _home("alpha").exists()


@pytest.mark.feature("balance-living-logins")
def test_the_slots_of_a_removed_login_empty_once_the_renewal_lock_is_free(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config

    _account("alpha", -8)
    with codex_slots.editing() as slots:
        slots[1] = "alpha"
    forget, free = codex_slots.forget, list[bool]()

    def watched(names: list[str]) -> None:
        with (Path(config.AGENTIHOOKS_HOME) / codex_refresh.LOCK_FILE).open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            free.append(True)
        forget(names)

    monkeypatch.setattr(codex_slots, "forget", watched)
    assert _run([], FLAG, Grant(fail=["rt-alpha"])) == 1
    assert free == [True]
    assert codex_slots.read() == {}


@pytest.mark.feature("balance-living-logins")
def test_a_long_expired_duplicate_leaves_the_table_too() -> None:
    def token(days: float) -> str:
        claim = {codex_router.OPENAI_AUTH_CLAIM: {"chatgpt_account_id": "acct-9"}}
        return jwt({"exp": int(NOW + days * DAY), **claim})

    environ = {"AH_CX_TOKEN_aaa": token(-8), "AH_CX_TOKEN_bbb": token(5)}
    assert agents_quota.with_unrouted([], environ, {}, NOW) == []
    [row] = agents_quota.with_unrouted([], environ, {"aaa": 1}, NOW)
    assert (row.account, row.state, row.sessions) == ("aaa", agents_quota.DUPLICATE, 1)
