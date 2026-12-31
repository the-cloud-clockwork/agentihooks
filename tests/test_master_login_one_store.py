import hashlib
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from scripts import claude_login, master_login_history, openbao_kv
from scripts import master_claude_login as login
from scripts.feature_checks import login_renewed
from scripts.feature_checks import master_login_one_store as one_store
from scripts.hive import master_login_recovery, scope
from scripts.inbox import store as inbox_store
from scripts.routing import claude_ai, login_clock, login_schedule, native_login
from scripts.routing.native_login import rejected as REJECTED
from tests.renewing_machine import renewing_machine  # noqa: F401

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
RENEWED: dict[str, object] = {
    **NEW,
    "accessToken": "renewed-access",
    "refreshToken": "renewed-renewal",
    "expiresAt": 30_000_000,
}
FAR: dict[str, object] = {**NEW, "expiresAt": 4_000_000_000_000}
FARTHER: dict[str, object] = {**FAR, "accessToken": "farther-access", "expiresAt": 4_200_000_000_000}
ANEW: dict[str, object] = {**NEW, "accessToken": "anew-access", "refreshTokenExpiresAt": 950_000}
UNDATED: dict[str, object] = {key: value for key, value in OLD.items() if key != "refreshTokenExpiresAt"}
EARLIER: dict[str, object] = {
    "accessToken": "earlier-access",
    "refreshToken": "earlier-renewal",
    "refreshTokenExpiresAt": 800_000,
    "expiresAt": 4_100_000_000_000,
}
OTHER_ACCOUNT = json.dumps({"emailAddress": "other@example.com"})
THIRD_ACCOUNT = json.dumps({"emailAddress": "third@example.com"})
DUE, SILENT, ENDED = -200.0, -100.0, 5.0


class Store:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, record: dict[str, str] | None = None) -> None:
        self.record = dict(record or {})
        self.writes = 0
        self.claims = 0
        self.leases = 0
        monkeypatch.setattr(openbao_kv, "from_env", lambda environ: self)
        monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (dict(self.record) if path == RECORD else {}, 1))
        monkeypatch.setattr(openbao_kv, "update", self.update)

    def update(self, bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        entries = dict(change(dict(self.record)))
        held = self.record.get("renewer")
        self.claims += "grant" not in entries and entries.get("renewer", held) != held
        self.leases += "grant" not in entries and ":" in entries.get("asked", "")
        self.record |= entries
        self.writes += "grant" in entries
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


@pytest.mark.feature("master-login-order-by-dates")
def test_a_newer_login_is_published_though_the_stored_holder_counter_is_higher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(OLD, epoch=537))
    assert login.publish(_bao(store), _slot(NEW), 536) is True
    assert store.grant() == NEW
    assert store.record["renewer"] == "workstation"


@pytest.mark.feature("master-login-order-by-dates")
@pytest.mark.parametrize("stored", [NEW, {**NEW, "accessToken": "other"}])
def test_an_older_or_equal_login_is_never_published_though_its_holder_counter_is_higher(
    monkeypatch: pytest.MonkeyPatch, stored: dict[str, object]
) -> None:
    store = Store(monkeypatch, _record(stored, epoch=1))
    held = OLD if stored == NEW else NEW
    assert login.publish(_bao(store), _slot(held), 9) is False
    assert store.writes == 0


@pytest.mark.feature("master-login-order-by-dates")
def test_a_new_sign_in_wins_over_a_later_renewal_of_the_sign_in_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    renewed = {**OLD, "expiresAt": 9000}
    signed_in = {**NEW, "refreshTokenExpiresAt": 950_000, "expiresAt": 5000}
    store = Store(monkeypatch, _record(renewed))
    assert login.publish(_bao(store), _slot(signed_in), 1) is True
    assert login.publish(_bao(store), _slot(renewed), 2) is False
    assert store.grant() == signed_in
    assert login.order(signed_in) > login.order(renewed) > login.order(OLD) > login.order({})


@pytest.mark.feature("master-login-one-store")
def test_a_machine_that_is_not_the_renewer_takes_the_login_without_its_renewal_key() -> None:
    target = _slot(None)
    assert login.restore(_record(NEW, renewer="other-machine"), target) is True
    assert _held(target) == SHORT


@pytest.mark.feature("master-login-one-store")
def test_the_same_login_held_with_its_renewal_key_loses_the_key_on_a_machine_that_is_not_the_renewer() -> None:
    target = _slot(NEW)
    assert login.restore(_record(NEW, renewer="other-machine"), target) is True
    assert _held(target) == SHORT
    assert login.restore(_record(NEW, renewer="other-machine"), target) is False


@pytest.mark.feature("master-login-one-store")
def test_a_forced_restore_never_puts_an_older_login_over_a_newer_one() -> None:
    target = _slot(NEW)
    assert login.restore(_record(OLD), target, force=True) is False
    assert _held(target) == NEW


@pytest.mark.feature("master-login-one-store")
def test_a_login_file_emptied_by_a_refused_renewal_takes_the_stored_login() -> None:
    target = _slot(EMPTIED)
    assert login.restore(_record(OLD, renewer="other-machine"), target) is True
    assert _held(target)["accessToken"] == "old-access"


@pytest.mark.feature("master-login-one-store")
def test_a_sync_takes_the_newer_stored_login_under_live_holders(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(EMPTIED)
    login.claim("master@rig-1", 10, lambda pid: True)
    login.claim("slave@rig-1", 20, lambda pid: True)
    assert login.sync({}, 1) == "take"
    assert _held(target) == SHORT
    assert store.writes == 0
    assert login.sync({}, 1) == "current"


@pytest.mark.feature("master-login-one-store")
def test_a_reading_names_the_way_and_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(EMPTIED)
    assert login.sync({}, 1, read=True) == "take"
    assert _held(target) == EMPTIED
    assert store.writes == 0


@pytest.mark.feature("master-login-one-store")
def test_a_sync_without_a_store_or_a_local_login_file_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    Store(monkeypatch, _record(NEW))
    assert login.sync({}, 2) == "current"
    assert not login.home(2).exists()
    _slot(OLD)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    assert login.sync({}, 1) == "current"


@pytest.mark.feature("master-login-one-store")
def test_the_stop_of_a_session_takes_a_newer_stored_login(monkeypatch: pytest.MonkeyPatch) -> None:
    Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(OLD)
    assert login.checkpoint({login.SELECTORS[1]: str(target)}) is True
    assert _held(target) == SHORT


@pytest.mark.feature("master-login-one-store")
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


def _native(monkeypatch: pytest.MonkeyPatch, renewed: dict[str, object] | None) -> list[str]:
    asked: list[str] = []

    def rejected(environ: Mapping[str, str], account: str) -> bool:
        target = Path(environ[login.SELECTORS[1]])
        asked.append(str(target))
        assert environ["CLAUDE_CONFIG_DIR"] == str(target)
        left = renewed or {**_held(target), "accessToken": "", "refreshToken": "", "expiresAt": 0}
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: left}))
        return renewed is None

    monkeypatch.setattr(native_login, "rejected", rejected)
    return asked


def _used(monkeypatch: pytest.MonkeyPatch, used: bool) -> None:
    monkeypatch.setattr(login, "in_use", lambda number: used)


@pytest.mark.feature("master-login-one-store")
def test_only_one_machine_takes_a_renewal_that_no_machine_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW))
    assert login.renewal(_bao(store), 1, DUE)["renewer"] == "workstation"
    monkeypatch.setattr(login, "machine", lambda: "automation")
    assert login.renewal(_bao(store), 1, DUE)["renewer"] == "workstation"
    assert store.claims == 1
    assert login.renewal(_bao(store), 1, ENDED)["renewer"] == "workstation"
    assert store.claims == 1
    store.record["asked"] = str(int(DUE))
    assert login.renewal(_bao(store), 1, ENDED)["renewer"] == "automation"
    assert store.claims == 2


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize("used", [True, False])
def test_a_machine_that_is_not_the_renewer_sends_no_renewal(monkeypatch: pytest.MonkeyPatch, used: bool) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    _slot(SHORT)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, used)
    assert login.tend({}, 1, now=DUE) == "current"
    assert asked == []
    assert store.claims == 0


@pytest.mark.feature("master-login-one-store")
def test_the_renewer_renews_an_idle_slot_about_to_end_and_publishes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, False)
    login.keep_current({"slot": 2, "account": "masteratexample_com"})
    assert login.tend({}, 1, now=DUE) == "take"
    assert asked == [str(login.keeper_folder(1))]
    assert store.grant() == RENEWED


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize(("renewer", "local"), [("other-machine", SHORT), ("", NEW)])
def test_a_machine_takes_the_renewal_of_an_idle_slot_no_machine_renewed_and_renews_it(
    monkeypatch: pytest.MonkeyPatch, renewer: str, local: dict[str, object]
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer=renewer))
    target = _slot(local)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=ENDED) == "take"
    assert asked == [str(login.keeper_folder(1))]
    assert store.record["renewer"] == "workstation"
    assert store.claims == 1
    assert store.grant() == RENEWED
    assert _held(target) == KEYLESS


