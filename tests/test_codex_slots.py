"""The Codex login slots: each holds the saved login of one account, as the claude ai login slots do."""

import json
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from scripts import codex_login, codex_logout, codex_refresh, codex_router, codex_slots, openbao_kv, openbao_step
from scripts.claude_quota_balancer import QuotaWindow
from scripts.codex_quota import CodexQuota
from scripts.routing import reservation
from tests.codex_fakes import BAO_TOKEN, BAO_URL, DAY, NOW, FakeBao, jwt

BAO_ENV = {"OPENBAO_URL": BAO_URL, "OPENBAO_TOKEN": BAO_TOKEN}
AUTHORITY = {"AGENTIHOOKS_AICODE_TOKEN_REFRESH": "true"}


@pytest.fixture(autouse=True)
def _installed_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.codex_authority.configured", lambda: "hive-gq8n")
    monkeypatch.setattr("scripts.codex_authority.machine", lambda: "hive-gq8n")


def _access(owner: str, days: float = 10) -> str:
    return jwt(
        {
            "exp": int(NOW + days * DAY),
            "https://api.openai.com/auth": {"chatgpt_account_id": f"ws-{owner}", "chatgpt_plan_type": "pro"},
            "https://api.openai.com/profile": {"email": f"{owner}@example.com"},
        }
    )


ENV = {
    "AH_CX_TOKEN_spent": _access("spent"),
    "AH_CX_TOKEN_full": _access("full"),
    "AH_CX_TOKEN_dead": _access("dead", -1),
}


class Started:
    """Stands in for every program the router can start."""

    def __init__(self) -> None:
        self.codex: list[list[str]] = []
        self.children: list[Mapping[str, str]] = []
        self.others: list[Sequence[str]] = []

    def execvpe(self, path: str, command: list[str], env: Mapping[str, str]) -> None:
        self.codex.append(command)
        self.children.append(env)

    def run(self, argv: Sequence[str], **_kwargs: object) -> "subprocess.CompletedProcess[str]":
        self.others.append(argv)
        return subprocess.CompletedProcess(list(argv), 1, "", "")


def _week_used(monkeypatch: pytest.MonkeyPatch, used: Mapping[str, float], expired: Sequence[str] = ()) -> None:
    def quotas(pool: list[codex_router.CodexAccount], environ: Mapping[str, str]) -> dict[str, CodexQuota | None]:
        return {
            account.name: CodexQuota(
                NOW, "pro", seven_day=QuotaWindow(used=used[account.name]), expired=account.name in expired
            )
            for account in pool
            if account.name in used
        }

    monkeypatch.setattr(codex_router, "quotas", quotas)


