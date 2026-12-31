import io
import json
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from scripts import claude_login, master_login_chain, master_logins, openbao_kv, openbao_step
from scripts import master_claude_login as login
from scripts import master_login_history as history
from scripts import master_login_renewal as renewal
from scripts.hive import master_login_recovery
from scripts.routing import claude_ai, native_login
from tests.codex_fakes import BAO_TOKEN, BAO_URL, CAS_CONFLICT, http_error

ACCOUNT = {"emailAddress": "master@example.com"}
SLUG = "masteratexample_com"
OLD: dict[str, object] = {
    "accessToken": "secret-old-access",
    "refreshToken": "secret-old-renewal",
    "refreshTokenExpiresAt": 1_798_900_000_000,
    "expiresAt": 1_798_400_000_000,
}
NEW: dict[str, object] = {
    **OLD,
    "accessToken": "secret-new-access",
    "refreshToken": "secret-new-renewal",
    "expiresAt": 1_798_430_000_000,
}
SIGNED: dict[str, object] = {**NEW, "accessToken": "secret-signed-access", "refreshTokenExpiresAt": 1_799_900_000_000}


class Store:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.records: dict[str, dict[str, str]] = {}
        self.written: list[str] = []
        self.down = False
        monkeypatch.setattr(openbao_kv, "read", self.read)
        monkeypatch.setattr(openbao_kv, "update", self.update)

    def read(self, bao: object, path: str) -> tuple[dict[str, str], int]:
        if self.down:
            raise openbao_kv.OpenBaoError(0, "down")
        return dict(self.records.get(path, {})), 1

    def update(self, bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        current = self.read(bao, path)[0]
        if entries := dict(change(current)):
            self.records[path] = current | entries
            self.written.append(path)
        return len(self.records.get(path, {}))


@pytest.fixture(autouse=True)
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(login, "machine", lambda: "workstation")
    monkeypatch.setattr(login, "renews", lambda: True)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 0.0, now))
    monkeypatch.setenv(login.SLOT_ENV, "1")
    monkeypatch.delenv(login.SLOT_ENV)
    return tmp_path / "ah"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    found = Store(monkeypatch)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: found)
    return found


def _bao(store: Store) -> openbao_kv.OpenBao:
    return cast("openbao_kv.OpenBao", store)


def _slot(grant: dict[str, object] | None, number: int = 1) -> Path:
    target = login.home(number)
    target.mkdir(parents=True, exist_ok=True)
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    if grant is not None:
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    return target


def _record(grant: dict[str, object]) -> dict[str, str]:
    return {"grant": json.dumps(grant), "account": json.dumps(ACCOUNT), "epoch": "1", "generation": "1"}


def _row(at: float, event: history.Event = "refresh", machine: str = "workstation") -> history.Row:
    return history.Row(at=at, machine=machine, event=event, why="", account=SLUG, sign_in_ends=0, access_ends=0)


def _one(folder: Path, event: str) -> history.Row:
    (row,) = history.rows(folder, 1)
    assert row["event"] == event
    assert row["machine"] == "workstation"
    assert row["account"] == SLUG
    assert row["at"] > 1_700_000_000
    kept = (folder / history.FILENAME).read_text()
    for grant in (OLD, NEW, SIGNED):
        for key in ("accessToken", "refreshToken"):
            assert str(grant[key]) not in kept
        assert login.digest(grant) not in kept
    assert "secret" not in kept
    return row


@pytest.mark.feature("master-login-history")
def test_a_login_adds_one_row_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    target = _slot(None)
    monkeypatch.setattr(login, "build", lambda rendered: target)
    monkeypatch.setattr(openbao_step, "target", lambda *given: None)

    def signs_in(argv: list[str], env: Mapping[str, str]) -> SimpleNamespace:
        staged = Path(env["CLAUDE_CONFIG_DIR"])
        (staged / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
        (staged / login.CREDENTIALS).write_text(json.dumps({login.GRANT: SIGNED}))
        return SimpleNamespace(returncode=0)

    console = openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: False)
    deps = claude_login.Deps(console=console, run=signs_in, render=lambda lane: target)
    assert claude_login.master(False, {}, deps, 1) == 0
    row = _one(login.root(1), "login")
    assert (row["sign_in_ends"], row["access_ends"]) == (1_799_900_000_000, 1_798_430_000_000)


