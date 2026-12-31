"""The number of a Codex account: given once, kept for good, and picked with ``agentihooks codex --slot N``."""

import json
import stat
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from hooks.context import account_sessions
from scripts import agents_quota, codex_login, codex_router, codex_slots, install, openbao_step
from scripts.claude_quota_balancer import QuotaWindow
from scripts.codex_quota import CodexQuota
from tests.codex_fakes import NOW, access_token

FULL = access_token(10, workspace="ws-full")
SPENT = access_token(10, workspace="ws-spent")
LATER = access_token(10, workspace="ws-later")
DEAD = access_token(-1, workspace="ws-dead")
ENV = {"AH_CX_TOKEN_spent": SPENT, "AH_CX_TOKEN_full": FULL, "AH_CX_TOKEN_dead": DEAD}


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
                NOW, "team", seven_day=QuotaWindow(used=used[account.name]), expired=account.name in expired
            )
            for account in pool
            if account.name in used
        }

    monkeypatch.setattr(codex_router, "quotas", quotas)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(codex_router.time, "time", lambda: NOW)
    monkeypatch.setattr(codex_router, "codex_sessions_by_account", dict)
    monkeypatch.setattr(codex_router, "probe", lambda account, environ, run: None)
    _week_used(monkeypatch, {"spent": 80.0, "full": 5.0, "dead": 0.0, "later": 0.0})
    return tmp_path


def _codex(home: Path, *argv: str, environ: Mapping[str, str] = ENV) -> tuple[int, Started]:
    started = Started()
    active = {**environ, "HOME": str(home)}
    return codex_router.main(list(argv), active, started.execvpe, started.run), started


def _names() -> list[str]:
    return json.loads(codex_slots.path().read_text())


@pytest.mark.parametrize("flag", [["--slot", "2"], ["--slot=2"]])
@pytest.mark.feature("agentup-codex-slot")
def test_a_slot_starts_codex_on_its_account_and_never_reaches_codex(home: Path, flag: list[str]) -> None:
    code, started = _codex(home, *flag, "resume", "--last")
    assert code == 0
    assert started.children[0]["CODEX_ACCESS_TOKEN"] == SPENT
    assert started.codex[0][-2:] == ["resume", "--last"]
    assert not [word for word in started.codex[0] if "slot" in word]


@pytest.mark.feature("agentup-codex-slot")
def test_the_first_run_numbers_every_valid_login_most_week_left_first(home: Path) -> None:
    assert _codex(home, "--slot", "1")[0] == 0
    assert _names() == ["full", "spent"]


