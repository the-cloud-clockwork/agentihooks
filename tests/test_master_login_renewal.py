"""A master login slot signs in again in a private folder while a master holds it.

A stand in native `claude` on the path signs in, answers the status and the probe as its plan says. The OpenBao record
is a dictionary. No test opens a real page or reaches a service.
"""

import fcntl
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scripts import claude_login, master_login_browser, openbao_kv, openbao_step
from scripts import master_claude_login as login
from scripts import master_login_renewal as renewal
from scripts.master_login_browser import Outcome
from tests.renewing_machine import renewing_machine  # noqa: F401

pytestmark = pytest.mark.unit

SLOT = 2
EMAIL, ACCOUNT = "holder@example.com", "holderatexample_com"
STATE = "state-of-this-request"
LINK = f"https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1%2Fcallback&state={STATE}"
OLD: dict[str, object] = {
    "accessToken": "old-access",
    "refreshToken": "old-renewal",
    "refreshTokenExpiresAt": 900_000,
    "expiresAt": 5000,
}
NEW: dict[str, object] = {
    "accessToken": "new-access",
    "refreshToken": "new-renewal",
    "refreshTokenExpiresAt": 86_400_000,
    "expiresAt": 9000,
}
KEYLESS: dict[str, object] = {key: value for key, value in NEW.items() if key != "refreshToken"}
SECRETS = (STATE, "new-access", "new-renewal", "old-access", "old-renewal")
RUN_OUT = {"type": "result", "is_error": True, "api_error_status": 429}
REFUSED = {"type": "result", "is_error": True, "api_error_status": 401}

NATIVE = r"""#!{python}
import json, os, subprocess, sys, time
from pathlib import Path

root = Path({root!r})
plan = json.loads((root / "plan.json").read_text())
args, home = sys.argv[1:], Path(os.environ["CLAUDE_CONFIG_DIR"])
with (root / "calls").open("a") as calls:
    print(json.dumps(dict(args=args, home=str(home), env=sorted(os.environ))), file=calls)
if args[-2:] == ["auth", "login"]:
    print("If the browser didn't open, visit:", plan["link"], flush=True)
    if plan["opens"] and "BROWSER" in os.environ:
        subprocess.run([os.environ["BROWSER"], plan["link"]], check=True)
        until = time.monotonic() + 20
        while not (root / "clicked").exists() and time.monotonic() < until:
            time.sleep(0.02)
    if plan["hangs"]:
        time.sleep(60)
    if plan["grant"]:
        (home / ".credentials.json").write_text(json.dumps(dict(claudeAiOauth=plan["grant"])))
        (home / ".claude.json").write_text(json.dumps(dict(oauthAccount=dict(emailAddress=plan["email"]))))
    raise SystemExit(plan["code"])
if args[:2] == ["auth", "status"]:
    print(plan["status"])
    raise SystemExit(0)
print(json.dumps(plan["answer"]))
"""


@dataclass
class Native:
    root: Path
    plan: dict[str, Any] = field(
        default_factory=lambda: {
            "link": LINK,
            "opens": True,
            "hangs": False,
            "grant": NEW,
            "email": EMAIL,
            "code": 0,
            "status": "Login method: Claude Max account",
            "answer": {"type": "result", "is_error": False, "result": "OK"},
        }
    )
    outcome: Outcome = Outcome.SUCCESS
    clicks: list[tuple[str, str]] = field(default_factory=lambda: [])

    def set(self, **changes: object) -> None:
        self.plan |= changes
        (self.root / "plan.json").write_text(json.dumps(self.plan))

    def calls(self) -> list[dict[str, Any]]:
        path = self.root / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def click(self, link: str, account: str, environ: Mapping[str, str]) -> Outcome:
        self.clicks.append((link, account))
        if self.outcome is Outcome.SUCCESS:
            (self.root / "clicked").touch()
        return self.outcome