@pytest.mark.feature("master-login-one-store")
def test_a_refused_renewal_of_an_idle_slot_takes_the_stored_login_again_and_is_not_sent_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(NEW)
    asked = _native(monkeypatch, None)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=ENDED) == "current"
    assert _held(target) == SHORT
    assert login.tend({}, 1, now=ENDED) == "current"
    assert len(asked) == 1
    assert store.grant() == NEW


@pytest.mark.feature("master-login-one-store")
def test_the_renewer_renews_the_current_slot_of_its_hive_though_no_session_here_reads_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, False)
    login.keep_current({"slot": 1, "account": "masteratexample_com"})
    assert login.tend({}, 1, now=DUE) == "take"
    assert len(asked) == 1
    assert store.grant() == RENEWED


@pytest.mark.feature("master-login-one-store")
def test_a_login_far_from_its_end_is_not_renewed(monkeypatch: pytest.MonkeyPatch) -> None:
    Store(monkeypatch, _record(FAR, renewer="workstation"))
    _slot({key: value for key, value in FAR.items() if key != "refreshToken"})
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, True)
    assert login.tend({}, 1, now=DUE) == "current"
    assert asked == []


@pytest.mark.feature("master-login-one-store")
def test_a_machine_with_sessions_takes_the_renewal_of_an_ended_login_and_renews_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(SHORT)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, True)
    assert login.tend({}, 1, now=ENDED) == "take"
    assert asked == [str(login.keeper_folder(1))]
    assert store.record["renewer"] == "workstation"
    assert store.grant() == RENEWED
    assert _held(target) == KEYLESS


@pytest.mark.feature("master-login-one-store")
def test_the_other_machine_takes_the_renewal_of_a_silent_holder_and_then_exactly_one_machine_renews(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _used(monkeypatch, True)
    renewed_by: list[str] = []

    def renews(environ: Mapping[str, str], account: str) -> bool:
        target = Path(environ[login.SELECTORS[1]])
        held = _held(target)
        renewed_by.append(login.machine())
        number = len(renewed_by)
        fresh = {**held, "accessToken": f"access-{number}", "refreshToken": f"renewal-{number}"}
        fresh["expiresAt"] = cast(int, held["expiresAt"]) + 28_800_000
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: fresh}))
        return False

    def on(name: str) -> None:
        monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / name)
        monkeypatch.setattr(login, "machine", lambda: name)

    monkeypatch.setattr(native_login, "rejected", renews)
    on("workstation")
    _slot(NEW)
    on("automation")
    target = _slot(SHORT)
    assert login.tend({}, 1, now=DUE) == "current"
    assert renewed_by == [] and store.record["renewer"] == "workstation"
    assert login.tend({}, 1, now=SILENT) == "take"
    assert renewed_by == ["automation"] and store.record["renewer"] == "automation"
    assert store.grant()["refreshToken"] == "renewal-1" and "refreshToken" not in _held(target)
    on("workstation")
    assert login.tend({}, 1, now=SILENT) == "take"
    assert _held(login.home(1)) == {key: value for key, value in store.grant().items() if key != "refreshToken"}
    next_end = cast(int, store.grant()["expiresAt"]) / 1000
    assert login.tend({}, 1, now=next_end - 200) == "current"
    on("automation")
    assert login.tend({}, 1, now=next_end - 200) == "take"
    on("workstation")
    assert login.tend({}, 1, now=next_end - 100) == "take"
    assert renewed_by == ["automation", "automation"]
    assert store.claims == 1


@pytest.mark.feature("master-login-one-store")
def test_a_refused_renewal_takes_the_stored_login_again_and_is_not_sent_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(NEW)
    asked = _native(monkeypatch, None)
    _used(monkeypatch, True)
    assert login.tend({}, 1, now=DUE) == "current"
    assert _held(target) == SHORT
    assert login.tend({}, 1, now=DUE) == "current"
    assert len(asked) == 1
    assert store.grant() == NEW


def _on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / name)
    monkeypatch.setattr(login, "machine", lambda: name)


POD = [("KUBERNETES_SERVICE_HOST", "10.43.0.1"), ("AGENTIHOOKS_HIVE_CLUSTER_POD", "true")]


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize("renewer", ["", "workstation", "other-machine"])
@pytest.mark.parametrize("told", POD, ids=["hive service", "session"])
def test_a_hive_in_a_cluster_pod_never_takes_the_renewal_though_a_login_file_lies_there(
    monkeypatch: pytest.MonkeyPatch, renewer: str, told: tuple[str, str]
) -> None:
    monkeypatch.setenv(*told)
    store = Store(monkeypatch, _record(NEW, renewer=renewer))
    target = _slot(NEW)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, True)
    assert login.tend({}, 1, now=ENDED) == "take"
    assert asked == []
    assert _held(target) == SHORT
    assert login.renewal(_bao(store), 1, ENDED).get("renewer", "") == renewer
    assert store.claims == 0
    assert store.grant() == NEW


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize("renewer", ["", "workstation"])
@pytest.mark.parametrize("told", POD, ids=["hive service", "session"])
def test_a_cluster_pod_that_holds_a_newer_login_publishes_it_and_never_names_itself_its_renewer(
    monkeypatch: pytest.MonkeyPatch, renewer: str, told: tuple[str, str]
) -> None:
    monkeypatch.setenv(*told)
    monkeypatch.setattr(login, "machine", lambda: "pod")
    store = Store(monkeypatch, _record(NEW, renewer=renewer))
    target = _slot(RENEWED)
    asked = _native(monkeypatch, FAR)
    assert login.tend({}, 1, now=DUE) == "publish"
    assert store.grant() == RENEWED
    assert store.record.get("renewer", "") == renewer
    assert login.tend({}, 1, now=DUE) == "take"
    assert _held(target) == {key: value for key, value in RENEWED.items() if key != "refreshToken"}
    assert login.keep(_bao(store), _slot(FAR), 3, 1) is True
    assert store.record.get("renewer", "") == renewer
    assert asked == []
    assert store.claims == 0


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize("told", POD, ids=["hive service", "session"])
def test_the_play_of_a_login_signed_in_again_plays_a_machine_that_renews_though_it_runs_in_a_cluster_pod(
    monkeypatch: pytest.MonkeyPatch, told: tuple[str, str]
) -> None:
    monkeypatch.setenv(*told)
    assert login_renewed.renewed() is True


@pytest.mark.feature("master-login-one-store")
def test_two_passes_of_one_machine_send_the_key_once_though_the_second_read_the_record_before_the_first_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    asked: list[str] = []
    first: list[str] = []

    def unanswered(environ: Mapping[str, str], account: str) -> bool:
        asked.append(environ[login.SELECTORS[1]])
        return False

    def update(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        if not first:
            first.append("under way")
            first[0] = login.tend({}, 1, now=DUE)
        return store.update(bao, path, change)

    monkeypatch.setattr(native_login, "rejected", unanswered)
    monkeypatch.setattr(openbao_kv, "update", update)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=DUE) == "current"
    assert first == ["current"]
    assert len(asked) == 1
    assert store.leases == 1


@pytest.mark.feature("master-login-one-store")
def test_a_pass_takes_no_renewal_of_a_login_the_record_no_longer_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    asked = _native(monkeypatch, RENEWED)

    def update(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        if store.grant() == NEW:
            store.record |= _record(FAR, renewer="workstation")
        return store.update(bao, path, change)

    monkeypatch.setattr(openbao_kv, "update", update)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=DUE) == "current"
    assert asked == []
    assert store.leases == 0
    assert "asked" not in store.record
    assert _held(target) == SHORT


@pytest.mark.feature("master-login-one-store")
def test_the_time_of_one_request_covers_the_start_of_the_probe_and_the_whole_probe() -> None:
    assert login.SEND_WITHIN_S + native_login.PROBE_TIMEOUT_S + native_login.REFRESH_S <= login.REQUEST_S


@pytest.mark.feature("master-login-one-request-at-a-time")
def test_a_stop_of_the_hive_service_waits_longer_than_a_renewal_begun_at_the_limit_of_the_probe() -> None:
    assert native_login.PROBE_TIMEOUT_S + native_login.REFRESH_S < master_login_recovery.STOP_SECONDS


@pytest.mark.feature("master-login-one-store")
def test_the_time_of_one_request_leaves_ten_seconds_after_the_latest_start_of_a_pass_and_the_whole_probe() -> None:
    assert login.REQUEST_S - login.SEND_WITHIN_S - native_login.PROBE_TIMEOUT_S >= 10