@pytest.mark.feature("master-login-history")
def test_a_login_signed_in_again_under_its_sessions_adds_one_login_row(
    monkeypatch: pytest.MonkeyPatch, store: Store
) -> None:
    store.records[login.creds(1)] = _record(OLD)
    _slot(OLD)

    def signs_in(environ: Mapping[str, str], target: Path, account: str) -> str:
        (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: SIGNED}))
        return ""

    monkeypatch.setattr(renewal, "_refusal", lambda environ, target, account, replaced: "")
    renewal.renew(1, {}, signs_in)
    found = history.rows(login.root(1), 1)
    assert [row["event"] for row in found] == ["login", "restored"]
    assert {row["sign_in_ends"] for row in found} == {SIGNED["refreshTokenExpiresAt"]}


@pytest.mark.feature("master-login-history")
def test_the_browser_sign_in_of_a_launch_adds_one_login_row(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    environ = {"AGENTIHOOKS_AGENT_NAME": "master@rig-1", "CLAUDE_CONFIG_DIR": str(tmp_path)}

    def signs_in(given: Mapping[str, str], target: Path) -> str:
        _slot(SIGNED)
        return "success"

    monkeypatch.setattr(master_login_chain, "authorize", signs_in)
    monkeypatch.setattr(login, "_usable", lambda target, given, found: True)
    assert login.prepare_launch(environ, tmp_path) == (login.home(1), SLUG)
    assert _one(login.root(1), "login")["sign_in_ends"] == SIGNED["refreshTokenExpiresAt"]


@pytest.mark.feature("master-login-history")
def test_a_refresh_adds_one_row_without_a_key(store: Store) -> None:
    store.records[login.creds(1)] = _record(OLD)
    assert login.publish(_bao(store), _slot(NEW), 1, 1) is True
    assert login.publish(_bao(store), login.home(1), 1, 1) is False
    assert _one(login.root(1), "refresh")["access_ends"] == NEW["expiresAt"]
    assert set(store.records) == {login.creds(1)}
    assert set(store.records[login.creds(1)]) == {"grant", "account", "epoch", "generation", "renewer"}


@pytest.mark.feature("master-login-history")
def test_a_new_sign_in_that_is_published_is_no_refresh(store: Store) -> None:
    store.records[login.creds(1)] = _record(OLD)
    assert login.publish(_bao(store), _slot(SIGNED), 1, 1) is True
    assert history.rows(login.root(1), 1) == []


@pytest.mark.feature("master-login-history")
def test_a_restored_copy_adds_one_row_without_a_key() -> None:
    target = _slot(OLD)
    assert login.restore(_record(NEW), target) is True
    assert login.restore(_record(NEW), target) is False
    assert _one(login.root(1), "restored")["access_ends"] == NEW["expiresAt"]


def _refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def check(environ: Mapping[str, str], account: str) -> None:
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(claude_ai, "session", lambda environ, target, found: dict(environ))


@pytest.mark.feature("master-login-history")
def test_a_refused_check_adds_one_row_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuses(monkeypatch)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    target = _slot(NEW)
    assert login.checked(target, {}, SLUG) is False
    assert _one(login.root(1), "refused")["why"] == history.CHECK


@pytest.mark.feature("master-login-history")
def test_a_launch_on_a_login_that_is_refused_adds_one_row(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _refuses(monkeypatch)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    _slot(NEW)
    with pytest.raises(login.LoginRefused, match="no usable claude ai login"):
        claude_ai.prepare({"CLAUDE_CONFIG_DIR": str(tmp_path)}, tmp_path, 1)
    assert _one(login.root(1), "refused")["why"] == history.CHECK


@pytest.mark.feature("master-login-history")
def test_a_refused_renewal_key_adds_one_row_that_names_the_login_it_ended(
    monkeypatch: pytest.MonkeyPatch, store: Store
) -> None:
    store.records[login.creds(1)] = _record(OLD) | {"renewer": "workstation"}
    _slot(OLD)

    def empties(environ: Mapping[str, str], account: str) -> bool:
        (Path(environ[login.SELECTORS[1]]) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {}}))
        return True

    monkeypatch.setattr(native_login, "rejected", empties)
    login.tend({}, 1, 1_798_400_000.0)
    refused = [row for row in history.rows(login.root(1), 1) if row["event"] == "refused"]
    assert [(row["why"], row["access_ends"]) for row in refused] == [(history.KEY, OLD["expiresAt"])]


@pytest.mark.feature("master-login-history")
def test_the_history_stays_within_its_bound_and_one_event_never_pushes_out_another(tmp_path: Path) -> None:
    history.add(tmp_path, _row(1.0, "login"))
    for at in range(2, history.KEPT + 12):
        history.add(tmp_path, _row(float(at), "refused"))
    found = history.rows(tmp_path, 1)
    assert [row["event"] for row in found] == ["login", *["refused"] * history.KEPT]
    assert found[-1]["at"] == history.KEPT + 11