class Records:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.kept = {login.creds(SLOT): _record(OLD)}
        self.fails = ""
        monkeypatch.setattr(openbao_kv, "from_env", lambda environ, opener=None: self)
        monkeypatch.setattr(openbao_kv, "read", self.read)
        monkeypatch.setattr(openbao_kv, "merge", self.merge)
        monkeypatch.setattr(openbao_kv, "update", self.update)

    def update(self, bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        entries = dict(change(self.read(bao, path)[0]))
        return self.merge(bao, path, entries) if entries else 0

    def read(self, bao: object, path: str) -> tuple[dict[str, str], int]:
        if self.fails == "read":
            raise openbao_kv.OpenBaoError(503, "sealed")
        return dict(self.kept.get(path, {})), 1

    def merge(self, bao: object, path: str, entries: dict[str, str], stale: tuple[str, ...] = ()) -> int:
        if self.fails == "merge":
            raise openbao_kv.OpenBaoError(503, "sealed")
        if self.fails != "lost":
            self.kept[path] = {**self.kept.get(path, {}), **entries}
        if self.fails == "read back":
            self.fails = "read"
        return len(entries)


def _record(grant: Mapping[str, object]) -> dict[str, str]:
    return {
        "grant": json.dumps(grant),
        "account": json.dumps({"emailAddress": EMAIL}),
        "epoch": "1",
        "generation": str(grant["expiresAt"]),
        "renewer": "another-machine",
    }


@pytest.fixture(autouse=True)
def slot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login, "machine", lambda: "workstation")
    home = login.home(SLOT)
    home.mkdir(parents=True)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: OLD}))
    (home / login.CONFIG).write_text(json.dumps({"theme": "dark", login.ACCOUNT: {"emailAddress": EMAIL}}))
    with login._locked(login.root(SLOT)) as folder:  # pyright: ignore[reportPrivateUsage]
        login._claim(folder, "master@rig-1", os.getppid(), lambda pid: True, 0)  # pyright: ignore[reportPrivateUsage]
    from scripts import master_login_profiles as profiles

    data = tmp_path / "chrome"
    (data / "Default").mkdir(parents=True)
    (data / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": EMAIL, "name": "Synthetic"}}}})
    )
    monkeypatch.setattr(profiles, "_locations", lambda environ: [(data, "/bin/true")])
    selected = profiles.discover({})[0]
    profiles.completed(SLOT, selected, EMAIL, {})
    return login.root(SLOT)


@pytest.fixture(autouse=True)
def native(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Native:
    root = tmp_path / "native"
    root.mkdir()
    binary = root / "claude"
    binary.write_text(NATIVE.format(python=sys.executable, root=str(root)))
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", f"{root}{os.pathsep}{os.environ['PATH']}")
    found = Native(root)
    found.set()
    monkeypatch.setattr(master_login_browser, "authorize", found.click)
    return found


@pytest.fixture(autouse=True)
def records(monkeypatch: pytest.MonkeyPatch) -> Records:
    return Records(monkeypatch)


@pytest.fixture(autouse=True)
def shared_records(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.routing import login_clock_state as state

    shared = memory.open_bus(BusConfig(backend="memory")).state("clock")
    monkeypatch.setattr(state.swarm_store, "connect", lambda environ=None: SimpleNamespace(redis=None, slugs=list))
    monkeypatch.setattr(state.hive_state, "records", lambda redis, identity: shared)


@pytest.mark.feature("login-machine-chosen")
def test_an_unattended_renewal_waits_for_the_one_of_another_machine(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    from scripts.routing import login_clock_state as state

    with state.alone():
        _unchanged_by(slot, records, capfd, "another machine")
    assert native.calls() == []
    assert _renew() == 0


def _environ() -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], f"{login.TOKEN_PREFIX}{ACCOUNT}": "pool-token"}


def _console(tty: bool = False) -> openbao_step.Console:
    return openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: tty)


def _renew(*extra: str, tty: bool = False) -> int:
    return claude_login.main(["--master", "--renew", "--slot", str(SLOT), *extra], _environ(), console=_console(tty))


def _files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _grant(slot: Path) -> dict[str, object]:
    return json.loads((slot / "claude" / login.CREDENTIALS).read_text())[login.GRANT]