@pytest.mark.feature("master-login-one-store")
def test_a_pass_whose_lease_write_took_too_long_sends_no_key_and_the_request_time_is_read_before_the_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, False)
    clock = [DUE]

    def slow(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        written = store.update(bao, path, change)
        clock[0] += 100
        return written

    monkeypatch.setattr(login.time, "time", lambda: clock[0])
    monkeypatch.setattr(openbao_kv, "update", slow)
    assert login.tend({}, 1) == "current"
    assert asked == []
    assert store.record["asked"].startswith(f"{int(DUE)}:")
    assert store.leases == 1
    monkeypatch.setattr(openbao_kv, "update", store.update)
    assert login.tend({}, 1) == "take"
    assert len(asked) == 1


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize(
    ("taken", "sent"),
    [("inf", 1), ("nan", 1), ("soon", 1), (str(int(DUE) + 500), 1), (str(int(DUE) + 60), 0), (str(int(DUE) - 60), 0)],
)
def test_a_request_time_that_is_no_time_or_lies_far_ahead_holds_no_renewal_back(
    monkeypatch: pytest.MonkeyPatch, taken: str, sent: int
) -> None:
    Store(monkeypatch, {**_record(NEW, renewer="workstation"), "asked": taken})
    _slot(NEW)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, False)
    login.tend({}, 1, now=DUE)
    assert len(asked) == sent


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize("unauthorized", [False, True])
def test_a_renewal_request_with_no_answer_marks_nothing_and_is_sent_again_after_the_time_of_one_request(
    monkeypatch: pytest.MonkeyPatch, unauthorized: bool
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(NEW)
    asked: list[str] = []

    def unanswered(environ: Mapping[str, str], account: str) -> bool:
        asked.append(environ[login.SELECTORS[1]])
        return unauthorized

    monkeypatch.setattr(native_login, "rejected", unanswered)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=DUE) == "current"
    assert login.tend({}, 1, now=DUE + login.REQUEST_S - 1) == "current"
    assert len(asked) == 1
    assert login.marked(store.record) is False
    assert _held(target) == SHORT
    assert login.tend({}, 1, now=DUE + login.REQUEST_S) == "current"
    assert len(asked) == 2
    assert store.claims == 0


CLAUDE = """#!{python}
import json, os, pathlib

folder = pathlib.Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"])
path, plan, lock = folder / ".credentials.json", pathlib.Path("{plan}"), folder / ".oauth_refresh.lock"
doc, (answer, *rest) = json.loads(path.read_text()), plan.read_text().split()
plan.write_text(" ".join(rest))
with open("{sent}", "a") as sent:
    print(doc["claudeAiOauth"]["refreshToken"], file=sent)
lock.mkdir()
if answer == "login":
    path.write_text(json.dumps({{"claudeAiOauth": json.loads('{renewed}')}}))
elif answer == "refused":
    path.write_text(json.dumps({{"claudeAiOauth": {{**doc["claudeAiOauth"], "accessToken": "", "refreshToken": ""}}}}))
lock.rmdir()
"""


@pytest.mark.feature("master-login-one-request-at-a-time")
@pytest.mark.parametrize(
    "answers",
    [["500", "login"], ["dropped", "login"], ["500", "dropped", "500", "login"], ["dropped", "refused"]],
    ids=" then ".join,
)
def test_a_request_that_ended_without_a_login_is_sent_again_until_the_service_renews_or_refuses_the_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: list[str]
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    claude, plan, sent = tmp_path / "claude", tmp_path / "plan", tmp_path / "sent"
    plan.write_text(" ".join(answers))
    claude.write_text(CLAUDE.format(python=sys.executable, plan=plan, sent=sent, renewed=json.dumps(RENEWED)))
    claude.chmod(0o700)
    monkeypatch.setattr(native_login.shutil, "which", {"claude": str(claude)}.get)
    monkeypatch.setattr(native_login, "rejected", REJECTED)
    for number in range(len(answers)):
        at = DUE + number * login.REQUEST_S
        assert not login.marked(store.record) and store.grant() == NEW
        login.tend({}, 1, now=at)
        login.tend({}, 1, now=at + login.REQUEST_S - 1)
        assert sent.read_text().split() == ["new-renewal"] * (number + 1)
    assert login.marked(store.record) is (answers[-1] == "refused")
    assert store.grant() == (NEW if answers[-1] == "refused" else RENEWED)
    login.tend({}, 1, now=DUE + len(answers) * login.REQUEST_S)
    assert len(sent.read_text().split()) == len(answers)


def _left_behind(login_left: dict[str, object], lock_age_s: float | None) -> None:
    _own().mkdir(parents=True)
    (_own() / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    (_own() / login.CREDENTIALS).write_text(json.dumps({login.GRANT: login_left}))
    if lock_age_s is not None:
        lock = _own() / login.REFRESH_LOCK
        lock.mkdir()
        at = time.time() - lock_age_s
        os.utime(lock, (at, at))


@pytest.mark.feature("master-login-one-request-at-a-time")
@pytest.mark.parametrize(
    ("left", "sent", "marked"), [(NEW, 1, False), (EMPTIED, 0, True)], ids=["ended without a login", "refused"]
)
def test_a_pass_that_never_ended_is_settled_by_the_next_one_of_its_machine_before_the_key_goes_out_again(
    monkeypatch: pytest.MonkeyPatch, left: dict[str, object], sent: int, marked: bool
) -> None:
    lease = {"asked": f"{int(DUE)}:1:0a0b0c0d"}
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), **lease})
    _slot(SHORT)
    _left_behind(left, lock_age_s=0)
    seen = _keeper(monkeypatch, RENEWED)
    assert login.tend({}, 1, now=DUE + login.REQUEST_S) == "not published"
    assert (_held(_own()), seen) == (left, [])
    os.utime(_own() / login.REFRESH_LOCK, (0, 0))
    login.tend({}, 1, now=DUE + login.REQUEST_S)
    assert (len(seen), login.marked(store.record)) == (sent, marked)
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-one-request-at-a-time")
def test_an_open_request_of_another_machine_holds_the_key_back_until_that_machine_closed_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lease = {"asked": f"{int(DUE)}:1:0a0b0c0d"}
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), **lease})
    _slot(SHORT)
    _left_behind(SOONER, lock_age_s=None)
    seen = _keeper(monkeypatch, None)
    _on(monkeypatch, tmp_path, "automation")
    _slot(SHORT)
    assert login.tend({}, 1, now=ENDED + login.REQUEST_S) == "current"
    assert seen == []
    _on(monkeypatch, tmp_path, "workstation")
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    assert login.tend({}, 1, now=ENDED + login.REQUEST_S) == "take"
    assert store.grant() == SOONER
    assert seen == []


@pytest.mark.feature("master-login-one-request-at-a-time")
def test_a_refused_key_waits_in_the_keepers_folder_and_is_not_sent_until_the_record_holds_its_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    seen = _keeper(monkeypatch, None)

    def down(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        if "refused" in change(dict(store.record)):
            raise openbao_kv.OpenBaoError(0, "down")
        return store.update(bao, path, change)

    monkeypatch.setattr(openbao_kv, "update", down)
    login.tend({}, 1, now=DUE)
    assert login.tend({}, 1, now=DUE + login.REQUEST_S) == "not published"
    monkeypatch.setattr(openbao_kv, "update", store.update)
    login.tend({}, 1, now=DUE + login.REQUEST_S)
    assert login.marked(store.record) is True
    assert len(seen) == 1


@pytest.mark.feature("master-login-one-store")
def test_after_a_refusal_a_record_that_holds_another_login_by_then_is_taken_and_nothing_is_marked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(NEW)

    def refused_late(environ: Mapping[str, str], account: str) -> bool:
        (login.keeper_folder(1) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: EMPTIED}))
        store.record = _record(RENEWED, renewer="automation")
        return True

    monkeypatch.setattr(native_login, "rejected", refused_late)
    _used(monkeypatch, True)
    assert login.tend({}, 1, now=DUE) == "take"
    assert _held(target) == {key: value for key, value in RENEWED.items() if key != "refreshToken"}
    assert "refused" not in store.record
    assert not (login.root(1) / "renewal-refused.json").exists()


