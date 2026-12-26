import hashlib
import json
from pathlib import Path
from typing import cast

import pytest

from scripts import claude_login, openbao_kv
from scripts import master_claude_login as login

ACCOUNT = {"emailAddress": "master@example.com"}
RECORD = "agentihooks/master-claude-login"
OLD: dict[str, object] = {
    "accessToken": "old-access",
    "refreshToken": "old-renewal",
    "refreshTokenExpiresAt": 900_000,
    "expiresAt": 1000,
}
NEW: dict[str, object] = {
    "accessToken": "new-access",
    "refreshToken": "new-renewal",
    "refreshTokenExpiresAt": 900_000,
    "expiresAt": 2000,
}
SHORT: dict[str, object] = {key: value for key, value in NEW.items() if key != "refreshToken"}
EMPTIED: dict[str, object] = {"refreshTokenExpiresAt": 900_000, "expiresAt": 1000}


class Store:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, record: dict[str, str] | None = None) -> None:
        self.record = dict(record or {})
        self.writes = 0
        monkeypatch.setattr(openbao_kv, "from_env", lambda environ: self)
        monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (dict(self.record) if path == RECORD else {}, 1))
        monkeypatch.setattr(openbao_kv, "merge", self.merge)

    def merge(self, bao: object, path: str, entries: dict[str, str], stale: tuple[str, ...] = ()) -> int:
        self.record |= entries
        self.writes += 1
        return len(self.record)

    def grant(self) -> dict[str, object]:
        return json.loads(self.record["grant"])


def _bao(store: Store) -> openbao_kv.OpenBao:
    return cast("openbao_kv.OpenBao", store)


@pytest.fixture(autouse=True)
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login, "machine", lambda: "workstation")
    return tmp_path / "ah"


def _slot(grant: dict[str, object] | None, number: int = 1) -> Path:
    target = login.home(number)
    target.mkdir(parents=True, exist_ok=True)
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    if grant is not None:
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    return target


def _held(target: Path) -> dict[str, object]:
    return json.loads((target / login.CREDENTIALS).read_text())[login.GRANT]


def _record(grant: dict[str, object], renewer: str = "", epoch: int = 1) -> dict[str, str]:
    named = {"renewer": renewer} if renewer else {}
    return {
        "grant": json.dumps(grant),
        "account": json.dumps(ACCOUNT),
        "epoch": str(epoch),
        "generation": str(grant.get("expiresAt", 0)),
        **named,
    }


def test_a_newer_login_is_published_though_the_stored_holder_counter_is_higher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(OLD, epoch=537))
    assert login.publish(_bao(store), _slot(NEW), 536) is True
    assert store.grant() == NEW
    assert store.record["renewer"] == "workstation"


@pytest.mark.parametrize("stored", [NEW, {**NEW, "accessToken": "other"}])
def test_an_older_or_equal_login_is_never_published_though_its_holder_counter_is_higher(
    monkeypatch: pytest.MonkeyPatch, stored: dict[str, object]
) -> None:
    store = Store(monkeypatch, _record(stored, epoch=1))
    held = OLD if stored == NEW else NEW
    assert login.publish(_bao(store), _slot(held), 9) is False
    assert store.writes == 0


def test_a_new_sign_in_wins_over_a_later_renewal_of_the_sign_in_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    renewed = {**OLD, "expiresAt": 9000}
    signed_in = {**NEW, "refreshTokenExpiresAt": 950_000, "expiresAt": 5000}
    store = Store(monkeypatch, _record(renewed))
    assert login.publish(_bao(store), _slot(signed_in), 1) is True
    assert login.publish(_bao(store), _slot(renewed), 2) is False
    assert store.grant() == signed_in
    assert login.order(signed_in) > login.order(renewed) > login.order(OLD) > login.order({})


def test_a_machine_that_is_not_the_renewer_takes_the_login_without_its_renewal_key() -> None:
    target = _slot(None)
    assert login.restore(_record(NEW, renewer="other-machine"), target) is True
    assert _held(target) == SHORT