def _unchanged_by(
    slot: Path, records: Records, capfd: pytest.CaptureFixture[str], reason: str, tty: bool = False
) -> None:
    files, kept = _files(slot), json.dumps(records.kept)
    assert _renew(tty=tty) == 1
    assert (_files(slot), json.dumps(records.kept)) == (files, kept)
    assert not (slot / "renew").exists()
    out, err = capfd.readouterr()
    assert f"master login slot {SLOT} is unchanged: " in err
    assert reason in err
    assert not [secret for secret in SECRETS if secret in out + err]


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_held_slot_signs_in_again_and_its_holder_stays(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    owner = (slot / login.OWNER).read_bytes()
    assert _renew() == 0
    stored = records.kept[login.creds(SLOT)]
    assert json.loads(stored["grant"]) == NEW
    assert stored["renewer"] == "workstation"
    assert list(records.kept) == [login.creds(SLOT)]
    assert _grant(slot) == KEYLESS
    assert json.loads((slot / "claude" / login.CONFIG).read_text())["theme"] == "dark"
    assert (slot / login.OWNER).read_bytes() == owner
    assert login.holders(slot) == {"master@rig-1": os.getppid()}
    assert not (slot / "renew").exists()
    assert native.clicks == [(LINK, ACCOUNT)]
    out, err = capfd.readouterr()
    assert (
        out == f"master login slot 2 ({ACCOUNT}) signed in again, it ends 1970-01-02 00:00 UTC; "
        "saved in OpenBao, read back from its record; this slot runs on it\n"
    )
    assert not [secret for secret in SECRETS if secret in out + err]


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_native_claude_works_only_in_the_private_folder_and_gets_no_pool_token(slot: Path, native: Native) -> None:
    assert _renew() == 0
    calls = native.calls()
    assert [call["args"][0] for call in calls] == ["--settings", "auth", "-p"]
    assert {call["home"] for call in calls} == {str(slot / "renew" / "claude")}
    assert not [name for call in calls for name in call["env"] if name.startswith(login.TOKEN_PREFIX)]


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_usage_limit_is_an_answer_on_a_good_login(slot: Path, native: Native) -> None:
    native.set(answer=RUN_OUT)
    assert _renew() == 0
    assert _grant(slot) == KEYLESS


@pytest.mark.feature("master-login-renew-beside-sessions")
@pytest.mark.parametrize(
    ("plan", "reason"),
    [
        ({"email": "other@example.com"}, f"signed in to otheratexample_com and not to {ACCOUNT}"),
        ({"email": None}, f"signed in to no account and not to {ACCOUNT}"),
        ({"grant": None}, "left no login"),
        ({"code": 3}, "claude auth login exited 3"),
        ({"opens": False, "code": 1}, "opened no authorization link"),
        ({"link": f"https://claude.com.evil.example/oauth/authorize?state={STATE}"}, "opened no authorization link"),
        ({"status": "Login: Expired"}, "native Claude login is expired or missing"),
        ({"answer": REFUSED}, "the service gave no answer on the new login"),
        ({"answer": {"type": "system"}}, "the service gave no answer on the new login"),
        ({"grant": {**NEW, "refreshTokenExpiresAt": 900_000}}, "ends no later than the login it replaces"),
        ({"grant": {**NEW, "refreshTokenExpiresAt": 800_000}}, "ends no later than the login it replaces"),
        ({"grant": {"accessToken": "new-access", "expiresAt": 9000}}, "ends no later than the login it replaces"),
        ({"grant": {key: NEW[key] for key in NEW if key != "refreshToken"}}, "OpenBao did not take the new login"),
    ],
)
def test_a_login_that_fails_a_check_changes_nothing(
    slot: Path,
    native: Native,
    records: Records,
    capfd: pytest.CaptureFixture[str],
    plan: dict[str, object],
    reason: str,
) -> None:
    native.set(**plan)
    _unchanged_by(slot, records, capfd, reason)


@pytest.mark.feature("master-login-renew-beside-sessions")
@pytest.mark.parametrize("outcome", [outcome for outcome in Outcome if outcome is not Outcome.SUCCESS])
def test_every_other_outcome_of_the_browser_changes_nothing_and_is_named(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str], outcome: Outcome
) -> None:
    native.outcome = outcome
    _unchanged_by(slot, records, capfd, f"the browser authorization ended in {outcome}")
    assert [call["args"][-1] for call in native.calls()] == ["login"]