@pytest.mark.feature("master-login-one-store")
def test_a_refused_login_is_marked_in_the_record_beside_its_digest_and_no_machine_sends_its_key_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(NEW)
    asked = _native(monkeypatch, None)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=DUE) == "current"
    assert store.record["refused"] == hashlib.sha256(b"new-access").hexdigest()[:12]
    assert login.marked(store.record) is True
    assert _held(login.home(1)) == SHORT
    assert login.restore(store.record, _slot(None, 2)) is True
    assert _held(login.home(2)) == SHORT
    _on(monkeypatch, tmp_path, "automation")
    _slot(SHORT)
    assert login.tend({}, 1, now=ENDED + 2 * login.REQUEST_S) == "current"
    assert len(asked) == 1
    assert store.record["renewer"] == "workstation"
    assert store.claims == 0


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize("pod", [False, True])
def test_the_keeper_mirrors_the_mark_of_the_record_so_the_clock_takes_a_slot_refused_on_another_machine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pod: bool
) -> None:
    from scripts.routing import login_clock_holders, login_clock_state

    monkeypatch.setattr(login_clock_holders, "snapshot", lambda: login_clock_holders.Snapshot({}, {}, ()))
    monkeypatch.setattr(login_clock_state, "_shared", lambda number, change=None: None)
    if pod:
        monkeypatch.setenv(*POD[1])
    later: dict[str, object] = {**NEW, "refreshTokenExpiresAt": 4_000_000_000_000}
    held = {key: value for key, value in later.items() if key != "refreshToken"}
    marked = hashlib.sha256(b"new-access").hexdigest()[:12]
    Store(monkeypatch, {**_record(later, renewer="workstation"), "refused": marked})
    _on(monkeypatch, tmp_path, "automation")
    target = _slot(held)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, False)
    assert login.refused(1) is False
    assert login_clock.due(DUE) == []
    assert login.tend({}, 1, now=DUE) == "current"
    assert asked == []
    assert login.refused(1) is True
    assert login_clock.due(DUE) == [1]
    signed_in = {**later, "accessToken": "signed-in-access", "refreshToken": "signed-in-renewal"}
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: signed_in}))
    assert login.refused(1) is False
    assert login_clock.due(DUE) == []


@pytest.mark.feature("master-login-one-store")
def test_a_new_sign_in_clears_the_mark_of_a_refused_login_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    marked = hashlib.sha256(b"new-access").hexdigest()[:12]
    signed_in: dict[str, object] = {
        "accessToken": "signed-in-access",
        "refreshToken": "signed-in-renewal",
        "refreshTokenExpiresAt": 950_000,
        "expiresAt": 5000,
    }
    renewed = {**signed_in, "accessToken": "next-access", "refreshToken": "next-renewal", "expiresAt": 30_000_000}
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), "refused": marked, "asked": "-200"})
    assert login.marked(store.record) is True
    assert login.marked({**store.record, "refused": "0123456789ab"}) is False
    assert login.publish(_bao(store), _slot(signed_in), 0) is True
    assert login.marked(store.record) is False
    assert (store.record["refused"], store.record["asked"]) == ("", "")
    asked = _native(monkeypatch, renewed)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=DUE) == "take"
    assert len(asked) == 1
    assert store.grant() == renewed