@pytest.mark.feature("agentup-codex-slot")
def test_an_account_the_usage_read_calls_expired_gets_no_number(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _week_used(monkeypatch, {"spent": 80.0, "full": 5.0}, expired=["full"])
    assert codex_slots.assign(ENV) == {"spent": 1}


@pytest.mark.feature("agentup-codex-slot")
def test_the_number_file_holds_names_and_no_token(home: Path) -> None:
    codex_slots.assign(ENV)
    text = codex_slots.path().read_text()
    assert codex_slots.path().parent == home / "state"
    assert not [token for token in (FULL, SPENT, DEAD) if token in text]
    assert stat.S_IMODE(codex_slots.path().stat().st_mode) == 0o600


@pytest.mark.feature("agentup-codex-slot")
def test_a_number_stays_with_its_account_when_its_login_expires(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    codex_slots.assign(ENV)
    expired = {**ENV, "AH_CX_TOKEN_full": access_token(-1, workspace="ws-full"), "AH_CX_TOKEN_later": LATER}
    assert codex_slots.assign(expired) == {"full": 1, "spent": 2, "later": 3}
    code, started = _codex(home, "--slot", "1", environ=expired)
    assert (code, started.codex, started.others) == (3, [], [])
    said = capsys.readouterr().err
    assert "slot 1 is full" in said and "agentihooks codex login full" in said


@pytest.mark.parametrize("chosen", [["--slot", "9"], ["--slot=two"], ["--slot", ""], ["--slot"], ["--slot", "0"]])
@pytest.mark.feature("agentup-codex-slot")
def test_a_number_no_account_has_refuses_and_starts_nothing(
    home: Path, chosen: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    code, started = _codex(home, "resume", *chosen)
    assert (code, started.codex, started.others) == (3, [], [])
    assert "1 full, 2 spent" in capsys.readouterr().err


@pytest.mark.feature("agentup-codex-slot")
def test_a_slot_whose_token_is_gone_names_the_login(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    codex_slots.assign(ENV)
    code, started = _codex(home, "--slot", "1", environ={"AH_CX_TOKEN_spent": SPENT})
    assert (code, started.codex) == (3, [])
    assert "agentihooks codex login full" in capsys.readouterr().err


@pytest.mark.feature("agentup-codex-slot")
def test_a_slot_and_a_route_together_refuse(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, started = _codex(home, "--slot", "1", "--route", "spent")
    assert (code, started.codex) == (3, [])
    assert "--route" in capsys.readouterr().err


@pytest.mark.feature("agentup-codex-slot")
def test_a_launch_without_a_slot_writes_no_number(home: Path) -> None:
    assert _codex(home, "--route", "spent")[0] == 0
    assert not codex_slots.path().exists()


@pytest.mark.feature("agentup-codex-slot")
def test_a_session_routed_to_one_account_gives_no_number(home: Path) -> None:
    assert codex_slots.assign({"AH_CX_TOKEN_spent": SPENT, "CODEX_ACCESS_TOKEN": SPENT}) == {}
    assert not codex_slots.path().exists()


@pytest.mark.parametrize("text", ["{", '{"1": "full"}', "[1]"])
@pytest.mark.feature("agentup-codex-slot")
def test_a_number_file_that_cannot_be_read_refuses_and_is_left_as_it_is(
    home: Path, text: str, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_slots.path().parent.mkdir(parents=True)
    codex_slots.path().write_text(text)
    code, started = _codex(home, "--slot", "1")
    assert (code, started.codex) == (3, [])
    assert str(codex_slots.path()) in capsys.readouterr().err
    assert codex_slots.path().read_text() == text
    assert codex_slots.shown([], {}, ENV, NOW) == {}


@pytest.mark.feature("agentup-codex-slot")
def test_the_slots_command_shows_number_name_and_a_login_to_renew(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_slots.assign(ENV)
    code, started = _codex(home, "slots", environ={"AH_CX_TOKEN_spent": SPENT})
    out = capsys.readouterr().out.splitlines()
    assert (code, started.codex) == (0, [])
    assert out[0].split()[:2] == ["1", "full"] and "agentihooks codex login full" in out[0]
    assert out[1].split() == ["2", "spent"]


@pytest.mark.feature("agentup-codex-slot")
def test_the_slots_command_without_a_login_says_how_to_sign_in(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _codex(home, "slots", environ={})[0] == 1
    assert "agentihooks codex login" in capsys.readouterr().err


def _login(slug: str, environ: Mapping[str, str], token: str) -> int:
    def run(argv: Sequence[str], env: Mapping[str, str], **_kwargs: object) -> "subprocess.CompletedProcess[str]":
        auth = {"tokens": {"access_token": token, "refresh_token": "refresh"}}
        (Path(env["CODEX_HOME"]) / "auth.json").write_text(json.dumps(auth))
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    console = openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: False)
    return codex_login.main([slug, "--no-openbao"], environ, run, console)


@pytest.mark.feature("agentup-codex-slot")
def test_a_later_login_gets_the_next_free_number_and_prints_it(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    codex_slots.assign(ENV)
    assert _login("later", ENV, LATER) == 0
    assert "agentihooks codex --slot 3" in capsys.readouterr().out
    assert _names() == ["full", "spent", "later"]


@pytest.mark.feature("agentup-codex-slot")
def test_signing_in_again_keeps_the_number(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    codex_slots.assign(ENV)
    assert _login("full", ENV, access_token(9, workspace="ws-full")) == 0
    assert "agentihooks codex --slot 1" in capsys.readouterr().out
    assert _names() == ["full", "spent"]


@pytest.mark.feature("agentup-codex-slot")
def test_the_first_login_numbers_the_accounts_that_were_there_too(home: Path) -> None:
    assert _login("later", ENV, LATER) == 0
    assert sorted(_names()) == ["full", "later", "spent"]


@pytest.mark.feature("agentup-codex-slot")
def test_a_login_with_an_unreadable_number_file_still_succeeds(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    codex_slots.path().parent.mkdir(parents=True)
    codex_slots.path().write_text("{")
    assert _login("later", ENV, LATER) == 0
    assert str(codex_slots.path()) in capsys.readouterr().err


@pytest.mark.feature("agentup-codex-slot")
def test_balance_shows_the_number_beside_the_name(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, token in ENV.items():
        monkeypatch.setenv(name, token)
    monkeypatch.setattr(account_sessions, "sessions_by_account", dict)
    monkeypatch.setattr(account_sessions, "codex_sessions_by_account", dict)
    install.cmd_balance(include_fable=False, refresh=False, timeout=1)
    rows = [line.split() for line in capsys.readouterr().out.splitlines()]
    shown = {row[2]: [word for word in row if word.startswith("slot=")] for row in rows if row[1:2] == ["codex"]}
    assert shown == {"full": ["slot=1"], "spent": ["slot=2"], "dead": []}


@pytest.mark.feature("agentup-codex-slot")
def test_a_quota_row_carries_the_number() -> None:
    row = agents_quota.QuotaRow("codex", "full", "OPEN", 0, None, None, None, "", slot=2)
    assert "full slot=2" in agents_quota.render([row], 0)