@pytest.mark.feature("master-login-renewal-clock")
@pytest.mark.parametrize("outcome", list(Outcome))
def test_each_try_leaves_its_time_and_its_result_and_names_when_a_person_is_needed(
    native: Native, monkeypatch: pytest.MonkeyPatch, outcome: Outcome
) -> None:
    monkeypatch.setattr(renewal.time, "time", lambda: 1_798_200_000.0)
    native.outcome = outcome
    assert renewal.last_try(SLOT) is None
    assert renewal.tried(SLOT) == "no renewal tried"
    good = outcome is Outcome.SUCCESS
    assert _renew() == int(not good)
    result = "signed in again" if good else f"the browser authorization ended in {outcome}"
    assert renewal.last_try(SLOT) == {"at": 1_798_200_000.0, "account": ACCOUNT, "result": result}
    assert renewal.tried(SLOT) == f"last try 2026-12-25 12:00 UTC: {result}"
    assert renewal.needs_person(SLOT) is (outcome in (Outcome.CAPTCHA, Outcome.SIGNED_OUT, Outcome.WRONG_ACCOUNT))
    kept = (Path(login.hooks_config.AGENTIHOOKS_HOME) / renewal.TRIES).read_text()
    assert not [secret for secret in SECRETS if secret in kept]


@pytest.mark.feature("master-login-renewal-clock")
def test_a_try_is_written_before_the_sign_in_so_a_killed_one_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def killed(environ: Mapping[str, str], target: Path, account: str) -> str:
        seen.append(renewal.last_try(SLOT))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        renewal.renew(SLOT, _environ(), killed)
    found = renewal.last_try(SLOT)
    assert found is not None
    assert seen == [found]
    assert found["result"] == renewal.STARTED


@pytest.mark.feature("master-login-renewal-clock")
def test_a_try_that_breaks_off_names_the_error_and_none_of_its_words() -> None:
    def breaks(environ: Mapping[str, str], target: Path, account: str) -> str:
        raise ValueError("new-access")

    with pytest.raises(ValueError, match="new-access"):
        renewal.renew(SLOT, _environ(), breaks)
    found = renewal.last_try(SLOT)
    assert found is not None
    assert found["result"] == "the renewal broke off with ValueError"


@pytest.mark.feature("master-login-renewal-clock")
def test_a_try_of_the_account_that_left_the_slot_is_not_the_last_try_of_the_new_one(slot: Path) -> None:
    assert _renew() == 0
    (slot / "claude" / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "next@example.com"}}))
    assert renewal.last_try(SLOT) is None