def test_the_renewer_and_a_record_that_names_none_get_the_whole_login() -> None:
    target = _slot(None)
    assert login.restore(_record(NEW, renewer="workstation"), target) is True
    assert _held(target) == NEW
    assert login.restore(_record({**NEW, "expiresAt": 3000}), target) is True
    assert _held(target)["refreshToken"] == "new-renewal"


def test_the_same_login_held_with_its_renewal_key_loses_the_key_on_a_machine_that_is_not_the_renewer() -> None:
    target = _slot(NEW)
    assert login.restore(_record(NEW, renewer="other-machine"), target) is True
    assert _held(target) == SHORT
    assert login.restore(_record(NEW, renewer="other-machine"), target) is False


def test_a_forced_restore_never_puts_an_older_login_over_a_newer_one() -> None:
    target = _slot(NEW)
    assert login.restore(_record(OLD), target, force=True) is False
    assert _held(target) == NEW


def test_a_login_file_emptied_by_a_refused_renewal_takes_the_stored_login() -> None:
    target = _slot(EMPTIED)
    assert login.restore(_record(OLD, renewer="other-machine"), target) is True
    assert _held(target)["accessToken"] == "old-access"


def test_a_sync_publishes_the_newer_local_login_and_keeps_it_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(OLD, epoch=537))
    target = _slot(NEW)
    assert login.way(store.record, target) == "publish"
    assert login.sync({}, 1) == "publish"
    assert store.grant() == NEW
    assert _held(target) == NEW
    assert login.sync({}, 1) == "current"


def test_a_sync_takes_the_newer_stored_login_under_live_holders(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(EMPTIED)
    login.claim("master@rig-1", 10, lambda pid: True)
    login.claim("slave@rig-1", 20, lambda pid: True)
    assert login.sync({}, 1) == "take"
    assert _held(target) == SHORT
    assert store.writes == 0
    assert login.sync({}, 1) == "current"


def test_a_reading_names_the_way_and_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(EMPTIED)
    assert login.sync({}, 1, read=True) == "take"
    assert _held(target) == EMPTIED
    assert store.writes == 0


def test_a_sync_without_a_store_or_a_local_login_file_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    Store(monkeypatch, _record(NEW))
    assert login.sync({}, 2) == "current"
    assert not login.home(2).exists()
    _slot(OLD)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    assert login.sync({}, 1) == "current"


def test_the_stop_of_a_session_takes_a_newer_stored_login(monkeypatch: pytest.MonkeyPatch) -> None:
    Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(OLD)
    assert login.checkpoint({login.SELECTORS[1]: str(target)}) is True
    assert _held(target) == SHORT


def test_the_sync_command_prints_the_way_of_its_slot_and_no_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = Store(monkeypatch, _record(OLD, epoch=537))
    target = _slot(NEW)
    old, new = (hashlib.sha256(str(grant["accessToken"]).encode()).hexdigest()[:12] for grant in (OLD, NEW))
    here = f"here {new} access ends 1970-01-01T00:00:02Z"
    assert claude_login.main(["--master", "--sync", "--read", "--slot", "1"], {}) == 0
    assert capsys.readouterr().out == (
        f"master login slot 1 (masteratexample_com): publish, read only; {here}; "
        f"stored {old} access ends 1970-01-01T00:00:01Z\n"
    )
    assert store.writes == 0
    assert claude_login.main(["--master", "--sync", "--slot", "1"], {}) == 0
    printed = capsys.readouterr().out
    assert (
        printed
        == f"master login slot 1 (masteratexample_com): publish; {here}; stored {new} access ends 1970-01-01T00:00:02Z\n"
    )
    assert store.grant() == NEW
    assert _held(target) == NEW
    assert not any(key in printed for key in ("new-access", "new-renewal", "old-access"))
    assert login.mark({}) == "no login"