@pytest.mark.feature("master-login-one-store")
def test_two_machines_that_want_one_idle_slot_in_the_same_second_send_its_key_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = Store(monkeypatch, _record(NEW))
    _used(monkeypatch, False)
    sent: list[tuple[str, object]] = []
    passed: list[str] = []

    def the_other_machine_passes() -> None:
        _on(monkeypatch, tmp_path, "automation")
        passed.append(login.tend({}, 1, now=ENDED))
        _on(monkeypatch, tmp_path, "workstation")

    def renews(environ: Mapping[str, str], account: str) -> bool:
        target = Path(environ[login.SELECTORS[1]])
        sent.append((login.machine(), _held(target).get("refreshToken")))
        if login.machine() == "workstation":
            the_other_machine_passes()
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: RENEWED}))
        return False

    def update(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        found = store.update(bao, path, change)
        if login.machine() == "workstation" and not passed:
            the_other_machine_passes()
        return found

    monkeypatch.setattr(openbao_kv, "update", update)
    monkeypatch.setattr(native_login, "rejected", renews)
    _on(monkeypatch, tmp_path, "automation")
    _slot(NEW)
    _on(monkeypatch, tmp_path, "workstation")
    _slot(NEW)
    assert login.tend({}, 1, now=ENDED) == "take"
    assert sent == [("workstation", "new-renewal")]
    assert passed == ["take", "current"]
    assert (store.claims, store.record["renewer"]) == (1, "workstation")
    assert store.grant() == RENEWED
    _on(monkeypatch, tmp_path, "automation")
    assert login.tend({}, 1, now=ENDED) == "take"
    assert _held(login.home(1)) == {key: value for key, value in RENEWED.items() if key != "refreshToken"}
    assert sent == [("workstation", "new-renewal")]


@pytest.mark.feature("master-login-one-store")
def test_a_slot_is_in_use_while_a_live_process_reads_its_login(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "41").mkdir(parents=True)
    (proc / "self").mkdir()
    (proc / "41" / "environ").write_bytes(f"PATH=/bin\0{login.SELECTORS[1]}={login.home(1)}\0".encode())
    assert login.in_use(1, proc) is True
    assert login.in_use(2, proc) is False


@pytest.mark.feature("master-login-clock-waits-in-use")
def test_the_readers_of_a_slot_are_its_sessions_and_not_what_a_session_started(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    for pid, slot, name in ((41, 1, "claude"), (42, 1, "claude"), (43, 1, "bash"), (44, 3, "node"), (45, 0, "claude")):
        (proc / str(pid)).mkdir(parents=True)
        reads = f"{login.SELECTORS[1]}={login.home(slot)}" if slot else "OTHER=1"
        (proc / str(pid) / "environ").write_bytes(f"PATH=/bin\0{reads}\0".encode())
        (proc / str(pid) / "comm").write_text(f"{name}\n")
        (proc / str(pid) / "cmdline").write_bytes(f"{name}\0".encode())
    (proc / "self").mkdir()
    assert login.readers(proc) == {1: 2, 3: 0}
    assert [number for number in login.numbers() if login.in_use(number, proc)] == [1, 3]


@pytest.mark.feature("master-login-one-store")
def test_the_failed_mark_of_a_slot_keeps_its_own_file_beside_the_outcomes_of_a_sync() -> None:
    _slot(NEW)
    login.mark_failed(1)
    assert login.failed(1) is True
    assert sorted(path.name for path in login.root(1).iterdir()) == ["claude", "failed.json"]


@pytest.mark.feature("master-login-one-store")
def test_a_login_of_another_account_replaces_nothing_unless_the_sign_in_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = Store(monkeypatch, {**_record(OLD), "account": OTHER_ACCOUNT})
    target = _slot(NEW)
    assert login.publish(_bao(store), target, 1) is False
    assert capsys.readouterr().err == (
        "the master login here is of masteratexample_com and the stored one of otheratexample_com: "
        "neither replaces the other\n"
    )
    assert login.sync({}, 1) == "another account, left alone"
    assert login.restore({**_record(RENEWED), "account": OTHER_ACCOUNT}, target) is False
    assert _held(target) == NEW
    assert claude_login.main(["--master", "--sync", "--slot", "1"], {}) == 1
    assert login.publish(_bao(store), target, 1, replace=True) is True
    assert store.grant() == NEW


def _stored_of_another_account(monkeypatch: pytest.MonkeyPatch, renewer: str = "other-machine") -> Store:
    return Store(monkeypatch, {**_record(FAR, renewer=renewer), "account": OTHER_ACCOUNT})


def _without_renewal(grant: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in grant.items() if key != "refreshToken"}


def _kept_aside() -> list[Path]:
    return sorted(login.root(1).glob("former-login-*.json"))


@pytest.mark.feature("master-login-former-login-kept-aside")
@pytest.mark.parametrize("former", [OLD, EARLIER], ids=["an older access", "an earlier sign in renewed later"])
def test_a_slot_left_on_the_former_login_of_another_account_takes_the_newer_stored_login_and_keeps_the_old_one_aside(
    monkeypatch: pytest.MonkeyPatch, former: dict[str, object]
) -> None:
    store = _stored_of_another_account(monkeypatch)
    target = _slot(former)
    _used(monkeypatch, False)
    assert login.sync({}, 1, read=True) == "take"
    assert _held(target) == former
    assert _kept_aside() == []
    assert login.sync({}, 1) == "take"
    assert _held(target) == _without_renewal(FAR)
    assert json.loads((target / login.CONFIG).read_text())[login.ACCOUNT] == json.loads(OTHER_ACCOUNT)
    [aside] = _kept_aside()
    assert json.loads(aside.read_text()) == {"grant": former, "account": ACCOUNT}
    assert aside.stat().st_mode & 0o777 == 0o600
    assert login.sync({}, 1) == "current"
    assert (store.grant(), store.writes) == (FAR, 0)


@pytest.mark.feature("master-login-former-login-kept-aside")
def test_a_second_replacement_keeps_both_former_logins_aside(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _stored_of_another_account(monkeypatch)
    target = _slot(OLD)
    _used(monkeypatch, False)
    assert login.sync({}, 1) == "take"
    store.record |= {**_record(FARTHER, renewer="other-machine"), "account": THIRD_ACCOUNT}
    assert login.sync({}, 1) == "take"
    assert _held(target) == _without_renewal(FARTHER)
    assert [json.loads(path.read_text()) for path in _kept_aside()] == [
        {"grant": OLD, "account": ACCOUNT},
        {"grant": _without_renewal(FAR), "account": json.loads(OTHER_ACCOUNT)},
    ]


@pytest.mark.feature("master-login-former-login-kept-aside")
@pytest.mark.parametrize("claimed", [False, True], ids=["a live session reads the slot", "a live holder claimed it"])
@pytest.mark.parametrize(
    "here",
    [EARLIER, OLD, _without_renewal(EARLIER), _without_renewal(OLD)],
    ids=["working with its renewal key", "ended with its renewal key", "working without a key", "ended without a key"],
)
def test_under_a_live_session_of_the_machine_the_login_of_another_account_stays_until_that_session_is_gone(
    monkeypatch: pytest.MonkeyPatch, here: dict[str, object], claimed: bool
) -> None:
    _stored_of_another_account(monkeypatch)
    target = _slot(here)
    _used(monkeypatch, not claimed)
    monkeypatch.setattr(login, "holders", lambda folder: {"engineer@rig-1": 1} if claimed else {})
    assert login.sync({}, 1) == "another account, left alone"
    assert _held(target) == here
    assert _kept_aside() == []
    _used(monkeypatch, False)
    monkeypatch.setattr(login, "holders", lambda folder: {})
    assert login.sync({}, 1) == "take"
    assert _held(target) == _without_renewal(FAR)


@pytest.mark.feature("master-login-former-login-kept-aside")
@pytest.mark.parametrize("told", POD, ids=["hive service", "session"])
def test_the_keeper_of_a_cluster_pod_brings_a_slot_left_on_the_former_login_of_another_account_to_its_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], told: tuple[str, str]
) -> None:
    monkeypatch.setenv(*told)
    monkeypatch.setattr(login, "machine", lambda: "pod")
    store = _stored_of_another_account(monkeypatch, "workstation")
    target = _slot(OLD)
    asked = _native(monkeypatch, RENEWED)
    _used(monkeypatch, False)
    assert one_store.main({}) == 1
    assert login.tend({}, 1) == "take"
    assert _held(target) == _without_renewal(FAR)
    assert one_store.main({}) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("ok: slot 1: here ")
    assert (asked, store.claims, store.writes) == ([], 0, 0)


@pytest.mark.feature("master-login-former-login-kept-aside")
@pytest.mark.parametrize(
    ("former", "elsewhere", "stays"),
    [
        (OLD, _record(ANEW), False),
        (OLD, {}, True),
        (OLD, {**_record(ANEW), "refused": login.digest(ANEW)}, True),
        (OLD, _record(OLD), True),
        (UNDATED, _record(ANEW), True),
    ],
    ids=[
        "its account signed in anew",
        "no record holds its account",
        "the new sign in of its account was refused",
        "the record of its account holds no newer login",
        "saved without the end of its sign in",
    ],
)
def test_the_keeper_drops_a_login_kept_aside_only_once_its_sign_in_ended_and_its_account_signed_in_anew(
    monkeypatch: pytest.MonkeyPatch, former: dict[str, object], elsewhere: dict[str, str], stays: bool
) -> None:
    store = _stored_of_another_account(monkeypatch)

    def read(bao: object, path: str) -> tuple[dict[str, str], int]:
        found = store.record if path == RECORD else elsewhere if path == f"{RECORD}-3" else {}
        return dict(found), 1

    monkeypatch.setattr(openbao_kv, "read", read)
    _slot(former)
    _used(monkeypatch, False)
    assert login.tend({}, 1, now=DUE) == "take"
    assert login.tend({}, 1, now=899.0) == "current"
    assert len(_kept_aside()) == 1
    store.record |= {**_record(FARTHER, renewer="other-machine"), "account": OTHER_ACCOUNT}
    assert login.tend({}, 1, now=901.0) == "take"
    assert len(_kept_aside()) == 1
    assert login.tend({}, 1, now=901.0) == "current"
    assert bool(_kept_aside()) == stays


@pytest.mark.feature("master-login-former-login-kept-aside")
def test_removing_a_slot_removes_the_login_kept_aside_beside_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _stored_of_another_account(monkeypatch)
    _slot(OLD)
    _used(monkeypatch, False)
    assert login.sync({}, 1) == "take"
    assert len(_kept_aside()) == 1
    assert login.remove(1, None) == "otheratexample_com"
    assert _kept_aside() == []


SEATS = {"master@rig-1": 1, "slave@rig-1": 2}


@pytest.mark.feature("master-login-dead-sessions-move")
@pytest.mark.parametrize(
    ("here", "held", "used", "reading", "moves"),
    [
        (_without_renewal(OLD), SEATS, 1, 2, True),
        (_without_renewal(EARLIER), SEATS, 1, 2, False),
        (OLD, SEATS, 1, 2, False),
        (EARLIER, SEATS, 1, 2, False),
        (_without_renewal(OLD), {**SEATS, "engineer@rig-1": 3}, 1, 3, False),
        (_without_renewal(OLD), SEATS, 2, 2, False),
        (_without_renewal(OLD), SEATS, None, 2, False),
        (_without_renewal(OLD), SEATS, 1, 3, False),
        ({"accessToken": "undated-access", "refreshTokenExpiresAt": 900_000}, SEATS, 1, 2, False),
    ],
    ids=[
        "ended with no renewal key",
        "a session that still works",
        "ended with its renewal key",
        "working with its renewal key",
        "a worker holds the slot too",
        "not the slot the masters use now",
        "the slot the masters use now is not mirrored yet",
        "another session reads the slot unclaimed",
        "saved without the end of its access",
    ],
)
def test_masters_and_slaves_whose_login_ended_for_good_take_the_stored_login_of_another_account_and_are_noted(
    monkeypatch: pytest.MonkeyPatch,
    here: dict[str, object],
    held: dict[str, int],
    used: int | None,
    reading: int,
    moves: bool,
) -> None:
    _stored_of_another_account(monkeypatch)
    target = _slot(here)
    _used(monkeypatch, True)
    monkeypatch.setattr(login, "holders", lambda folder: held)
    monkeypatch.setattr(login, "readers", lambda: {1: reading})
    if used:
        login.keep_current({"slot": used, "account": "otheratexample_com"})
    assert login.sync({}, 1) == ("take" if moves else "another account, left alone")
    assert _held(target) == (_without_renewal(FAR) if moves else here)
    assert len(_kept_aside()) == int(moves)
    assert login.moved() == ({1: ["master@rig-1", "slave@rig-1"]} if moves else {})
    login.unnote(1)
    assert login.moved() == ({1: ["master@rig-1", "slave@rig-1"]} if moves else {})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    login.unnote(1)
    assert login.moved() == {}


@pytest.mark.feature("master-login-one-store")
def test_the_sync_command_refuses_without_a_store(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    _slot(NEW)
    assert claude_login.main(["--master", "--sync"], {}) == 1
    assert "OPENBAO_URL and OPENBAO_TOKEN are not set" in capsys.readouterr().err


@pytest.mark.feature("master-login-one-store")
def test_the_hive_keeper_tends_every_slot_that_holds_a_login_file(monkeypatch: pytest.MonkeyPatch) -> None:
    Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(NEW)
    _slot(None, 3)
    tended: list[int] = []
    monkeypatch.setattr(login, "tend", lambda environ, number: tended.append(number) or "current")
    monkeypatch.setattr(master_login_recovery, "_snapshot", (0.0, {}))
    master_login_recovery.refresh({})
    assert tended == [1]


@pytest.mark.feature("master-login-one-store")
def test_a_fault_on_one_slot_leaves_the_keeper_pass_to_the_other_slots(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Store(monkeypatch, _record(NEW, renewer="workstation"))
    for number in (1, 2, 3):
        _slot(NEW, number)

    def tend(environ: Mapping[str, str], number: int) -> str:
        if number == 2:
            raise PermissionError("read only folder")
        return "current"

    monkeypatch.setattr(login, "tend", tend)
    assert login.tend_all({}) == {1: "current", 2: "pass failed", 3: "current"}
    assert "slot 2" in capsys.readouterr().err


def _refused_slot(monkeypatch: pytest.MonkeyPatch, slugs: list[str]) -> tuple[Store, Mock, str]:
    marked = hashlib.sha256(b"new-access").hexdigest()[:12]
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), "refused": marked})
    inbox = Mock()
    monkeypatch.setattr(inbox_store, "connect", Mock(return_value=inbox))
    monkeypatch.setattr(login_schedule, "running", lambda: slugs, raising=False)
    monkeypatch.setattr(scope, "member", lambda environ=None: "")
    monkeypatch.setattr(login, "tend_all", lambda environ: {})
    monkeypatch.setattr(master_login_recovery, "_snapshot", (0.0, {}))
    monkeypatch.setattr(master_login_recovery, "_told", set[str](), raising=False)
    return store, inbox.send, marked