@pytest.mark.feature("master-login-history")
def test_a_history_that_cannot_be_written_stops_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "file").write_text("")
    history.add(tmp_path / "file", _row(1.0))
    assert "master login history not kept" in capsys.readouterr().err


@pytest.mark.feature("master-login-history")
def test_an_account_that_has_no_name_here_stops_no_launch(capsys: pytest.CaptureFixture[str]) -> None:
    target = _slot(NEW)
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "?"}}))
    login.note(login.root(1), target, "login")
    assert "master login history not kept" in capsys.readouterr().err
    assert history.rows(login.root(1), 1) == []


@pytest.mark.feature("master-login-history")
@pytest.mark.parametrize("damaged", ["no json", "[]", "null", "{}", '{"rows": 1, "unshared": [1, {"at": 1}]}'])
def test_a_damaged_file_or_record_is_read_as_empty_and_takes_new_rows(store: Store, damaged: str) -> None:
    folder, path = login.root(1), history.RECORD.format(number=1)
    folder.mkdir(parents=True)
    (folder / history.FILENAME).write_text(damaged)
    store.records[path] = {history.ROWS: damaged}
    assert history.rows(folder, 1, _bao(store)) == []
    history.add(folder, _row(1.0))
    login.share_history(_bao(store))
    assert json.loads(store.records[path][history.ROWS]) == [_row(1.0)]


@pytest.mark.feature("master-login-history")
def test_a_row_that_is_written_late_is_shared_though_a_newer_one_was_shared_before(store: Store) -> None:
    for at in (2.0, 1.0):
        history.add(login.root(1), _row(at))
        login.share_history(_bao(store))
    shared = json.loads(store.records[history.RECORD.format(number=1)][history.ROWS])
    assert [row["at"] for row in shared] == [1.0, 2.0]


@pytest.mark.feature("master-login-history")
def test_the_keeper_carries_the_rows_of_each_machine_into_one_bounded_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: Store
) -> None:
    monkeypatch.setattr(login, "tend_all", lambda environ: {})
    monkeypatch.setattr(login, "stored", lambda bao, number: {})
    for turn, machine in enumerate(("hive-one", "workstation")):
        monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / machine)
        for at in range(history.KEPT):
            history.add(login.root(2), _row(float(2 * at + turn), machine=machine))
        master_login_recovery.refresh({})
        master_login_recovery.refresh({})
    assert store.written == ["agentihooks/master-claude-login-history-2"] * 2
    shared = json.loads(store.records["agentihooks/master-claude-login-history-2"]["rows"])
    assert len(shared) == history.KEPT
    assert {row["machine"] for row in shared} == {"hive-one", "workstation"}