def _sessions(monkeypatch: pytest.MonkeyPatch, sessions: dict[str, int]) -> None:
    monkeypatch.setattr(codex_router, "codex_sessions_by_account", lambda: sessions)
    monkeypatch.setattr(codex_slots, "codex_sessions_by_account", lambda: sessions)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv(codex_slots.SLOTS_ENV, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(codex_refresh.config, "AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(codex_router.time, "time", lambda: NOW)
    monkeypatch.setattr(codex_router, "probe", lambda account, environ, run: None)
    _sessions(monkeypatch, {})
    _week_used(monkeypatch, {"spent": 100.0, "full": 5.0, "dead": 0.0})
    return tmp_path


def _codex(home: Path, *argv: str, environ: Mapping[str, str] = ENV) -> tuple[int, Started]:
    started = Started()
    active = {**environ, "HOME": str(home)}
    return codex_router.main(list(argv), active, started.execvpe, started.run), started


def _save(name: str, owner: str = "", days: float = 10, key: str = "") -> Path:
    folder = codex_login.homes() / name
    folder.mkdir(parents=True, exist_ok=True)
    tokens = {"access_token": _access(owner or name, days), "refresh_token": key or f"key-{name}"}
    (folder / "auth.json").write_text(json.dumps({"tokens": tokens}))
    return folder / "auth.json"


def _hold(slots: Mapping[int, str]) -> None:
    with codex_slots.editing() as held:
        held.update(slots)


def _tokens(name: str) -> dict[str, str]:
    return json.loads((codex_login.homes() / name / "auth.json").read_text())["tokens"]


def _sign_in(owner: str, days: float = 10, code: int = 0, key: str = "new-key") -> Callable[..., object]:
    """A codex login that leaves the login of ``owner`` in the folder it was given."""

    def run(argv: Sequence[str], env: Mapping[str, str], **_kwargs: object) -> "subprocess.CompletedProcess[str]":
        folder = Path(env["CODEX_HOME"])
        assert folder.parent != codex_login.homes(), "a sign in never writes into the folder of a saved login"
        tokens = {"access_token": _access(owner, days), "refresh_token": key}
        (folder / "auth.json").write_text(json.dumps({"tokens": tokens}))
        return subprocess.CompletedProcess(list(argv), code, "", "")

    return run


def _login(*args: str, run: Callable[..., object], environ: Mapping[str, str] = ENV, bao: FakeBao | None = None) -> int:
    console = openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: False)
    store = "--openbao" if bao else "--no-openbao"
    return codex_login.main([*args, store], {**environ, **(BAO_ENV if bao else {})}, run, console, bao)


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize("flag", [["--slot", "2"], ["--slot=2"]])
def test_a_slot_starts_codex_on_its_saved_login_whatever_quota_it_has(home: Path, flag: list[str]) -> None:
    _save("spent", days=20)
    code, started = _codex(home, *flag, "resume", "--last")
    assert code == 0
    assert started.children[0]["CODEX_ACCESS_TOKEN"] == _access("spent", 20)
    assert started.codex[0][-2:] == ["resume", "--last"]
    assert not [word for word in started.codex[0] if "slot" in word]


@pytest.mark.feature("agentup-codex-slot")
def test_old_sessions_are_found_from_every_slot(home: Path) -> None:
    children = [_codex(home, "--slot", slot, "resume")[1].children[0] for slot in ("1", "2")]
    assert [child.get("CODEX_HOME") for child in children] == [None, None]


@pytest.mark.feature("agentup-codex-slot")
def test_the_logins_that_are_there_move_in_most_week_left_first_and_stay(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert codex_slots.filled(ENV) == {1: "full", 2: "spent"}
    _week_used(monkeypatch, {"spent": 0.0, "full": 100.0, "later": 0.0})
    assert codex_slots.filled({**ENV, "AH_CX_TOKEN_later": _access("later")}) == {1: "full", 2: "spent"}


@pytest.mark.feature("agentup-codex-slot")
def test_only_as_many_logins_move_in_as_there_are_slots(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(codex_slots.SLOTS_ENV, "1")
    assert codex_slots.filled(ENV) == {1: "full"}


@pytest.mark.feature("agentup-codex-slot")
def test_the_slot_file_holds_names_and_no_token(home: Path) -> None:
    codex_slots.filled(ENV)
    assert json.loads(codex_slots.path().read_text()) == {"1": "full", "2": "spent"}
    assert codex_slots.path().parent == home / "state"


@pytest.mark.feature("agentup-codex-slot")
def test_a_session_that_holds_one_token_moves_nothing_in(home: Path) -> None:
    routed = {"AH_CX_TOKEN_spent": ENV["AH_CX_TOKEN_spent"], "CODEX_ACCESS_TOKEN": ENV["AH_CX_TOKEN_spent"]}
    assert codex_slots.filled(routed) == {}
    assert not codex_slots.path().exists()


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize(
    ("chosen", "said"),
    [
        (["--slot", "3"], "slot 3 holds no login; run agentihooks codex login --slot 3"),
        (["--slot", "4"], "the login of Codex slot 4 (dead) expired; run agentihooks codex login --slot 4"),
        (["--slot", "9"], "'9' is outside 1 to 5"),
        (["--slot=two"], "'two' is outside 1 to 5"),
        (["--slot"], "'' is outside 1 to 5"),
        (["--slot", "0"], "'0' is outside 1 to 5"),
        (["--slot", "1", "--route", "spent"], "--slot and --route"),
    ],
)
def test_an_empty_expired_or_unknown_slot_refuses_and_starts_nothing(
    home: Path, chosen: list[str], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _hold({1: "full", 4: "dead"})
    code, started = _codex(home, "resume", *chosen)
    assert (code, started.codex, started.others) == (3, [], [])
    assert said in capsys.readouterr().err


@pytest.mark.feature("agentup-codex-slot")
def test_a_login_the_service_refuses_starts_nothing_until_it_answers_again(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _hold({1: "full"})
    _week_used(monkeypatch, {"full": 5.0}, expired=["full"])
    refused = CodexQuota(NOW, "?", expired=True)
    monkeypatch.setattr(codex_router, "probe", lambda account, environ, run: refused)
    assert _codex(home, "--slot", "1")[0] == 3
    assert "expired" in capsys.readouterr().err
    answers = CodexQuota(NOW, "pro", seven_day=QuotaWindow(used=5.0))
    monkeypatch.setattr(codex_router, "probe", lambda account, environ, run: answers)
    assert _codex(home, "--slot", "1")[0] == 0


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize(("days", "warned"), [(2, True), (5, False)])
def test_a_login_close_to_its_end_starts_and_warns(
    home: Path, days: float, warned: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    _hold({1: "near"})
    _save("near", days=days)
    assert _codex(home, "--slot", "1", environ={})[0] == 0
    assert ("Codex slot 1 (near) ends 2027-" in capsys.readouterr().err) is warned


@pytest.mark.feature("agentup-codex-slot")
def test_a_worker_never_passes_the_worker_line_through_a_slot(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = reservation.SlotGate("codex", frozenset({reservation.account_key("spent")}))
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: gate)
    worker = {**ENV, reservation.AGENT_NAME: "engineer@1-1"}
    assert _codex(home, "--slot", "2", environ=worker)[0] == 3
    assert _codex(home, "--slot", "2")[0] == 0


@pytest.mark.feature("agentup-codex-slot")
def test_a_login_another_machine_renewed_is_read_from_openbao(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _hold({1: "full"})
    _save("full", days=-1)
    bao = FakeBao({"AH_CX_TOKEN_full": _access("full", 8)})
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, bao))
    assert codex_slots.start("1", {}) == ("full", _access("full", 8))


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize("text", ["{", '["full"]', '{"one": "full"}', '{"1": 2}'])
def test_a_slot_file_that_cannot_be_read_refuses_and_is_left_as_it_is(
    home: Path, text: str, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_slots.path().parent.mkdir(parents=True)
    codex_slots.path().write_text(text)
    code, started = _codex(home, "--slot", "1")
    assert (code, started.codex) == (3, [])
    assert str(codex_slots.path()) in capsys.readouterr().err
    assert codex_slots.path().read_text() == text


@pytest.mark.feature("agentup-codex-slot")
def test_a_sign_in_to_an_empty_slot_saves_the_login_there_and_in_openbao(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bao = FakeBao()
    assert _login("--slot", "4", run=_sign_in("fresh"), bao=bao) == 0
    assert codex_slots.read() == {1: "full", 2: "spent", 4: "freshatexample_com"}
    assert _tokens("freshatexample_com")["refresh_token"] == "new-key"
    assert bao.data == {
        "AH_CX_TOKEN_freshatexample_com": _access("fresh"),
        "AH_CX_REFRESH_freshatexample_com": "new-key",
    }
    out = capsys.readouterr().out
    assert "slot 4: agentihooks codex --slot 4" in out
    assert "new-key" not in out and _access("fresh") not in out


@pytest.mark.feature("agentup-codex-slot")
def test_signing_in_again_renews_the_login_of_the_slot_under_its_old_name(home: Path) -> None:
    _hold({2: "personal"})
    _save("personal", owner="full", days=1)
    assert _login("--slot", "2", run=_sign_in("full")) == 0
    assert codex_slots.read() == {2: "personal"}
    assert _tokens("personal") == {"access_token": _access("full"), "refresh_token": "new-key"}


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize(
    ("args", "owner", "code"),
    [(["--slot", "1"], "full", 7), (["--slot", "1"], "other", 0), (["full"], "full", 7), (["--slot", "3"], "full", 0)],
)
def test_a_sign_in_that_fails_or_is_for_another_account_leaves_every_login_whole(
    home: Path, args: list[str], owner: str, code: int
) -> None:
    _hold({1: "full"})
    saved = _save("full").read_bytes()
    assert _login(*args, run=_sign_in(owner, code=code)) != 0
    assert codex_slots.read() == {1: "full"}
    assert (codex_login.homes() / "full" / "auth.json").read_bytes() == saved
    assert not list(codex_login.homes().parent.glob(f"{codex_login.STAGE}*"))


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize("args", [["twinatexample_com"], ["--slot", "3"]])
@pytest.mark.parametrize("slots", [{1: "full"}, {1: "full", 2: "twinatexample_com"}])
def test_a_second_account_of_one_email_never_replaces_the_saved_login(
    home: Path, args: list[str], slots: dict[int, str]
) -> None:
    _hold(slots)
    saved = _save("twinatexample_com", owner="first").read_bytes()
    assert _login(*args, run=_sign_in("twin")) == 1
    assert codex_slots.read() == slots
    assert (codex_login.homes() / "twinatexample_com" / "auth.json").read_bytes() == saved


@pytest.mark.feature("agentup-codex-slot")
def test_two_sign_ins_to_one_empty_slot_keep_the_first_account(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _hold({1: "full"})
    keep, second = codex_login._keep, threading.Event()
    codes: dict[str, int] = {}

    def slow(stage: Path, name: str, access: str, old: tuple[str, ...]) -> None:
        assert not second.wait(1)
        keep(stage, name, access, old)

    monkeypatch.setattr(codex_login, "_keep", slow)

    def sign_in(owner: str) -> None:
        codes[owner] = _login("--slot", "3", run=_sign_in(owner))

    both = [threading.Thread(target=sign_in, args=(owner,)) for owner in ("one", "two")]
    for each in both:
        each.start()
    for each in both:
        each.join(20)
    first = next(owner for owner, code in codes.items() if code == 0)
    assert sorted(codes.values()) == [0, 1]
    assert codex_slots.read() == {1: "full", 3: f"{first}atexample_com"}
    assert _tokens(f"{first}atexample_com")["access_token"] == _access(first)


@pytest.mark.feature("agentup-codex-slot")
def test_a_login_that_cannot_be_saved_takes_no_slot(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _hold({1: "full"})

    def refuses(stage: Path, name: str, access: str, old: tuple[str, ...]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(codex_login, "_keep", refuses)
    with pytest.raises(OSError, match="disk full"):
        _login("--slot", "3", run=_sign_in("fresh"))
    assert codex_slots.read() == {1: "full"}


@pytest.mark.feature("agentup-codex-slot")
def test_an_email_login_goes_to_the_slot_of_its_account_else_to_the_first_empty_one(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _hold({1: "full", 3: "personal"})
    _save("personal", owner="mine")
    assert _login("mine@example.com", run=_sign_in("mine")) == 0
    assert "slot 3: agentihooks codex --slot 3" in capsys.readouterr().out
    assert _tokens("personal")["refresh_token"] == "new-key"
    assert _login("later@example.com", run=_sign_in("later")) == 0
    assert codex_slots.read() == {1: "full", 3: "personal", 2: "lateratexample_com"}


@pytest.mark.feature("agentup-codex-slot")
def test_an_email_login_with_every_slot_taken_still_reaches_the_pool(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(codex_slots.SLOTS_ENV, "2")
    assert _login("later@example.com", run=_sign_in("later")) == 0
    assert "every Codex slot is taken" in capsys.readouterr().out
    assert _tokens("lateratexample_com")["refresh_token"] == "new-key"
    assert codex_slots.read() == {1: "full", 2: "spent"}


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize("args", [[], ["--slot", "1", "--list"], ["full", "--slot", "1"], ["--list", "--remove", "1"]])
def test_a_login_names_one_thing_to_do(home: Path, args: list[str]) -> None:
    with pytest.raises(SystemExit):
        _login(*args, run=_sign_in("full"))


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize("args", [["--device-auth", "--slot", "2"], ["--list"], ["--remove=2"]])
def test_the_slot_forms_of_login_never_reach_codex(
    home: Path, args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(codex_login, "main", lambda words, environ: seen.append(words) or 0)
    code, started = _codex(home, "login", *args)
    assert (code, started.codex, seen) == (0, [], [args])


@pytest.mark.feature("agentup-codex-slot")
def test_the_list_shows_account_plan_week_end_and_who_uses_each_slot(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _hold({1: "full", 2: "spent", 4: "gone"})
    _sessions(monkeypatch, {"spent": 2})
    registry = {"a": {"account": "spent", "name": "one"}, "b": {"account": "spent", "name": "old", "status": "closed"}}
    monkeypatch.setattr(codex_router, "_registry", lambda: registry)
    assert codex_login.main(["--list"], ENV, Started().run) == 0
    assert capsys.readouterr().out.splitlines() == [
        "slot 1: full, plan pro, week 95% left, ends 2027-01-25 08:00 UTC, free",
        "slot 2: spent, plan pro, week 0% left, ends 2027-01-25 08:00 UTC, in use by 2 sessions (one)",
        "slot 3: empty",
        "slot 4: gone, plan unknown, week unknown, no login, free",
        "slot 5: empty",
    ]


@pytest.mark.feature("agentup-codex-slot")
def test_removing_a_free_slot_empties_it_and_keeps_the_account_in_the_pool(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _hold({1: "full", 2: "spent"})
    saved = _save("spent")
    assert codex_login.main(["--remove", "2"], ENV) == 0
    assert codex_slots.read() == {1: "full"}
    assert saved.is_file()
    assert "agentihooks codex logout spent" in capsys.readouterr().out
    assert codex_slots.filled(ENV) == {1: "full"}


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize("number", ["1", "3", "9"])
def test_a_slot_in_use_empty_or_unknown_is_not_removed(
    home: Path, number: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hold({1: "full"})
    _sessions(monkeypatch, {"full": 1})
    assert codex_login.main(["--remove", number], ENV) == 1
    assert codex_slots.read() == {1: "full"}


@pytest.mark.feature("agentup-codex-slot")
def test_logging_an_account_out_empties_its_slot(home: Path) -> None:
    _hold({1: "full", 2: "spent"})
    _save("full")
    console = openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: False)
    assert codex_logout.main(["full", "--no-openbao"], ENV, console) == 0
    assert codex_slots.read() == {2: "spent"}


class OneUse:
    """The token service: a renewal key works once, and using it again ends the login."""

    def __init__(self) -> None:
        self.used: list[str] = []

    def __call__(self, key: str) -> dict[str, str]:
        assert key not in self.used, "a renewal key was used twice"
        self.used.append(key)
        return {"access_token": _access("full", 10 + len(self.used)), "refresh_token": f"{key}+"}


@pytest.mark.feature("agentup-codex-slot")
@pytest.mark.parametrize("store", ["local", "openbao"])
def test_a_session_on_a_slot_and_the_refresh_never_renew_one_key_twice(home: Path, store: str) -> None:
    _hold({1: "full"})
    _save("full", days=1, key="key")
    environ = {**AUTHORITY, **BAO_ENV, "AGENTIHOOKS_AICODE_TOKEN_STORE": store}
    bao = FakeBao({"AH_CX_TOKEN_full": _access("full", 1), "AH_CX_REFRESH_full": "key"})
    service = OneUse()
    child = _codex(home, "--slot", "1", environ={"AH_CX_TOKEN_full": _access("full", 1)})[1].children[0]
    deps = codex_refresh.Deps(grant=service, opener=bao, now=lambda: NOW)
    assert codex_refresh.main([], environ, deps) == 0
    reachable = [value for value in child.values() if "key" in value]
    assert (reachable, child.get("CODEX_HOME")) == ([], None)
    assert codex_refresh.main(["--force", "full"], environ, deps) == 0
    assert service.used == ["key", "key+"]
    pool = {"AH_CX_TOKEN_full": bao.data["AH_CX_TOKEN_full"]}
    assert codex_slots.start("1", pool) == ("full", _access("full", 12))


@pytest.mark.feature("agentup-codex-slot")
def test_a_sign_in_waits_for_a_running_refresh_and_its_login_stays(home: Path) -> None:
    _hold({1: "full"})
    _save("full", days=1, key="key")
    granted, signed = threading.Event(), threading.Event()
    codes: list[int] = []

    def sign_in() -> None:
        assert granted.wait(10)
        inner = _sign_in("full", days=20)

        def run(argv: Sequence[str], env: Mapping[str, str], **_kwargs: object) -> object:
            done = inner(argv, env)
            signed.set()
            return done

        codes.append(_login("--slot", "1", run=run))

    def grant(key: str) -> dict[str, str]:
        granted.set()
        assert signed.wait(10)
        assert _tokens("full")["refresh_token"] == "key"
        return {"access_token": _access("full", 10), "refresh_token": "key+"}

    login = threading.Thread(target=sign_in)
    login.start()
    codex_refresh.main([], AUTHORITY, codex_refresh.Deps(grant=grant, now=lambda: NOW))
    login.join(20)
    assert codes == [0]
    assert _tokens("full") == {"access_token": _access("full", 20), "refresh_token": "new-key"}


@pytest.mark.feature("agentup-codex-slot")
def test_a_launch_without_a_slot_still_picks_by_quota_and_writes_no_slot(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: reservation.SlotGate("codex", frozenset()))
    code, started = _codex(home)
    assert code == 0
    assert started.children[0]["CODEX_ACCESS_TOKEN"] == ENV["AH_CX_TOKEN_full"]
    assert not codex_slots.path().exists()