@pytest.mark.feature("master-login-one-store")
def test_the_keeper_tells_the_front_door_of_each_swarm_of_a_refused_login_under_one_id_however_often_it_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, item, marked = _refused_slot(monkeypatch, ["rig", "lab"])
    master_login_recovery.refresh({})
    master_login_recovery.refresh({})
    assert [call.args[:2] for call in item.call_args_list] == [("swarm", "master@rig"), ("swarm", "master@lab")]
    first = [call.kwargs["item_id"] for call in item.call_args_list]
    assert len(set(first)) == 2
    assert all(call.kwargs["ref"].startswith("inbox-escalation:") for call in item.call_args_list)
    text = item.call_args.args[2]
    assert "slot 1 (masteratexample_com)" in text and marked in text
    assert "--master --renew --slot 1" in text
    assert not any(key in text for key in ("new-access", "new-renewal"))
    monkeypatch.setattr(master_login_recovery, "_told", set[str]())
    item.side_effect = inbox_store.DuplicateItem("sent before")
    master_login_recovery.refresh({})
    master_login_recovery.refresh({})
    assert [call.kwargs["item_id"] for call in item.call_args_list] == first * 2


@pytest.mark.feature("master-login-one-store")
def test_the_keeper_counts_a_refused_login_as_told_only_once_a_swarm_got_the_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slugs: list[str] = []
    _, item, _ = _refused_slot(monkeypatch, slugs)
    master_login_recovery.refresh({})
    assert item.call_count == 0
    slugs.append("rig")
    for _ in range(2):
        master_login_recovery.refresh({})
    assert item.call_count == 1


@pytest.mark.feature("master-login-one-store")
def test_a_hive_member_and_a_mark_of_another_login_tell_nobody_and_an_undelivered_item_is_sent_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, item, marked = _refused_slot(monkeypatch, ["rig"])
    monkeypatch.setattr(scope, "member", lambda environ=None: "hive-member")
    master_login_recovery.refresh({})
    monkeypatch.setattr(scope, "member", lambda environ=None: "")
    store.record["refused"] = "0123456789ab"
    master_login_recovery.refresh({})
    assert item.call_count == 0
    store.record["refused"] = marked
    item.side_effect = [inbox_store.InboxError("offline"), None]
    for _ in range(3):
        master_login_recovery.refresh({})
    assert item.call_count == 2
    assert "not delivered to rig: offline" in capsys.readouterr().err


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize(
    ("record", "local", "fault"),
    [
        (_record(FAR, renewer="workstation"), FAR, one_store.KEY_HELD),
        (
            _record(FAR, renewer="workstation"),
            {key: value for key, value in FAR.items() if key != "refreshToken"},
            "",
        ),
        (_record(NEW, renewer="other-machine"), NEW, one_store.KEY_HELD),
        (_record(NEW, renewer="other-machine"), EMPTIED, one_store.EMPTIED),
        (_record(RENEWED, renewer="other-machine"), SHORT, one_store.ENDED),
        ({}, FAR, ""),
    ],
)
def test_the_live_check_names_the_slot_that_breaks_the_one_login_rule(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    record: dict[str, str],
    local: dict[str, object],
    fault: str,
) -> None:
    Store(monkeypatch, record)
    _slot(local)
    assert one_store.fault(record, local, ENDED) == fault
    assert one_store.main({}) == int(bool(fault))
    printed = capsys.readouterr().out
    assert printed.startswith("FAIL: slot 1: here " if fault else "ok: slot 1: here ")
    assert not any(key in printed for key in ("new-access", "new-renewal", "renewed-access"))


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize(
    ("used", "code", "opening", "ending"),
    [(False, 0, "ended: slot 1: here ", "no session on it"), (True, 1, "FAIL: slot 1: here ", "under a live session")],
)
def test_the_live_check_never_calls_a_login_ok_whose_access_ended(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    used: bool,
    code: int,
    opening: str,
    ending: str,
) -> None:
    Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    _used(monkeypatch, used)
    assert one_store.main({}) == code
    printed = capsys.readouterr().out.rstrip()
    assert printed.startswith(opening)
    assert printed.endswith(ending)


@pytest.mark.feature("master-login-one-store")
def test_the_live_check_passes_a_machine_with_no_stored_login(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Store(monkeypatch, _record(NEW))
    assert one_store.main({}) == 0
    assert capsys.readouterr().out == one_store.NONE + "\n"


@pytest.mark.feature("master-login-order-by-dates")
def test_a_login_saved_without_its_sign_in_end_is_ordered_by_its_access_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    undated: dict[str, object] = {key: value for key, value in RENEWED.items() if key != "refreshTokenExpiresAt"}
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(undated)
    assert login.after(undated, NEW) is True
    assert login.after(NEW, undated) is False
    assert login.sync({}, 1) == "publish"
    assert store.grant() == undated
    assert login.restore(_record(NEW, renewer="workstation"), target) is False
    assert _held(target) == undated


@pytest.mark.feature("master-login-one-store")
def test_taking_the_stored_login_keeps_what_else_the_login_file_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(EMPTIED)
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: EMPTIED, "mcpOAuth": {"server": "kept"}}))
    assert login.sync({}, 1) == "take"
    assert json.loads((target / login.CREDENTIALS).read_text()) == {login.GRANT: SHORT, "mcpOAuth": {"server": "kept"}}


@pytest.mark.feature("master-login-one-store")
def test_a_record_that_cannot_be_read_changes_nothing_and_is_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(OLD)

    def sealed(bao: object, path: str) -> tuple[dict[str, str], int]:
        raise openbao_kv.OpenBaoError(503, "sealed")

    monkeypatch.setattr(openbao_kv, "read", sealed)
    assert login.sync({}, 1) == "record not read"
    assert login.tend({}, 1, now=DUE) == "record not read"
    assert claude_login.main(["--master", "--sync", "--slot", "1", "--read"], {}) == 1
    assert "record not read" in capsys.readouterr().out
    assert _held(target) == OLD
    assert store.writes == 0


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize(
    ("arguments", "code"),
    [(["--master", "--read"], 2), (["--sync"], 2), (["--master", "--sync", "--slot", "9"], 2)],
)
def test_the_sync_command_refuses_a_reading_without_a_sync_a_sync_without_master_and_a_slot_out_of_range(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], code: int
) -> None:
    Store(monkeypatch, _record(NEW))
    try:
        found = claude_login.main(arguments, {})
    except SystemExit as stopped:
        found = stopped.code
    assert found == code


KEYLESS: dict[str, object] = {key: value for key, value in RENEWED.items() if key != "refreshToken"}
STRAY: dict[str, object] = {"accessToken": "stray-access", "expiresAt": 9_000_000_000_000}


def _keeper(
    monkeypatch: pytest.MonkeyPatch, renewed: dict[str, object] | None
) -> list[tuple[str, str, dict[str, object]]]:
    """Claude Code as the keeper starts it: it finds a login in its login folder and leaves the renewed one there,
    or, refused, the same login with both keys blank. Returns its config folder, login folder and login of each start."""
    seen: list[tuple[str, str, dict[str, object]]] = []

    def rejected(environ: Mapping[str, str], account: str) -> bool:
        folder = Path(environ[login.SELECTORS[1]])
        found = _held(folder)
        seen.append((environ[login.SELECTORS[0]], str(folder), found))
        left = renewed or {**found, "accessToken": "", "refreshToken": "", "expiresAt": 0}
        (folder / login.CREDENTIALS).write_text(json.dumps({login.GRANT: left}))
        return renewed is None

    monkeypatch.setattr(native_login, "rejected", rejected)
    return seen


