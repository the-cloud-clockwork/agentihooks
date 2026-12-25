"""A master keeps the hive's current claude ai login slot until its week is spent, then takes the next number with room."""

import json
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from scripts import master_claude_login as login
from scripts import master_logins, openbao_kv
from scripts.hive import daemon, registry
from scripts.routing import claude_ai, native_login
from tests.store_double import StoreDouble

WORKER = "AH_CC_TOKEN_workeratexample_com"
NAMED = {1: "oneatexample_com", 2: "twoatexample_com", 3: "threeatexample_com"}
TWO = {"slot": 2, "account": "twoatexample_com"}
THREE = {"slot": 3, "account": "threeatexample_com"}
HIVE = "machine"


@pytest.fixture(autouse=True)
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    for name in (login.SLOT_ENV, login.ORDER_ENV, "AGENTIHOOKS_HIVE_POD_IDENTITY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    return tmp_path / "ah"


@pytest.fixture
def rendered(tmp_path: Path) -> Path:
    out = tmp_path / "profiles" / "master" / "claude"
    out.mkdir(parents=True)
    (out / "settings.json").write_text("{}")
    (out / login.CONFIG).write_text("{}")
    return out


@pytest.fixture
def redis() -> Any:
    return StoreDouble()


def _stored(*numbers: int) -> None:
    for number in numbers:
        home = login.home(number)
        home.mkdir(parents=True)
        email = NAMED[number].replace("at", "@", 1).replace("_", ".")
        (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": email}}))
        (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": email}}))


def _used(monkeypatch: pytest.MonkeyPatch, week: Mapping[int, float], five: float = 0.0) -> None:
    read = {NAMED[number]: used for number, used in week.items()}
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (five, read.get(account, 0.0), now))


def _launched(rendered: Path) -> int:
    environ = {"AGENTIHOOKS_AGENT_NAME": "master@rig-1", "CLAUDE_CONFIG_DIR": str(rendered), WORKER: "x"}
    target, _ = login.prepare(environ, rendered.parent)
    login.release(target, environ)
    return login._number(target)


def _beat(redis: Any) -> dict[str, Any]:
    daemon.beat(redis, HIVE)
    record = registry.show(redis, HIVE)
    assert record is not None
    return record


@pytest.mark.feature("master-login-current-slot")
@pytest.mark.parametrize(("used", "number"), [(80.0, 2), (97.9, 2), (98.0, 3), (100.0, 3)])
def test_a_master_keeps_the_current_slot_until_98_percent_of_its_week_is_used(
    rendered: Path, monkeypatch: pytest.MonkeyPatch, used: float, number: int
) -> None:
    _stored(1, 2, 3)
    login.keep_current(TWO)
    _used(monkeypatch, {1: 0.0, 2: used, 3: 10.0})
    assert _launched(rendered) == number


@pytest.mark.feature("master-login-current-slot")
def test_the_next_slot_is_the_next_number_with_room_and_wraps_round(
    rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(1, 2, 3)
    login.keep_current(TWO)
    _used(monkeypatch, {1: 0.0, 2: 98.0, 3: 90.0})
    assert _launched(rendered) == 3
    _used(monkeypatch, {1: 90.0, 2: 98.0, 3: 98.0})
    assert _launched(rendered) == 1


@pytest.mark.feature("master-login-current-slot")
def test_a_five_hour_window_at_one_percent_left_moves_no_master(
    rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(1, 2, 3)
    login.keep_current(TWO)
    _used(monkeypatch, {1: 0.0, 2: 80.0, 3: 10.0}, five=99.0)
    assert _launched(rendered) == 2
    assert master_logins.left(NAMED[2], 1.0) == 20.0


@pytest.mark.feature("master-login-current-slot")
def test_a_login_that_failed_its_check_is_passed_over_and_the_current_slot_stays(
    rendered: Path, monkeypatch: pytest.MonkeyPatch, redis: Any
) -> None:
    _stored(1, 2, 3)
    login.keep_current(TWO)
    _used(monkeypatch, {1: 0.0, 2: 80.0, 3: 10.0})
    login.mark_failed(2)
    assert _launched(rendered) == 3
    assert _beat(redis)[daemon.CURRENT_LOGIN] == TWO
    monkeypatch.setattr(login, "failed", lambda number: False)
    assert _launched(rendered) == 2


@pytest.mark.feature("master-login-current-slot")
@pytest.mark.parametrize(("used", "number"), [(80.0, 2), (98.0, 3)])
def test_the_claude_ai_route_takes_the_same_slot_as_a_master(
    rendered: Path, monkeypatch: pytest.MonkeyPatch, used: float, number: int
) -> None:
    _stored(1, 2, 3)
    login.keep_current(TWO)
    _used(monkeypatch, {1: 0.0, 2: used, 3: 92.0})
    monkeypatch.setattr(native_login, "check", lambda *_args, **_kwargs: dict(native_login.PROOF))
    environ = {"AGENTIHOOKS_AGENT_NAME": "s-1", "CLAUDE_CONFIG_DIR": str(rendered)}
    assert claude_ai.prepare(environ, rendered.parent)[2] == number


@pytest.mark.feature("master-login-current-slot")
def test_the_hive_record_carries_the_current_slot_and_lists_the_logins_from_it(
    monkeypatch: pytest.MonkeyPatch, redis: Any
) -> None:
    _stored(1, 2, 3)
    monkeypatch.setenv(login.ORDER_ENV, "two@example.com")
    _used(monkeypatch, {1: 0.0, 2: 80.0, 3: 10.0})
    record = _beat(redis)
    assert record[daemon.CURRENT_LOGIN] == TWO
    assert [row["slot"] for row in record["master_logins"]] == [2, 3, 1]
    assert record["master_login"] == {"claude": NAMED[2]}
    _used(monkeypatch, {1: 0.0, 2: 98.0, 3: 10.0})
    record = _beat(redis)
    assert record[daemon.CURRENT_LOGIN] == THREE
    assert [row["slot"] for row in record["master_logins"]] == [3, 1, 2]


@pytest.mark.feature("master-login-current-slot")
def test_a_hive_never_returns_to_a_slot_whose_week_starts_again(monkeypatch: pytest.MonkeyPatch, redis: Any) -> None:
    _stored(1, 2, 3)
    monkeypatch.setenv(login.ORDER_ENV, "two@example.com")
    _used(monkeypatch, {1: 0.0, 2: 98.0, 3: 10.0})
    assert _beat(redis)[daemon.CURRENT_LOGIN] == THREE
    _used(monkeypatch, {1: 0.0, 2: 0.0, 3: 60.0})
    assert _beat(redis)[daemon.CURRENT_LOGIN] == THREE


@pytest.mark.feature("master-login-current-slot")
def test_a_launch_follows_the_slot_the_hive_shares(rendered: Path, monkeypatch: pytest.MonkeyPatch, redis: Any) -> None:
    _stored(1, 2, 3)
    _used(monkeypatch, {1: 0.0, 2: 80.0, 3: 10.0})
    login.keep_current({"slot": 1, "account": NAMED[1]})
    registry.beat(redis, HIVE, {daemon.CURRENT_LOGIN: TWO})
    assert _launched(rendered) == 1
    _beat(redis)
    assert _launched(rendered) == 2


@pytest.mark.feature("master-login-current-slot")
def test_a_record_that_was_deleted_takes_the_slot_this_machine_kept(
    monkeypatch: pytest.MonkeyPatch, redis: Any
) -> None:
    _stored(1, 2, 3)
    login.keep_current(THREE)
    _used(monkeypatch, {1: 0.0, 2: 0.0, 3: 60.0})
    assert _beat(redis)[daemon.CURRENT_LOGIN] == THREE


@pytest.mark.feature("master-login-current-slot")
def test_a_pod_with_an_older_reading_never_writes_the_old_slot_back(
    monkeypatch: pytest.MonkeyPatch, redis: Any
) -> None:
    _stored(1, 2, 3)
    _used(monkeypatch, {1: 0.0, 2: 80.0, 3: 10.0})
    registry.beat(redis, HIVE, {daemon.CURRENT_LOGIN: TWO})
    show = registry.show
    held = show(redis, HIVE)
    registry.beat(redis, HIVE, {daemon.CURRENT_LOGIN: THREE})
    monkeypatch.setattr(registry, "show", lambda client, hive_id: held)
    daemon.beat(redis, HIVE)
    record = show(redis, HIVE)
    assert record is not None and record[daemon.CURRENT_LOGIN] == THREE


@pytest.mark.feature("master-login-current-slot")
def test_a_current_login_missing_from_the_inventory_moves_nothing(monkeypatch: pytest.MonkeyPatch, redis: Any) -> None:
    _stored(1, 3)
    _used(monkeypatch, {1: 0.0, 3: 10.0})
    registry.beat(redis, HIVE, {daemon.CURRENT_LOGIN: TWO})
    record = _beat(redis)
    assert record[daemon.CURRENT_LOGIN] == TWO
    assert [row["slot"] for row in record["master_logins"]] == [3, 1]


@pytest.mark.feature("master-login-current-slot")
@pytest.mark.parametrize(("listed", "kept"), [(True, "twoatexample_com"), (False, "newatexample_com")])
def test_another_login_in_the_current_slot_counts_only_once_no_pod_lists_the_old_one(listed: bool, kept: str) -> None:
    others = {"twoatexample_com"} if listed else {"oneatexample_com"}
    assert login.settle({1: NAMED[1], 2: "newatexample_com"}, TWO, others, 1.0) == {"slot": 2, "account": kept}


@pytest.mark.feature("master-login-current-slot")
def test_the_current_login_is_found_by_its_account_where_a_machine_numbers_it_otherwise() -> None:
    named = {1: "otheratexample_com", 2: "newatexample_com", 4: NAMED[2]}
    assert login.in_order(named, 1.0, TWO) == [4, 1, 2]
    assert login.settle(named, TWO, set(), 1.0) == TWO
    twice = {1: NAMED[2], 2: NAMED[2], 3: NAMED[3]}
    assert login.in_order(twice, 1.0, TWO) == [2, 3, 1]


@pytest.mark.feature("master-login-current-slot")
def test_with_every_login_spent_the_current_slot_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    _used(monkeypatch, {1: 98.0, 2: 99.0, 3: 100.0})
    assert login.settle(NAMED, TWO, set(), 1.0) == TWO
    assert login.in_order(NAMED, 1.0, TWO) == [2, 3, 1]


@pytest.mark.feature("master-login-current-slot")
def test_no_stored_login_keeps_no_current_slot(redis: Any) -> None:
    assert login.settle({}, {}, set(), 1.0) == {}
    assert daemon.CURRENT_LOGIN not in _beat(redis)
    assert login.kept() == {}


@pytest.mark.feature("master-login-current-slot")
def test_the_pod_that_holds_the_current_login_is_listed_first(monkeypatch: pytest.MonkeyPatch, redis: Any) -> None:
    from scripts.hive import pod_owner

    login.keep_current(TWO)
    monkeypatch.setattr(daemon.pod_identity, "name", lambda: "pod-0")
    monkeypatch.setattr(pod_owner, "siblings", lambda client, hive_id: ["pod-1"])
    rows = [{"harness": "claude", "account": NAMED[number], "slot": number} for number in (3, 1)]
    held = [{"harness": "claude", "account": NAMED[number], "slot": number, "member": "pod-1"} for number in (2, 3)]
    registry.beat(redis, HIVE, {"master_logins": held})
    merged = daemon._pod_logins(redis, HIVE, rows)
    assert [(row["member"], row["slot"]) for row in merged] == [("pod-1", 2), ("pod-0", 3), ("pod-0", 1), ("pod-1", 3)]


@pytest.mark.feature("master-login-current-slot")
def test_the_operator_order_skips_a_name_that_is_no_account_and_is_empty_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert login.preferred() == {}
    monkeypatch.setenv(login.ORDER_ENV, ",two@example.com")
    assert login.preferred() == {NAMED[2]: 0}


@pytest.mark.feature("master-login-current-slot")
def test_with_no_login_here_the_active_slot_is_the_current_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(login.SLOT_ENV, "3")
    assert login.current({}, {}) == 3


@pytest.mark.feature("master-login-current-slot")
def test_the_current_slot_is_kept_on_a_machine_without_a_home_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "missing" / "ah")
    login.keep_current(TWO)
    assert login.kept() == TWO


@pytest.mark.feature("master-login-current-slot")
def test_a_claim_tells_whether_another_process_holds_the_slot(tmp_path: Path) -> None:
    assert login._claim(tmp_path, "master@a-1", 10, lambda _: True, 0) == (1, False)
    assert login._claim(tmp_path, "master@b-1", 11, lambda _: True, 0) == (2, True)


@pytest.mark.feature("master-login-current-slot")
def test_a_refusal_names_every_holder_of_a_slot(rendered: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _stored(1)
    _used(monkeypatch, {1: 0.0})
    for name in ("master@rig-1", "master@b-1"):
        login._claim(login.root(1), name, os.getppid(), login._alive, 0)
    with pytest.raises(login.LoginRefused) as refused:
        _launched(rendered)
    assert str(refused.value) == login.ALL_HELD.format(held=f"{NAMED[1]} by master@b-1, master@rig-1")


@pytest.mark.feature("master-login-current-slot")
def test_a_login_only_its_stored_copy_holds_is_judged_by_its_own_week(
    rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = {"grant": '{"refreshToken": "two"}', "account": '{"emailAddress": "two@example.com"}'}
    monkeypatch.setattr(login, "stored", lambda bao, number=None: copy if number == 2 else {})
    _used(monkeypatch, {2: 99.0})
    with pytest.raises(login.LoginRefused) as refused:
        _launched(rendered)
    assert str(refused.value) == login.ALL_HELD.format(held=f"{NAMED[2]} drained")


@pytest.mark.feature("master-login-current-slot")
def test_a_failed_login_with_room_is_still_tried_after_the_reserved_primary(
    rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stored(1, 2)
    monkeypatch.setenv(login.ORDER_ENV, "one@example.com")
    _used(monkeypatch, {1: 99.0, 2: 10.0})
    login.mark_failed(2)
    assert login.in_order({1: NAMED[1], 2: NAMED[2]}, 1.0) == [1, 2]
    assert _launched(rendered) == 2


@pytest.mark.feature("master-login-current-slot")
@pytest.mark.parametrize("launch", [login.launch_claude, login.launch_token])
def test_a_master_start_moved_off_a_spent_fable_week_says_so_in_its_route_report(
    rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launch: Callable[..., None]
) -> None:
    from scripts import claude_quota_balancer as quota
    from scripts.hive import account_slots

    _stored(1)
    empty = quota.QuotaWindow()
    spent = quota.ProbeResult(
        NAMED[1], "allowed", "NORMAL", 80, empty, empty, quota.QuotaWindow(100, int(time.time()) + 3600)
    )
    credential = quota.Credential(f"AH_CC_TOKEN_{NAMED[1]}", "fixture")
    executed = list[list[str]]()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(quota, "cached_observations", lambda **_: [(time.time(), spent)])
    monkeypatch.setattr(
        quota, "select_master_credential", lambda *_, **__: quota.RouteDecision(credential, spent, "cache")
    )
    monkeypatch.setattr(login, "prepare_launch", lambda *_: (login.home(1), NAMED[1]))
    monkeypatch.setattr(account_slots, "execute", lambda harness, account, env, invoke, **_: invoke(dict(env)))
    monkeypatch.setattr(login.os, "execvpe", lambda binary, argv, env: executed.append(argv))
    environ = {
        "AGENTIHOOKS_AGENT_NAME": "master@rig-1",
        "AGENTIHOOKS_HOME": str(tmp_path / "ah"),
        "CLAUDE_CONFIG_DIR": str(rendered),
        WORKER: "x",
    }
    report = tmp_path / "route"
    launch("/opt/claude", ["--model", "fable"], environ, str(report))
    assert executed[0][-2:] == ["--model", "opus"]
    assert "model_swap=fable to opus: Fable week exhausted; reset " in report.read_text()