@pytest.mark.feature("master-login-renewal-clock")
def test_a_renewal_that_never_began_is_no_try(records: Records, monkeypatch: pytest.MonkeyPatch) -> None:
    with (Path(login.hooks_config.AGENTIHOOKS_HOME) / renewal.LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert _renew() == 1
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ, opener=None: None)
    assert _renew() == 1
    assert renewal.last_try(SLOT) is None


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_login_that_does_not_end_after_the_click_changes_nothing(
    slot: Path,
    native: Native,
    records: Records,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("scripts.master_login_renewal.FINISH_S", 0.2)
    native.set(hangs=True)
    _unchanged_by(slot, records, capfd, "claude auth login did not end after the click")


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_login_that_is_no_later_than_the_stored_one_changes_nothing(
    slot: Path, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    records.kept[login.creds(SLOT)] = _record({**OLD, "refreshTokenExpiresAt": 86_400_000})
    _unchanged_by(slot, records, capfd, "ends no later than the login it replaces")


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_later_login_another_machine_stored_during_the_sign_in_stays(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    later = _record({**OLD, "accessToken": "other-access", "refreshTokenExpiresAt": 90_000_000})

    def click(link: str, account: str, environ: Mapping[str, str]) -> Outcome:
        records.kept[login.creds(SLOT)] = dict(later)
        return native.click(link, account, environ)

    monkeypatch.setattr(master_login_browser, "authorize", click)
    files = _files(slot)
    assert _renew() == 1
    assert "OpenBao did not take the new login" in capfd.readouterr().err
    assert records.kept[login.creds(SLOT)] == later
    assert _files(slot) == files


@pytest.mark.feature("master-login-renew-beside-sessions")
@pytest.mark.parametrize("fails", ["read", "merge"])
def test_a_store_that_fails_changes_nothing(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str], fails: str
) -> None:
    records.fails = fails
    _unchanged_by(slot, records, capfd, "sealed")
    assert bool(native.calls()) == (fails == "merge")


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_record_that_does_not_hold_the_new_login_after_the_write_fails_the_renewal(
    slot: Path, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    records.fails = "lost"
    reason = "the new login is not saved in OpenBao: its record does not hold it after the write"
    _unchanged_by(slot, records, capfd, reason)
    assert renewal.tried(SLOT).endswith(reason)


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_record_that_cannot_be_read_back_fails_the_renewal(
    slot: Path, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    records.fails, files = "read back", _files(slot)
    assert _renew() == 1
    assert _files(slot) == files
    out, err = capfd.readouterr()
    assert out == "" and "OpenBao took the new login, but its record could not be read back" in err


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_refresh_by_another_machine_before_the_read_back_is_still_the_saved_login(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish = login.publish

    def refreshed(*args: Any, **more: Any) -> bool:
        done = publish(*args, **more)
        records.kept[login.creds(SLOT)] = _record({**NEW, "accessToken": "refreshed-access", "expiresAt": 9500})
        return done

    monkeypatch.setattr(login, "publish", refreshed)
    assert _renew() == 0


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_without_a_store_nobody_signs_in(
    slot: Path,
    native: Native,
    records: Records,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ, opener=None: None)
    _unchanged_by(slot, records, capfd, "OPENBAO_URL and OPENBAO_TOKEN")
    assert native.calls() == []


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_missing_claude_binary_changes_nothing(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(native.root / "nothing"))
    _unchanged_by(slot, records, capfd, "No such file or directory")


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_slot_without_a_login_here_is_refused_before_the_sign_in(
    native: Native, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    assert claude_login.main(["--master", "--renew", "--slot", "3"], _environ(), console=_console()) == 1
    assert "master login slot 3 holds no login" in capfd.readouterr().err
    assert native.calls() == []
    assert not login.root(3).exists()
    assert login.creds(3) not in records.kept


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_second_renewal_on_the_machine_is_refused_while_one_runs(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    with (Path(login.hooks_config.AGENTIHOOKS_HOME) / "login-renewal.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _unchanged_by(slot, records, capfd, "another renewal runs on this machine")
    assert native.calls() == []
    assert _renew() == 0


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_what_a_killed_try_left_is_not_taken_for_the_new_login(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    left = slot / "renew" / "claude"
    left.mkdir(parents=True)
    (left / login.CREDENTIALS).write_text(json.dumps({login.GRANT: NEW}))
    (left / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": EMAIL}}))
    native.set(grant=None)
    assert _renew() == 1
    assert "left no login" in capfd.readouterr().err
    assert not (slot / "renew").exists()
    assert records.kept[login.creds(SLOT)] == _record(OLD)


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_an_interrupted_try_leaves_no_folder(slot: Path, records: Records, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(*_: object) -> Outcome:
        assert (slot / "renew").stat().st_mode & 0o777 == 0o700
        assert (slot / "renew" / "claude").stat().st_mode & 0o777 == 0o700
        raise KeyboardInterrupt

    monkeypatch.setattr(master_login_browser, "authorize", interrupted)
    files = _files(slot)
    with pytest.raises(KeyboardInterrupt):
        _renew()
    assert _files(slot) == files
    assert not (slot / "renew").exists()
    assert records.kept[login.creds(SLOT)] == _record(OLD)


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_person_at_a_terminal_signs_in_there_and_no_browser_session_starts(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    native.set(code=4)
    assert _renew(tty=True) == 1
    out, err = capfd.readouterr()
    assert LINK in out
    assert "claude auth login exited 4" in err
    assert _grant(slot) == OLD
    native.set(code=0)
    assert _renew(tty=True) == 0
    assert _grant(slot) == KEYLESS
    assert native.clicks == []
    assert not [name for call in native.calls() for name in call["env"] if name.startswith(login.TOKEN_PREFIX)]


@pytest.mark.feature("login-slot-chrome-profile")
def test_a_colliding_account_email_cannot_publish_a_renewal(
    slot: Path, native: Native, records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import master_login_profiles as profiles

    expected, received = "one+tag@example.com", "one-tag@example.com"
    home = login.home(SLOT)
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": expected}}))
    row = profiles.rows()[str(SLOT)]
    data = Path(row["user_data"])
    (data / "Local State").write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"user_name": expected, "name": "Synthetic"}}}})
    )
    selected = profiles.select(SLOT, expected, {}, "Default")
    profiles.completed(SLOT, selected, expected, {})
    before = profiles.rows()
    native.set(email=received)
    writes: list[bool] = []

    def never_update(*args: object, **kwargs: object) -> None:
        writes.append(True)
        raise AssertionError("a different account must not reach the store")

    monkeypatch.setattr(openbao_kv, "update", never_update)
    assert _renew() == 1
    assert _grant(slot) == OLD
    assert profiles.rows() == before
    assert writes == []


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_terminal_whose_output_goes_to_a_file_shows_no_link(
    slot: Path, native: Native, records: Records, capfd: pytest.CaptureFixture[str]
) -> None:
    native.outcome = Outcome.CAPTCHA
    _unchanged_by(slot, records, capfd, "ended in captcha", tty=True)


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_a_slot_that_could_not_take_the_stored_login_says_so(
    records: Records, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    taken: list[tuple[Mapping[str, str], int]] = []

    def sync(environ: Mapping[str, str], number: int) -> str:
        taken.append((environ, number))
        return login.FAILED

    monkeypatch.setattr(login, "sync", sync)
    assert _renew() == 0
    assert taken == [(_environ(), SLOT)]
    said = "saved in OpenBao, read back from its record; this slot takes it at its next sync"
    assert said in capfd.readouterr().out.splitlines()[-1]
    assert json.loads(records.kept[login.creds(SLOT)]["grant"]) == NEW


@pytest.mark.feature("master-login-renew-beside-sessions")
def test_the_slot_in_use_is_renewed_when_none_is_named(slot: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(login.SLOT_ENV, str(SLOT))
    assert claude_login.main(["--master", "--renew"], _environ(), console=_console()) == 0
    assert _grant(slot) == KEYLESS


@pytest.mark.parametrize("number", [0, login.MAX_SLOTS + 1])
def test_a_slot_outside_the_range_is_refused(number: int, native: Native, capfd: pytest.CaptureFixture[str]) -> None:
    args = ["--master", "--renew", "--slot", str(number)]
    assert claude_login.main(args, _environ(), console=_console()) == 2
    assert f"master login slot {number} is outside 1 to {login.MAX_SLOTS}" in capfd.readouterr().err
    assert native.calls() == []


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (["--renew"], "--renew signs in a master login slot again and needs --master"),
        (["--master", "--renew", "--no-openbao"], "--renew stores the new login in OpenBao"),
        (["--master", "--renew", "--sync"], "--renew stands alone"),
        (["--master", "--renew", "--list"], "--renew stands alone"),
        (["--master", "--renew", "--remove", "2"], "--renew stands alone"),
    ],
)
def test_a_renewal_asked_for_wrongly_is_refused(
    args: list[str], reason: str, capfd: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        claude_login.main(args, _environ(), console=_console())
    assert reason in capfd.readouterr().err


def test_the_plain_login_still_refuses_a_held_slot(slot: Path, native: Native, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(login.SLOT_ENV, str(SLOT))
    deps = claude_login.Deps(console=_console(), render=lambda profile: slot)
    assert claude_login.master(False, _environ(), deps, SLOT) == 1
    assert native.calls() == []