def _own(number: int = 1) -> Path:
    return login.root(number) / login.RENEWING


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_slot_folder_never_holds_the_renewal_key_on_the_renewer_or_under_a_record_that_names_none() -> None:
    target = _slot(None)
    assert login.restore(_record(NEW, renewer="workstation"), target) is True
    assert _held(target) == SHORT
    assert login.restore(_record({**NEW, "expiresAt": 3000}), target) is True
    assert "refreshToken" not in _held(target)


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_the_keeper_renews_the_whole_stored_login_in_a_folder_of_its_own_and_the_slot_never_holds_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    seen = _keeper(monkeypatch, RENEWED)
    assert login.tend({}, 1, now=DUE) == "take"
    assert seen == [(str(_own()), str(_own()), NEW)]
    assert store.grant() == RENEWED
    assert _held(target) == KEYLESS
    assert not (_own() / login.CREDENTIALS).exists()
    assert login.tend({}, 1, now=DUE) == "current"
    assert len(seen) == 1


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_the_keeper_renews_though_the_login_file_of_the_slot_holds_something_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(STRAY)
    seen = _keeper(monkeypatch, RENEWED)
    login.tend({}, 1, now=DUE)
    assert [found for _, _, found in seen] == [NEW]
    assert store.grant() == RENEWED


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_renewal_the_record_did_not_take_is_published_by_the_next_pass_before_anything_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    _own().mkdir(parents=True)
    (_own() / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    (_own() / login.CREDENTIALS).write_text(json.dumps({login.GRANT: RENEWED}))
    seen = _keeper(monkeypatch, None)
    assert login.tend({}, 1, now=DUE) == "take"
    assert store.grant() == RENEWED
    assert _held(target) == KEYLESS
    assert seen == []
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_renewed_login_stays_in_the_keepers_folder_and_no_key_is_sent_until_the_record_holds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    seen = _keeper(monkeypatch, RENEWED)

    def down(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        if "grant" in change(dict(store.record)):
            raise openbao_kv.OpenBaoError(0, "down")
        return store.update(bao, path, change)

    monkeypatch.setattr(openbao_kv, "update", down)
    login.tend({}, 1, now=DUE)
    assert _held(_own()) == RENEWED
    assert store.grant() == NEW
    assert login.tend({}, 1, now=ENDED) == "not published"
    assert len(seen) == 1
    monkeypatch.setattr(openbao_kv, "update", store.update)
    assert login.tend({}, 1, now=ENDED) == "take"
    assert store.grant() == RENEWED
    assert len(seen) == 1
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_key_refused_in_the_keepers_folder_is_marked_in_the_record_and_never_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    seen = _keeper(monkeypatch, None)
    assert login.tend({}, 1, now=ENDED) == "current"
    assert login.marked(store.record)
    assert store.grant() == NEW
    assert _held(target) == SHORT
    assert not (_own() / login.CREDENTIALS).exists()
    assert login.tend({}, 1, now=ENDED) == "current"
    assert len(seen) == 1


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_recovery_takes_the_stored_login_without_its_key_and_no_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="other-machine"))
    target = _slot(EMPTIED)
    assert login.recover(target, {}) is True
    assert _held(target) == SHORT
    assert (store.claims, store.leases) == (0, 0)


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_the_wait_for_a_running_renewal_sees_one_in_the_keepers_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    _slot(SHORT)
    lock = _own() / login.REFRESH_LOCK
    lock.mkdir(parents=True)
    waits: list[float] = []

    def renewal_ends(seconds: float) -> None:
        waits.append(seconds)
        lock.rmdir()

    monkeypatch.setattr(login.time, "sleep", renewal_ends)
    login.await_renewal()
    assert len(waits) == 1
    login.await_renewal()
    assert len(waits) == 1


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_slot_that_still_holds_a_key_publishes_its_newer_login_and_loses_the_key_at_the_next_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(OLD, renewer="workstation"))
    target = _slot(NEW)
    assert login.sync({}, 1) == "publish"
    assert store.grant() == NEW
    assert login.sync({}, 1) == "take"
    assert _held(target) == SHORT
    assert login.sync({}, 1) == "current"
    assert store.grant() == NEW


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_the_live_check_fails_a_slot_that_holds_the_renewal_key_of_a_stored_login() -> None:
    assert one_store.fault(_record(NEW, renewer="workstation"), NEW, 0.0) == one_store.KEY_HELD
    assert one_store.fault(_record(NEW, renewer="workstation"), SHORT, 0.0) == ""
    assert one_store.fault({}, NEW, 0.0) == ""


SOONER: dict[str, object] = {**RENEWED, "refreshTokenExpiresAt": 899_000}
LATER: dict[str, object] = {**ANEW, "accessToken": "later-access", "expiresAt": 30_000_000}
SOONER_KEYLESS: dict[str, object] = {key: value for key, value in SOONER.items() if key != "refreshToken"}


def _unplaced(number: int = 1) -> list[dict[str, object]]:
    return [json.loads(path.read_text())["grant"] for path in sorted(login.root(number).glob("unplaced-login-*.json"))]


@pytest.mark.feature("master-login-renewed-login-replaces-its-own")
def test_a_renewed_login_whose_sign_in_ends_sooner_replaces_the_login_it_came_from_and_its_key_is_sent_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    seen = _keeper(monkeypatch, SOONER)
    assert login.tend({}, 1, now=DUE) == "take"
    assert store.grant() == SOONER
    assert _held(target) == SOONER_KEYLESS
    assert not (_own() / login.CREDENTIALS).exists()
    assert login.tend({}, 1, now=DUE + login.REQUEST_S) == "current"
    assert [found for _, _, found in seen] == [NEW]
    assert [row["event"] for row in master_login_history.rows(login.root(1), 1)] == ["refresh", "restored"]
    assert _unplaced() == []


