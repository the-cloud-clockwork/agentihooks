import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import claude_login, openbao_kv, openbao_step
from scripts import master_claude_login as login
from tests.renewing_machine import renewing_machine  # noqa: F401


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login, "MANAGED", tmp_path / "absent-managed-settings")
    monkeypatch.setenv(login.SLOT_ENV, "2")
    return login.root(2)


@pytest.fixture
def provenance() -> Any:
    return importlib.import_module("scripts.master_login_provenance")


def _target(folder: Path, expires: int = 2000, refresh: bool = True) -> Path:
    target = folder / "claude"
    target.mkdir(parents=True, exist_ok=True)
    grant: dict[str, Any] = {"accessToken": "synthetic-access", "expiresAt": expires}
    if refresh:
        grant["refreshToken"] = "synthetic-refresh"
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "synthetic@example.test"}}))
    return target


def _deps(tmp_path: Path, code: int = 0) -> claude_login.Deps:
    rendered = tmp_path / "rendered"
    rendered.mkdir(exist_ok=True)
    (rendered / "settings.json").write_text("{}")
    return claude_login.Deps(
        console=openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: False),
        run=lambda argv, env: SimpleNamespace(returncode=code),
        render=lambda profile: rendered,
    )


@pytest.mark.feature("master-login-provenance-passive")
def test_existing_publication_contract_stays_exact(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _target(isolated)
    monkeypatch.setattr(openbao_kv, "read", lambda *args: ({}, 0))
    merge = Mock()
    monkeypatch.setattr(openbao_kv, "_call", merge)
    assert login.publish(cast(openbao_kv.OpenBao, "bao"), target, 4) is True
    entries = merge.call_args.args[2]["data"]
    assert set(entries) == {"grant", "account", "epoch", "generation", "renewer"}
    assert entries["epoch"] == "4"
    assert entries["generation"] == "2000"
    assert json.loads(entries["grant"])["refreshToken"] == "synthetic-refresh"
    assert merge.call_args.args[:2] == ("bao", login.creds(2))


@pytest.mark.feature("master-login-provenance-passive")
def test_legacy_read_is_unknown_and_creates_nothing(isolated: Path, provenance: Any) -> None:
    record = provenance.read(isolated, now=2)
    assert record == {
        "login_completed_at": None,
        "login_epoch": None,
        "publication_result": "unknown",
        "publication_at": None,
        "publication_epoch": None,
        "publication_generation": None,
        "recovery_result": "unknown",
        "recovery_at": None,
        "recovery_store_result": "unknown",
        "recovery_store_at": None,
        "recovery_epoch": None,
        "recovery_generation": None,
        "recovery_forced": None,
        "access_expires_at": None,
        "expiry_class": "unknown",
        "refresh_expiry_class": "unknown",
    }
    assert not isolated.exists()


@pytest.mark.parametrize(
    "now,expected", [(1.999, "cached_access_valid"), (2, "cached_access_expired"), (3, "cached_access_expired")]
)
@pytest.mark.feature("master-login-provenance-passive")
def test_expiry_uses_only_cached_access_metadata(isolated: Path, provenance: Any, now: float, expected: str) -> None:
    provenance.publication(isolated, "published", 4, 2000)
    record = provenance.read(isolated, now=now)
    assert record["access_expires_at"] == 2000
    assert record["expiry_class"] == expected
    assert record["refresh_expiry_class"] == "unknown"


@pytest.mark.feature("master-login-provenance-passive")
def test_completion_is_durable_before_the_store_prompt(
    isolated: Path, provenance: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provenance.time, "time", lambda: 123.5)

    def store(*args: Any) -> None:
        record = provenance.read(isolated)
        assert record["login_completed_at"] == 123.5
        assert record["login_epoch"] == 1
        assert record["publication_result"] == "pending"

    monkeypatch.setattr(openbao_step, "target", store)
    assert claude_login.master(False, {}, _deps(tmp_path), 2) == 0
    record = provenance.read(isolated)
    assert record["publication_result"] == "disabled"
    assert record["publication_at"] == 123.5
    assert record["publication_epoch"] == 1
    assert record["access_expires_at"] is None


@pytest.mark.parametrize("code", [1, 7])
@pytest.mark.feature("master-login-provenance-passive")
def test_failed_login_preserves_previous_provenance(
    isolated: Path, provenance: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    provenance.completed(isolated, 9)
    before = provenance.read(isolated)
    monkeypatch.setattr(openbao_step, "target", Mock(side_effect=AssertionError("store called")))
    assert claude_login.master(False, {}, _deps(tmp_path, code), 2) == code
    assert provenance.read(isolated) == before


@pytest.mark.feature("master-login-provenance-passive")
def test_store_refusal_keeps_successful_completion(
    isolated: Path, provenance: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.openbao_step import StoreRefused

    monkeypatch.setattr(openbao_step, "target", Mock(side_effect=StoreRefused("synthetic refusal")))
    assert claude_login.master(True, {}, _deps(tmp_path), 2) == 1
    record = provenance.read(isolated)
    assert record["login_completed_at"] is not None
    assert record["publication_result"] == "store_refused"
    assert record["publication_epoch"] == 1
    assert "synthetic refusal" not in json.dumps(record)


@pytest.mark.parametrize(
    "stored,refresh,result,changed",
    [
        ({}, True, "published", True),
        (
            {
                "grant": json.dumps({"accessToken": "kept", "refreshToken": "kept", "expiresAt": 3000}),
                "epoch": "8",
                "generation": "3000",
            },
            True,
            "superseded",
            False,
        ),
        ({}, False, "missing_refresh", False),
    ],
)
@pytest.mark.feature("master-login-provenance-passive")
def test_publication_records_each_existing_outcome(
    isolated: Path,
    provenance: Any,
    monkeypatch: pytest.MonkeyPatch,
    stored: dict[str, str],
    refresh: bool,
    result: str,
    changed: bool,
) -> None:
    monkeypatch.setattr(provenance.time, "time", lambda: 100)
    target = _target(isolated, refresh=refresh)
    monkeypatch.setattr(openbao_kv, "read", lambda *args: (stored, 0))
    merge = Mock()
    monkeypatch.setattr(openbao_kv, "_call", merge)
    assert login.publish(cast(openbao_kv.OpenBao, "bao"), target, 4) is changed
    record = provenance.read(isolated, now=1)
    assert record["publication_result"] == result
    assert record["publication_at"] == 100
    assert record["publication_epoch"] == 4
    assert record["publication_generation"] == 2000
    assert record["access_expires_at"] == 2000
    assert merge.call_count == int(changed)
    assert "synthetic" not in json.dumps(record)


@pytest.mark.parametrize("operation", ["read", "_call"])
@pytest.mark.feature("master-login-provenance-passive")
def test_publication_failure_records_only_a_fixed_result(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    target = _target(isolated)
    monkeypatch.setattr(openbao_kv, "read", lambda *args: ({}, 0))
    monkeypatch.setattr(openbao_kv, operation, Mock(side_effect=openbao_kv.OpenBaoError(503, "synthetic-secret-error")))
    with pytest.raises(openbao_kv.OpenBaoError):
        login.publish(cast(openbao_kv.OpenBao, "bao"), target, 4)
    record = provenance.read(isolated)
    assert record["publication_result"] == "failed"
    assert record["publication_epoch"] == 4
    assert record["publication_generation"] == 2000
    assert "synthetic" not in json.dumps(record)


@pytest.mark.parametrize(
    "case",
    [
        ({}, False, "missing", False, 2000),
        (
            {
                "grant": json.dumps(
                    {"accessToken": "synthetic-access", "refreshToken": "synthetic-refresh", "expiresAt": 2000}
                ),
                "account": "{}",
                "epoch": "8",
                "generation": "2000",
            },
            False,
            "identical",
            False,
            2000,
        ),
        (
            {"grant": json.dumps({"expiresAt": 1000}), "account": "{}", "epoch": "8", "generation": "1000"},
            False,
            "local_newer",
            False,
            2000,
        ),
        (
            {"grant": json.dumps({"expiresAt": 3000}), "account": "{}", "epoch": "8", "generation": "3000"},
            False,
            "restored",
            True,
            3000,
        ),
        (
            {"grant": json.dumps({"expiresAt": 1000}), "account": "{}", "epoch": "8", "generation": "1000"},
            True,
            "local_newer",
            False,
            2000,
        ),
    ],
)
@pytest.mark.feature("master-login-provenance-passive")
def test_recovery_records_outcome_and_selected_metadata(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch, case: tuple[dict[str, str], bool, str, bool, int]
) -> None:
    stored, force, result, changed, expires = case
    monkeypatch.setattr(provenance.time, "time", lambda: 100)
    target = _target(isolated, refresh=False)
    assert login.restore(stored, target, force=force) is changed
    record = provenance.read(isolated)
    assert record["recovery_result"] == result
    assert record["recovery_at"] == 100
    assert record["recovery_epoch"] == (8 if stored else None)
    assert record["recovery_generation"] == (int(stored["generation"]) if stored else None)
    assert record["recovery_forced"] is force
    assert record["access_expires_at"] == (expires if stored else None)
    assert "synthetic" not in json.dumps(record)


@pytest.mark.feature("master-login-provenance-passive")
def test_slot_completion_resets_only_its_own_previous_metadata(isolated: Path, provenance: Any) -> None:
    other = login.root(1)
    provenance.completed(other, 7)
    provenance.publication(other, "published", 7, 5000)
    before = provenance.read(other)
    provenance.completed(isolated, 1)
    provenance.publication(isolated, "published", 1, 2000)
    provenance.recovery(isolated, "restored", 1, 2000, 2000, True)
    provenance.completed(isolated, 2)
    record = provenance.read(isolated)
    assert record["login_epoch"] == 2
    assert record["publication_result"] == "pending"
    assert record["publication_generation"] is None
    assert record["recovery_result"] == "unknown"
    assert record["access_expires_at"] is None
    assert provenance.read(other) == before


@pytest.mark.feature("master-login-provenance-passive")
def test_an_old_publication_cannot_replace_a_new_login(isolated: Path, provenance: Any) -> None:
    provenance.completed(isolated, 5)
    before = provenance.read(isolated)
    provenance.publication(isolated, "published", 4, 2000)
    assert provenance.read(isolated) == before


@pytest.mark.feature("master-login-provenance-passive")
def test_removing_a_slot_invalidates_its_provenance(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _target(isolated)
    provenance.completed(isolated, 1)
    monkeypatch.setattr(login, "holders", lambda folder: {})
    login.remove(2, None)
    assert provenance.read(isolated)["login_completed_at"] is None


@pytest.mark.feature("master-login-provenance-passive")
def test_passive_command_reads_only_its_sidecar_before_any_gate(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.routing import native_login

    provenance.completed(isolated, 4)
    provenance.publication(isolated, "published", 4, 2000)
    forbidden = Mock(side_effect=AssertionError("passive command performed active work"))
    for name in ("login_account", "logins", "stored", "checked", "recover", "_read", "publish", "build", "slot"):
        monkeypatch.setattr(login, name, forbidden)
    monkeypatch.setattr(native_login, "check", forbidden)
    monkeypatch.setattr(openbao_step, "target", forbidden)
    monkeypatch.setattr(openbao_kv, "from_env", forbidden)
    monkeypatch.setattr(openbao_kv, "read", forbidden)
    monkeypatch.setattr(claude_login, "setup_token", forbidden)
    original = Path.read_text

    def only_sidecar(path: Path, *args: Any, **kwargs: Any) -> str:
        assert path == isolated / provenance.FILENAME
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", only_sidecar)
    assert claude_login.main(["--provenance", "2"], environ={}) == 0
    output = capsys.readouterr().out
    record = json.loads(output)
    assert output == json.dumps(record, sort_keys=True) + "\n"
    assert record["slot"] == 2
    assert record["publication_result"] == "published"
    assert record["login_epoch"] == 4
    forbidden.assert_not_called()


@pytest.mark.parametrize("number", [0, -1, 9])
@pytest.mark.feature("master-login-provenance-passive")
def test_passive_command_rejects_an_invalid_slot_without_reading(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, number: int, capsys: pytest.CaptureFixture[str]
) -> None:
    forbidden = Mock(side_effect=AssertionError("invalid slot read"))
    monkeypatch.setattr(login, "root", forbidden)
    assert claude_login.main(["--provenance", str(number)], environ={}) == 2
    assert login.SLOT_RANGE.format(number=number, cap=login.MAX_SLOTS) in capsys.readouterr().err
    forbidden.assert_not_called()


@pytest.mark.parametrize(
    "contents",
    [
        "{",
        "[]",
        '{"login_completed_at":"synthetic-secret","publication_result":"synthetic-secret","unexpected":"synthetic-secret"}',
    ],
)
@pytest.mark.feature("master-login-provenance-passive")
def test_malformed_or_unallowlisted_metadata_is_never_printed(isolated: Path, provenance: Any, contents: str) -> None:
    isolated.mkdir(parents=True)
    (isolated / provenance.FILENAME).write_text(contents)
    record = provenance.read(isolated)
    assert record["login_completed_at"] is None
    assert record["publication_result"] == "unknown"
    assert "synthetic" not in json.dumps(record)


@pytest.mark.feature("master-login-provenance-passive")
def test_publication_and_recovery_updates_preserve_each_other(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provenance.time, "time", lambda: 101)
    provenance.completed(isolated, 3)
    provenance.publication(isolated, "published", 3, 2000)
    provenance.recovery(isolated, "restored", 2, 1000, 1000, True)
    record = provenance.read(isolated)
    assert record["login_epoch"] == 3
    assert record["publication_result"] == "published"
    assert record["publication_epoch"] == 3
    assert record["publication_generation"] == 2000
    assert record["recovery_epoch"] == 2
    assert record["recovery_generation"] == 1000
    assert record["access_expires_at"] == 1000
    assert (isolated / provenance.FILENAME).stat().st_mode & 0o777 == 0o600


@pytest.mark.feature("master-login-provenance-passive")
@pytest.mark.parametrize("choice,result", [("none", "unconfigured"), ("ok", "loaded"), ("error", "failed")])
def test_recovery_store_result_survives_an_empty_restore(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch, choice: str, result: str
) -> None:
    monkeypatch.setattr(provenance.time, "time", lambda: 102)
    monkeypatch.setenv(login.SLOT_ENV, "1")
    reader = Mock(return_value=({}, 0))
    if choice == "error":
        reader.side_effect = openbao_kv.OpenBaoError(503, "synthetic-store-error")
    monkeypatch.setattr(openbao_kv, "read", reader)
    bao = None if choice == "none" else cast(openbao_kv.OpenBao, "bao")
    assert login.stored(bao, 2) == {}
    assert login.restore({}, isolated / "claude", force=True) is False
    record = provenance.read(isolated)
    assert record["recovery_store_result"] == result
    assert record["recovery_store_at"] == 102
    assert record["recovery_result"] == "missing"
    assert reader.call_count == int(choice != "none")
    assert "synthetic" not in json.dumps(record)


@pytest.mark.feature("master-login-provenance-passive")
def test_unconfigured_publication_preserves_the_observed_access_expiry(isolated: Path, provenance: Any) -> None:
    provenance.publication(isolated, "published", 4, 2000)
    assert login.keep(None, isolated / "claude", 4) is False
    record = provenance.read(isolated, now=1)
    assert record["publication_result"] == "unconfigured"
    assert record["publication_epoch"] == 4
    assert record["publication_generation"] is None
    assert record["access_expires_at"] == 2000
    assert record["expiry_class"] == "cached_access_valid"


@pytest.mark.feature("master-login-provenance-passive")
def test_a_failed_restore_records_metadata_without_exception_text(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _target(isolated)
    monkeypatch.setattr(login, "_write", Mock(side_effect=OSError("synthetic-secret-error")))
    with pytest.raises(OSError):
        login.restore(
            {"grant": '{"expiresAt":3000}', "account": "{}", "epoch": "8", "generation": "3000"}, target, force=True
        )
    record = provenance.read(isolated)
    assert record["recovery_result"] == "failed"
    assert record["recovery_epoch"] == 8
    assert record["recovery_generation"] == 3000
    assert record["recovery_forced"] is True
    assert "synthetic" not in json.dumps(record)


@pytest.mark.feature("master-login-provenance-passive")
def test_a_sidecar_symlink_is_never_followed(isolated: Path, provenance: Any, tmp_path: Path) -> None:
    isolated.mkdir(parents=True)
    source = tmp_path / "synthetic-private-record"
    source.write_text('{"login_completed_at":42}')
    (isolated / provenance.FILENAME).symlink_to(source)
    assert provenance.read(isolated)["login_completed_at"] is None
    provenance.completed(isolated, 3)
    assert not (isolated / provenance.FILENAME).is_symlink()
    assert source.read_text() == '{"login_completed_at":42}'


@pytest.mark.feature("master-login-provenance-passive")
@pytest.mark.parametrize("value", [True, False, -1, "synthetic-secret", float("nan"), float("inf"), -(2**54), 2**54])
def test_numeric_metadata_rejects_non_numbers_and_unsafe_ranges(isolated: Path, provenance: Any, value: Any) -> None:
    isolated.mkdir(parents=True)
    fields = {key: value for key in provenance.NUMBERS}
    fields["recovery_forced"] = "synthetic-secret"
    (isolated / provenance.FILENAME).write_text(json.dumps(fields))
    record = provenance.read(isolated)
    assert all(record[key] is None for key in provenance.NUMBERS)
    assert record["recovery_forced"] is None
    assert record["expiry_class"] == "unknown"


@pytest.mark.feature("master-login-provenance-passive")
def test_read_uses_the_current_clock_without_a_cached_time(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    provenance.publication(isolated, "published", 1, 2000)
    monkeypatch.setattr(provenance.time, "time", lambda: 1)
    assert provenance.read(isolated)["expiry_class"] == "cached_access_valid"
    monkeypatch.setattr(provenance.time, "time", lambda: 2)
    assert provenance.read(isolated)["expiry_class"] == "cached_access_expired"


@pytest.mark.feature("master-login-provenance-passive")
def test_zero_expiry_stays_unknown(isolated: Path, provenance: Any) -> None:
    provenance.publication(isolated, "missing_refresh", 0)
    record = provenance.read(isolated)
    assert record["publication_epoch"] == 0
    assert record["publication_generation"] is None
    assert record["expiry_class"] == "unknown"
    provenance.recovery(isolated, "missing")
    record = provenance.read(isolated)
    assert record["recovery_epoch"] is None
    assert record["recovery_generation"] is None
    assert record["recovery_forced"] is False


@pytest.mark.feature("master-login-provenance-passive")
def test_failed_atomic_publication_keeps_the_old_record_and_removes_temporary_files(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    provenance.completed(isolated, 1)
    before = (isolated / provenance.FILENAME).read_bytes()
    existing = set(isolated.iterdir())
    sync = Mock(side_effect=OSError("synthetic-disk-error"))
    monkeypatch.setattr(provenance.os, "fsync", sync)
    with pytest.raises(OSError):
        provenance.completed(isolated, 2)
    assert (isolated / provenance.FILENAME).read_bytes() == before
    assert set(isolated.iterdir()) == existing
    sync.assert_called_once()


@pytest.mark.feature("master-login-provenance-passive")
def test_a_slot_lock_serializes_metadata_updates(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    import threading
    from concurrent.futures import ThreadPoolExecutor

    provenance.completed(isolated, 1)
    entered = threading.Event()
    real_lock = fcntl.flock

    def lock(descriptor: Any, operation: int) -> None:
        entered.set()
        real_lock(descriptor, operation)

    with (isolated / "provenance.lock").open("a+") as held:
        real_lock(held, fcntl.LOCK_EX)
        monkeypatch.setattr(provenance.fcntl, "flock", lock)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(provenance.publication, isolated, "published", 1, 2000)
            try:
                assert entered.wait(10)
                assert not future.done()
                assert provenance.read(isolated)["publication_result"] == "pending"
            finally:
                real_lock(held, fcntl.LOCK_UN)
            future.result(timeout=10)
    assert provenance.read(isolated)["publication_result"] == "published"


@pytest.mark.feature("master-login-provenance-passive")
@pytest.mark.parametrize("number", [1, login.MAX_SLOTS])
def test_passive_command_accepts_boundary_slots(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], number: int
) -> None:
    assert claude_login.main(["--provenance", str(number)], environ={}) == 0
    assert json.loads(capsys.readouterr().out)["slot"] == number


@pytest.mark.feature("master-login-provenance-passive")
def test_passive_command_help_names_the_slot(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        claude_login.main(["--help"], environ={})
    assert result.value.code == 0
    assert "--provenance SLOT" in capsys.readouterr().out


@pytest.mark.feature("master-login-provenance-passive")
def test_removed_slot_rejects_delayed_publication_from_any_previous_claim(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _target(isolated)
    provenance.completed(isolated, 1)
    login._write(isolated / login.OWNER, {"epoch": 9})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    login.remove(2, None)
    before = provenance.read(isolated)
    for epoch in (1, 8, 9):
        provenance.publication(isolated, "published", epoch, 2000)
        assert provenance.read(isolated) == before
    provenance.recovery(isolated, "restored", 10, 3000, 3000)
    provenance.publication(isolated, "published", 10, 3000)
    assert provenance.read(isolated)["publication_epoch"] == 10
    provenance.completed(isolated, 11)
    assert provenance.read(isolated)["login_epoch"] == 11


@pytest.mark.feature("master-login-provenance-passive")
@pytest.mark.parametrize("force", [False, True])
def test_missing_and_identical_restore_preserve_force(isolated: Path, provenance: Any, force: bool) -> None:
    target = _target(isolated, refresh=False)
    assert login.restore({}, target, force=force) is False
    assert provenance.read(isolated)["recovery_forced"] is force
    stored = {"grant": json.dumps(login._read(target / login.CREDENTIALS)[login.GRANT])}
    assert login.restore(stored, target, force=force) is False
    record = provenance.read(isolated)
    assert record["recovery_result"] == "identical"
    assert record["recovery_forced"] is force
    assert record["recovery_epoch"] is None


@pytest.mark.feature("master-login-provenance-passive")
def test_restore_without_cached_expiry_preserves_unknown_metadata(isolated: Path, provenance: Any) -> None:
    target = _target(isolated)
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {}}))
    stored = {"grant": '{"accessToken":"synthetic","refreshToken":"synthetic"}', "account": "{}"}
    assert login.restore(stored, target, force=True) is True
    record = provenance.read(isolated)
    assert record["recovery_epoch"] is None
    assert record["recovery_generation"] is None
    assert record["access_expires_at"] is None
    assert record["expiry_class"] == "unknown"


@pytest.mark.feature("master-login-provenance-passive")
@pytest.mark.parametrize("value", [0, 2**53])
def test_numeric_metadata_accepts_safe_boundaries(isolated: Path, provenance: Any, value: int) -> None:
    isolated.mkdir(parents=True)
    (isolated / provenance.FILENAME).write_text(json.dumps(dict.fromkeys(provenance.NUMBERS, value)))
    record = provenance.read(isolated)
    assert all(record[key] == value for key in provenance.NUMBERS)


@pytest.mark.feature("master-login-provenance-passive")
def test_metadata_directory_is_private(isolated: Path, provenance: Any) -> None:
    import os

    before = os.umask(0)
    try:
        provenance.completed(isolated, 1)
    finally:
        os.umask(before)
    assert isolated.stat().st_mode & 0o777 == 0o700


@pytest.mark.feature("master-login-provenance-passive")
def test_atomic_replace_stays_on_the_slot_filesystem(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    replace = Path.replace
    replaced = Mock()

    def same_filesystem(source: Path, target: Path) -> Path:
        assert source.parent == isolated
        assert target == isolated / provenance.FILENAME
        replaced()
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", same_filesystem)
    provenance.completed(isolated, 1)
    replaced.assert_called_once()


@pytest.mark.feature("master-login-provenance-passive")
def test_removal_and_publication_take_the_same_slot_lock(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    provenance.completed(isolated, 1)
    expected = (isolated / "provenance.lock").stat().st_ino
    locked = Mock()

    def shared_lock(stream: Any, operation: int) -> None:
        assert Path(stream.name).stat().st_ino == expected
        assert operation == fcntl.LOCK_EX
        locked()

    monkeypatch.setattr(provenance.fcntl, "flock", shared_lock)
    provenance.publication(isolated, "published", 1, 2000)
    provenance.clear(isolated)
    provenance.clear(isolated)
    assert locked.call_count == 3


@pytest.mark.feature("master-login-provenance-passive")
@pytest.mark.parametrize("removed", [False, True])
def test_stale_completion_preserves_newer_or_removed_provenance(isolated: Path, provenance: Any, removed: bool) -> None:
    provenance.completed(isolated, 9)
    if removed:
        provenance.clear(isolated, 9)
    before = provenance.read(isolated)
    provenance.completed(isolated, 8)
    assert provenance.read(isolated) == before


@pytest.mark.feature("master-login-provenance-passive")
@pytest.mark.parametrize("already_removed", [False, True])
def test_removal_preserves_the_highest_recorded_epoch(isolated: Path, provenance: Any, already_removed: bool) -> None:
    provenance.completed(isolated, 9)
    if already_removed:
        provenance.clear(isolated, 9)
    provenance.clear(isolated, 1)
    before = provenance.read(isolated)
    provenance.publication(isolated, "published", 9, 2000)
    assert provenance.read(isolated) == before
    provenance.publication(isolated, "published", 10, 3000)
    assert provenance.read(isolated)["publication_epoch"] == 10


@pytest.mark.feature("master-login-provenance-passive")
def test_removing_unknown_history_accepts_the_first_publication(isolated: Path, provenance: Any) -> None:
    isolated.mkdir(parents=True)
    provenance.clear(isolated)
    provenance.publication(isolated, "published", 1, 2000)
    assert provenance.read(isolated)["publication_epoch"] == 1


@pytest.mark.feature("master-login-provenance-passive")
def test_removing_a_legacy_slot_does_not_invent_an_owner_epoch(
    isolated: Path, provenance: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _target(isolated)
    monkeypatch.setattr(login, "holders", lambda folder: {})
    login.remove(2, None)
    provenance.publication(isolated, "published", 1, 2000)
    assert provenance.read(isolated)["publication_epoch"] == 1
