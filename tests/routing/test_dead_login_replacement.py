import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal
from scripts import openbao_kv

pytestmark = pytest.mark.feature("new-login-replaces-a-dead-one")

OLD: dict[str, object] = {
    "accessToken": "old-access",
    "refreshToken": "old-refresh",
    "expiresAt": 200,
    "refreshTokenExpiresAt": 2000,
}
NEW: dict[str, object] = {
    "accessToken": "new-access",
    "refreshToken": "new-refresh",
    "expiresAt": 100,
    "refreshTokenExpiresAt": 1000,
}
ACCOUNT = {"emailAddress": "renewal@example.test"}


@dataclass
class Slot:
    target: Path
    record: dict[str, str]
    bao: openbao_kv.OpenBao

    def write(self, grant: Mapping[str, object]) -> None:
        (self.target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        (self.target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))

    def sign_in(self, environ: Mapping[str, str], target: Path, account: str) -> str:
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: NEW}))
        (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
        return ""

    def dead(self, kind: str) -> None:
        if kind == "refused":
            self.record[login.REFUSED] = login.digest(OLD)
        else:
            self.record["grant"] = json.dumps({key: value for key, value in OLD.items() if key != login.RENEWAL})


@pytest.fixture
def slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Slot:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path)
    target = login.home(1)
    target.mkdir(parents=True)
    found = Slot(
        target, {"grant": json.dumps(OLD), "account": json.dumps(ACCOUNT)}, cast("openbao_kv.OpenBao", object())
    )
    found.write(OLD)

    def update(bao: object, key: str, change: Callable[[dict[str, str]], dict[str, str]]) -> None:
        found.record.update(change(dict(found.record)))

    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: found.bao)
    monkeypatch.setattr(openbao_kv, "read", lambda bao, key: (dict(found.record), 1))
    monkeypatch.setattr(openbao_kv, "update", update)
    monkeypatch.setattr(login, "machine", lambda: "isolated-machine")
    monkeypatch.setattr(login, "renews", lambda: True)
    monkeypatch.setattr(login, "logins", lambda: {1: login.login_account(1)})
    monkeypatch.setattr(login, "sync", lambda environ, number: login.TAKE)
    monkeypatch.setattr(renewal.native_login, "check", lambda environ, account: None)
    monkeypatch.setattr(renewal.native_login, "answered", lambda environ, account: True)
    return found


@pytest.mark.parametrize("kind", ["refused", "keyless"])
@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_renew_replaces_a_dead_login_despite_its_later_end(slot: Slot, kind: str) -> None:
    slot.dead(kind)
    assert "saved in OpenBao" in renewal.renew(1, {}, slot.sign_in)
    assert login.stored_grant(slot.record) == NEW
    assert not slot.record.get(login.REFUSED)


@pytest.mark.parametrize("kind", ["refused", "keyless"])
@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_publish_compares_the_dead_current_record_inside_check_and_set(slot: Slot, kind: str) -> None:
    slot.write(NEW)
    slot.dead(kind)
    assert login.publish(slot.bao, slot.target, 0, number=1)
    assert login.stored_grant(slot.record) == NEW
    assert slot.record["renewer"] == "isolated-machine"


@pytest.mark.parametrize("kind", ["refused", "keyless"])
@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_way_never_takes_a_dead_later_login_over_a_new_folder_login(slot: Slot, kind: str) -> None:
    slot.write(NEW)
    slot.dead(kind)
    assert login.way(slot.record, slot.target) == login.PUBLISH


@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_a_living_newer_stored_login_stays(slot: Slot) -> None:
    slot.write(NEW)
    original = dict(slot.record)
    assert not login.publish(slot.bao, slot.target, 0, number=1)
    assert login.way(slot.record, slot.target) == login.TAKE
    assert slot.record == original
    with pytest.raises(login.LoginRefused, match="ends no later"):
        renewal.renew(1, {}, slot.sign_in)
    assert slot.record == original


@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_a_hand_sign_in_replaces_its_original_same_account_login(slot: Slot, monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in = slot.sign_in
    monkeypatch.setattr(renewal, "by_hand", sign_in)
    assert "saved in OpenBao" in renewal.renew(1, {}, sign_in)
    assert login.stored_grant(slot.record) == NEW


@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_a_living_newer_login_published_during_hand_sign_in_stays(slot: Slot, monkeypatch: pytest.MonkeyPatch) -> None:
    slot.dead("refused")
    concurrent = {**OLD, "accessToken": "concurrent-access", "refreshToken": "concurrent-refresh"}

    def sign_in(environ: Mapping[str, str], target: Path, account: str) -> str:
        slot.record = {"grant": json.dumps(concurrent), "account": json.dumps(ACCOUNT)}
        return slot.sign_in(environ, target, account)

    monkeypatch.setattr(renewal, "by_hand", sign_in)
    with pytest.raises(login.LoginRefused, match="OpenBao did not take"):
        renewal.renew(1, {}, sign_in)
    assert login.stored_grant(slot.record) == concurrent


@pytest.mark.parametrize("kind", ["refused", "keyless"])
@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_a_dead_record_of_another_account_still_requires_explicit_sign_in(slot: Slot, kind: str) -> None:
    slot.write(NEW)
    slot.dead(kind)
    slot.record["account"] = json.dumps({"emailAddress": "someone-else@example.test"})
    original = dict(slot.record)
    assert not login.publish(slot.bao, slot.target, 0, number=1)
    assert login.way(slot.record, slot.target) == login.OTHER
    assert slot.record == original


@pytest.mark.feature("new-login-replaces-a-dead-one")
@pytest.mark.parametrize("seam, answer", [("way", login.TAKE), ("publish", False), ("renew", "unchanged")])
def test_the_fresh_check_detects_each_broken_replacement_seam(
    monkeypatch: pytest.MonkeyPatch, seam: str, answer: str | bool
) -> None:
    from scripts.feature_checks import dead_login_replaced

    assert dead_login_replaced.replaced()
    monkeypatch.setattr(renewal if seam == "renew" else login, seam, lambda *args, **kwargs: answer)
    assert not dead_login_replaced.replaced()


@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_a_refused_grant_cannot_publish_itself_and_clear_its_refusal(slot: Slot) -> None:
    slot.dead("refused")
    before = dict(slot.record)
    assert not login.publish(slot.bao, slot.target, 0, number=1)
    assert login.way(slot.record, slot.target) != login.PUBLISH
    assert slot.record == before


@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_a_keyless_record_cannot_take_the_only_complete_copy_of_its_login(slot: Slot) -> None:
    slot.dead("keyless")
    assert login.way(slot.record, slot.target) == login.PUBLISH
    assert login.publish(slot.bao, slot.target, 0, number=1)
    assert login.stored_grant(slot.record) == OLD


@pytest.mark.feature("new-login-replaces-a-dead-one")
def test_an_answered_hand_sign_in_can_clear_an_old_refusal_of_the_same_grant(
    slot: Slot, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot.dead("refused")

    def sign_in(environ: Mapping[str, str], target: Path, account: str) -> str:
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: OLD}))
        (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
        return ""

    monkeypatch.setattr(renewal, "by_hand", sign_in)
    assert "saved in OpenBao" in renewal.renew(1, {}, sign_in)
    assert login.stored_grant(slot.record) == OLD
    assert not slot.record.get(login.REFUSED)