@pytest.mark.feature("master-login-history")
def test_rows_a_store_that_is_down_did_not_take_go_with_the_next_pass(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    history.add(login.root(1), _row(1.0))
    store.down = True
    login.share_history(_bao(store))
    assert "master login history not shared" in capsys.readouterr().err
    store.down = False
    login.share_history(_bao(store))
    assert len(json.loads(store.records["agentihooks/master-claude-login-history-1"]["rows"])) == 1


@pytest.mark.feature("master-login-history")
def test_the_list_shows_the_newest_events_of_every_machine_and_one_slot_shows_all(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    _slot(NEW)
    history.add(login.root(1), _row(1_798_400_000.0, "refresh", "hive-one"))
    login.share_history(_bao(store))
    (login.root(1) / history.FILENAME).unlink()
    for at in range(claude_login.SHOWN):
        history.add(login.root(1), {**_row(1_798_410_000.0 + at, "refused"), "why": history.CHECK})
    assert claude_login.main(["--master", "--list"], {}) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith(f"slot 1: {SLUG}, ")
    assert len(lines) == 1 + claude_login.SHOWN
    assert all("refused on workstation, launch check" in line for line in lines[1:])
    assert claude_login.main(["--master", "--list", "--slot", "1"], {}) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 + claude_login.SHOWN
    assert lines[1].startswith("  2026-12-27 19:33 UTC refresh on hive-one")
    assert "secret" not in "".join(lines)


@pytest.mark.feature("master-login-history")
def test_the_list_shows_the_events_of_this_machine_when_the_store_is_down_and_of_a_slot_that_lost_its_login(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    history.add(login.root(3), _row(1_798_400_000.0))
    store.down = True
    assert claude_login.main(["--master", "--list", "--slot", "3"], {}) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[0] == "master login slot 3 holds no login"
    assert "refresh on workstation" in out
    assert "history of the other machines not read" in err
    assert claude_login.main(["--master", "--list", "--slot", "9"], {}) == 2


LOST = b'{"errors": ["1 error occurred:\\n\\t* could not find version data\\n\\n"]}'


class Versions:
    """One record of a store that keeps every version and lost the data of those in ``lost``."""

    def __init__(self, path: str, *kept: dict[str, str], lost: tuple[int, ...] = (), answer: bytes = LOST) -> None:
        self.path, self.kept, self.lost, self.answer = path, list(kept), set(lost), answer
        self.race: tuple[str, list[dict[str, str]]] = ("", [])

    @property
    def bao(self) -> openbao_kv.OpenBao:
        return openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, opener=self)

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        area, _, rest = request.full_url.removeprefix(f"{BAO_URL}/v1/secret/").partition("/")
        path, _, asked = rest.partition("?version=")
        assert path == self.path
        if self.race[0] in (request.get_method(), area):
            self.kept += self.race[1]
            self.race = ("", [])
        if request.get_method() == "POST":
            body = json.loads(cast("bytes", request.data))
            if body["options"]["cas"] != len(self.kept):
                raise http_error(request.full_url, 400, CAS_CONFLICT)
            self.kept.append(body["data"])
            return io.BytesIO(b"{}")
        if area == "metadata":
            versions = {str(number + 1): {} for number in range(len(self.kept))}
            return io.BytesIO(json.dumps({"data": {"current_version": len(self.kept), "versions": versions}}).encode())
        number = int(asked or len(self.kept))
        if number in self.lost:
            raise http_error(request.full_url, 500, self.answer)
        found = {"data": self.kept[number - 1], "metadata": {"version": number}}
        return io.BytesIO(json.dumps({"data": found}).encode())

    def rows(self) -> list[history.Row]:
        return json.loads(self.kept[-1][history.ROWS])


def _held(*rows: history.Row) -> dict[str, str]:
    return {history.ROWS: json.dumps(rows)}


@pytest.mark.feature("master-login-history")
@pytest.mark.parametrize("race", ["", "metadata", "POST"])
def test_a_history_whose_newest_version_is_gone_takes_the_rows_of_the_one_before_and_of_this_machine(
    race: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """``race`` names the call before which another machine has already repaired the record and shared a row."""
    other, gone, new = _row(1.0, machine="hive-one"), _row(2.0), _row(3.0)
    raced = [_row(2.5, machine="hive-one")] if race else []
    record = Versions(history.RECORD.format(number=1), _held())
    for row in (gone, new):
        history.add(login.root(1), row)
        if row is gone:
            history.share(record.bao, login.root(1), 1)
    record.kept, record.lost = [_held(other), _held(other), _held(other, gone)], {2, 3}
    assert history.rows(login.root(1), 1, record.bao) == [other, gone, new]
    if race:
        record.race = race, [_held(other), _held(other, *raced)]
    history.share(record.bao, login.root(1), 1)
    assert record.rows() == [other, gone, *raced, new]
    assert history.rows(login.root(1), 1, record.bao) == record.rows()
    assert capsys.readouterr().err == ""


@pytest.mark.feature("master-login-history")
def test_a_history_without_any_version_left_starts_again_from_the_rows_of_this_machine() -> None:
    record = Versions(history.RECORD.format(number=1), _held(), lost=(1,))
    history.add(login.root(1), _row(1.0))
    history.share(record.bao, login.root(1), 1)
    assert record.rows() == [_row(1.0)]


@pytest.mark.feature("master-login-history")
def test_another_failure_of_the_store_brings_no_older_history_back(capsys: pytest.CaptureFixture[str]) -> None:
    record = Versions(
        history.RECORD.format(number=1), _held(), _held(), lost=(2,), answer=b'{"errors": ["internal error"]}'
    )
    history.add(login.root(1), _row(1.0))
    history.share(record.bao, login.root(1), 1)
    assert history.rows(login.root(1), 1, record.bao) == [_row(1.0)]
    assert len(record.kept) == 2
    err = capsys.readouterr().err
    assert "history not shared: OpenBao HTTP 500" in err and "not read: OpenBao HTTP 500" in err


@pytest.mark.feature("master-login-history")
def test_a_stored_login_whose_newest_version_is_gone_is_never_read_from_an_older_one() -> None:
    record = Versions(login.CREDS, {"A": "old"}, {"A": "new"}, lost=(2,))
    for call in (
        lambda: openbao_kv.read(record.bao, login.CREDS),
        lambda: openbao_kv.update(record.bao, login.CREDS, lambda current: {"B": "b"}),
        lambda: openbao_kv.merge(record.bao, login.CREDS, {"B": "b"}),
    ):
        with pytest.raises(openbao_kv.OpenBaoError):
            call()
    assert len(record.kept) == 2