@pytest.mark.feature("master-login-renewed-login-replaces-its-own")
def test_a_renewed_login_whose_sign_in_ends_sooner_waits_in_the_keepers_folder_for_a_store_that_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    seen = _keeper(monkeypatch, SOONER)

    def down(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        if "grant" in change(dict(store.record)):
            raise openbao_kv.OpenBaoError(0, "down")
        return store.update(bao, path, change)

    monkeypatch.setattr(openbao_kv, "update", down)
    login.tend({}, 1, now=DUE)
    assert login.tend({}, 1, now=ENDED + login.REQUEST_S) == "not published"
    assert _held(_own()) == SOONER
    monkeypatch.setattr(openbao_kv, "update", store.update)
    assert login.tend({}, 1, now=ENDED + login.REQUEST_S) == "take"
    assert store.grant() == SOONER
    assert len(seen) == 1
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-renewed-login-replaces-its-own")
def test_a_slot_of_another_machine_takes_a_renewed_login_whose_sign_in_ends_sooner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Store(monkeypatch, _record(SOONER, renewer="workstation"))
    _on(monkeypatch, tmp_path, "automation")
    target = _slot(SHORT)
    assert login.sync({}, 1) == "take"
    assert _held(target) == SOONER_KEYLESS
    assert login.restore(_record(NEW, renewer="workstation"), target) is False
    assert _held(target) == SOONER_KEYLESS


@pytest.mark.feature("master-login-renewed-login-replaces-its-own")
@pytest.mark.parametrize(
    ("lease", "kept"),
    [
        ({"renewer": "workstation"}, LATER),
        ({"renewer": "automation", "asked": f"{int(DUE) - 200}:1:0a0b0c0d"}, ANEW),
    ],
    ids=["nothing was asked", "another machine asked"],
)
def test_a_login_the_keeper_cannot_place_is_kept_beside_the_slot_and_named_and_the_stored_one_goes_on(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    lease: dict[str, str],
    kept: dict[str, object],
) -> None:
    store = Store(monkeypatch, {**_record(ANEW), **lease})
    _slot(SHORT)
    _own().mkdir(parents=True)
    (_own() / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    (_own() / login.CREDENTIALS).write_text(json.dumps({login.GRANT: RENEWED}))
    _keeper(monkeypatch, LATER)
    login.tend({}, 1, now=DUE)
    assert store.grant() == kept
    assert _unplaced() == [RENEWED]
    assert not (_own() / login.CREDENTIALS).exists()
    said = capsys.readouterr().err
    assert str(login.root(1) / "unplaced-login-") in said
    assert "renewed-" not in said
    login.remove(1, None)
    assert _unplaced() == []


@pytest.mark.feature("master-login-renewed-login-replaces-its-own")
@pytest.mark.parametrize("gone", ["the store does not answer", "the login file of the slot", "the record"])
def test_a_renewed_login_not_stored_yet_outlives_a_store_a_slot_file_or_a_record_that_is_gone(
    monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    lease = {"asked": f"{int(DUE) - 200}:1:0a0b0c0d"}
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), **lease})
    target = _slot(SHORT)
    _own().mkdir(parents=True)
    (_own() / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    (_own() / login.CREDENTIALS).write_text(json.dumps({login.GRANT: SOONER}))
    seen = _keeper(monkeypatch, None)

    def sealed(bao: object, path: str) -> tuple[dict[str, str], int]:
        raise openbao_kv.OpenBaoError(503, "sealed")

    if gone.startswith("the store"):
        monkeypatch.setattr(openbao_kv, "read", sealed)
        assert login.tend({}, 1, now=DUE) == "not published"
        assert _held(_own()) == SOONER
    elif gone.startswith("the login file"):
        (target / login.CREDENTIALS).unlink()
        login.tend({}, 1, now=DUE)
        assert store.grant() == SOONER
    else:
        store.record.clear()
        assert login.tend({}, 1, now=DUE) == "current"
        assert _unplaced() == [SOONER]
        assert store.record == {}
    assert seen == []


@pytest.mark.feature("master-login-renewed-login-replaces-its-own")
def test_a_slot_login_with_a_key_of_its_own_is_kept_beside_the_slot_before_the_stored_one_replaces_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Store(monkeypatch, _record(ANEW, renewer="workstation"))
    target = _slot(NEW)
    assert login.sync({}, 1) == "take"
    assert _held(target) == _without_renewal(ANEW)
    assert _unplaced() == [NEW]
    assert str(login.root(1) / "unplaced-login-") in capsys.readouterr().err
    assert login.sync({}, 1) == "current"
    assert _unplaced() == [NEW]


@pytest.mark.feature("master-login-renewed-login-replaces-its-own")
def test_the_keeper_tells_the_front_door_once_of_a_login_it_could_not_place(monkeypatch: pytest.MonkeyPatch) -> None:
    store, item, _ = _refused_slot(monkeypatch, ["rig"])
    store.record["refused"] = ""
    _slot(SHORT)
    (login.root(1) / "unplaced-login-7.json").write_text(json.dumps({"grant": RENEWED, "account": ACCOUNT}))
    master_login_recovery.refresh({})
    master_login_recovery.refresh({})
    assert [call.args[:2] for call in item.call_args_list] == [("swarm", "master@rig")]
    text = item.call_args.args[2]
    assert "slot 1 (masteratexample_com)" in text and "unplaced-login-7.json" in text
    assert "renewed-" not in text


def _launch(monkeypatch: pytest.MonkeyPatch, renewed: dict[str, object] | None) -> list[dict[str, object]]:
    """A launch check on slot 1 that the service answers only on the renewed login, beside Claude Code as the keeper
    starts it. Returns each login the keeper's Claude Code was started on."""
    sent: list[dict[str, object]] = []

    def rejected(environ: Mapping[str, str], account: str) -> bool:
        folder = Path(environ[login.SELECTORS[1]])
        if folder != _own():
            return _held(folder) != KEYLESS
        sent.append(_held(folder))
        if renewed is not None:
            (folder / login.CREDENTIALS).write_text(json.dumps({login.GRANT: renewed}))
        return False

    monkeypatch.setattr(native_login, "rejected", rejected)
    monkeypatch.setattr(native_login, "check", lambda environ, account: dict(native_login.PROOF))
    monkeypatch.setattr(claude_ai, "session", lambda environ, target, found: {login.SELECTORS[1]: str(target)})
    return sent


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_launch_on_a_stored_login_nobody_renewed_in_time_lets_one_keeper_pass_renew_it_and_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    sent = _launch(monkeypatch, RENEWED)
    assert login.checked(target, {}, "masteratexample_com") is True
    assert sent == [NEW]
    assert store.grant() == RENEWED
    assert _held(target) == KEYLESS
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_launch_takes_the_outcome_of_a_renewal_another_pass_has_under_way_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    under_way = f"{int(time.time())}:{os.getpid() + 1}:0a0b0c0d"
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), "asked": under_way})
    target = _slot(SHORT)
    sent = _launch(monkeypatch, RENEWED)
    waits: list[float] = []

    def the_other_pass_publishes(seconds: float) -> None:
        waits.append(seconds)
        store.record = _record(RENEWED, renewer="workstation")

    monkeypatch.setattr(login.time, "sleep", the_other_pass_publishes)
    assert login.checked(target, {}, "masteratexample_com") is True
    assert sent == []
    assert len(waits) == 1
    assert _held(target) == KEYLESS


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_launch_waits_for_no_renewal_of_a_login_whose_key_was_refused_or_whose_request_was_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marked = hashlib.sha256(b"new-access").hexdigest()[:12]
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), "refused": marked})
    target = _slot(SHORT)
    sent = _launch(monkeypatch, None)
    waits: list[float] = []
    monkeypatch.setattr(login.time, "sleep", waits.append)
    assert login.checked(target, {}, "masteratexample_com") is False
    assert sent == []
    store.record = _record(NEW, renewer="workstation")
    assert login.checked(target, {}, "masteratexample_com") is False
    assert sent == [NEW]
    assert waits == []
    assert _held(target) == SHORT


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_fault_of_the_keeper_pass_is_named_and_stops_no_launch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    _launch(monkeypatch, RENEWED)
    answers = native_login.rejected

    def no_room(environ: Mapping[str, str], account: str) -> bool:
        if Path(environ[login.SELECTORS[1]]) == _own():
            raise OSError("no room")
        return answers(environ, account)

    monkeypatch.setattr(native_login, "rejected", no_room)
    assert login.checked(target, {}, "masteratexample_com") is False
    assert "master login slot 1 was not tended: no room" in capsys.readouterr().err
    assert _held(target) == SHORT


@pytest.mark.feature("master-login-key-in-keeper-folder")
@pytest.mark.parametrize("told", POD, ids=["hive service", "session"])
def test_a_launch_in_a_cluster_pod_sends_no_key_for_a_stored_login_that_ended(
    monkeypatch: pytest.MonkeyPatch, told: tuple[str, str]
) -> None:
    monkeypatch.setenv(*told)
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    target = _slot(SHORT)
    sent = _launch(monkeypatch, RENEWED)
    assert login.checked(target, {}, "masteratexample_com") is False
    assert sent == []
    assert (store.claims, store.leases) == (0, 0)


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_pass_leaves_the_login_a_request_under_way_was_started_on_in_the_keepers_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    under_way = f"{int(DUE)}:{os.getpid() + 1}:0a0b0c0d"
    Store(monkeypatch, {**_record(NEW, renewer="workstation"), "asked": under_way})
    _slot(SHORT)
    _own().mkdir(parents=True)
    (_own() / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    (_own() / login.CREDENTIALS).write_text(json.dumps({login.GRANT: NEW}))
    seen = _keeper(monkeypatch, RENEWED)
    assert login.tend({}, 1, now=DUE + 1) == "current"
    assert seen == []
    assert _held(_own()) == NEW
    assert login.tend({}, 1, now=DUE + login.REQUEST_S) == "take"
    assert len(seen) == 1
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_removing_a_slot_takes_the_login_out_of_the_keepers_folder_and_a_renewal_that_ends_later_stores_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    monkeypatch.setattr(openbao_kv, "merge", lambda bao, path, entries, stale=(): store.record.clear())
    removed: list[str] = []

    def answered_after_the_removal(environ: Mapping[str, str], account: str) -> bool:
        folder = Path(environ[login.SELECTORS[1]])
        removed.append(login.remove(1, _bao(store)))
        assert not (folder / login.CREDENTIALS).exists()
        (folder / login.CREDENTIALS).write_text(json.dumps({login.GRANT: RENEWED}))
        return False

    monkeypatch.setattr(native_login, "rejected", answered_after_the_removal)
    login.tend({}, 1, now=DUE)
    assert removed == ["masteratexample_com"]
    assert store.record == {}
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-key-in-keeper-folder")
@pytest.mark.parametrize("emptied", ["before the pass reads the record", "between its read and its write"])
def test_a_renewal_that_ends_while_its_slot_is_being_removed_brings_no_login_back_into_the_emptied_record(
    monkeypatch: pytest.MonkeyPatch, emptied: str
) -> None:
    store = Store(monkeypatch, _record(NEW, renewer="workstation"))
    _slot(SHORT)
    answered: list[str] = []

    def answered_while_the_slot_is_removed(environ: Mapping[str, str], account: str) -> bool:
        folder = Path(environ[login.SELECTORS[1]])
        (folder / login.CREDENTIALS).write_text(json.dumps({login.GRANT: RENEWED}))
        answered.append(emptied)
        if emptied.startswith("before"):
            store.record.clear()
        return False

    def emptied_first(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        if answered:
            store.record.clear()
        return store.update(bao, path, change)

    monkeypatch.setattr(native_login, "rejected", answered_while_the_slot_is_removed)
    monkeypatch.setattr(openbao_kv, "update", emptied_first)
    monkeypatch.setattr(openbao_kv, "merge", lambda bao, path, entries, stale=(): store.record.clear())
    login.tend({}, 1, now=DUE)
    assert answered == [emptied]
    assert store.record == {}
    login.remove(1, _bao(store))
    assert store.record == {}
    assert not (_own() / login.CREDENTIALS).exists()


@pytest.mark.feature("master-login-key-in-keeper-folder")
def test_a_launch_waits_for_no_outcome_of_a_request_whose_key_the_service_already_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marked = hashlib.sha256(b"new-access").hexdigest()[:12]
    refused = f"{int(time.time())}:{os.getpid() + 1}:0a0b0c0d"
    store = Store(monkeypatch, {**_record(NEW, renewer="workstation"), "asked": refused, "refused": marked})
    target = _slot(SHORT)
    sent = _launch(monkeypatch, None)
    waits: list[float] = []

    def waited(seconds: float) -> None:
        waits.append(seconds)
        store.record.pop("asked", None)

    monkeypatch.setattr(login.time, "sleep", waited)
    assert login.checked(target, {}, "masteratexample_com") is False
    assert sent == []
    assert waits == []
