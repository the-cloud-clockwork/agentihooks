"""A machine without the right to renew takes a login another machine renewed from OpenBao, before its own one ends."""

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.lifecycle import codex_refresh_kick, codex_take_over_kick, login_warning_kick, mcp_kick, start_kicks
from scripts import aicode_tokens, codex_login, codex_refresh
from tests.codex_fakes import BAO_TOKEN, BAO_URL, FakeBao, access_token

BAO_ENV = {"OPENBAO_URL": BAO_URL, "OPENBAO_TOKEN": BAO_TOKEN}
FLAG = {aicode_tokens.REFRESH_FLAG: "true"}
USED, NEXT = "rt-used", "rt-next"
OLD, NEW = access_token(4), access_token(10)
HERE, ELSEWHERE = "hive-gq8n", "hive-j5ba"


@pytest.fixture(autouse=True)
def authority(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Name the machine that renews; another one than this, until a test says otherwise."""

    def select(name: str) -> None:
        monkeypatch.setattr("scripts.codex_authority.configured", lambda: name)

    monkeypatch.setattr("scripts.codex_authority.machine", lambda: HERE)
    select(ELSEWHERE)
    return select


def _plant(slug: str = "alpha", access: str = OLD, refresh: str = USED, block: str | None = None) -> Path:
    home = codex_login.homes() / slug
    home.mkdir(parents=True)
    tokens = {"access_token": access, "refresh_token": refresh, "id_token": "id-kept"}
    (home / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": tokens}))
    aicode_tokens.write_rc(aicode_tokens.rc_file(), {f"AH_CX_TOKEN_{slug}": block or access})
    return home / "auth.json"


def _vault(slug: str = "alpha", access: str = NEW, refresh: str = NEXT) -> FakeBao:
    return FakeBao({f"AH_CX_TOKEN_{slug}": access, f"AH_CX_REFRESH_{slug}": refresh})


def _take_over(bao: FakeBao, environ: dict[str, str] | None = None) -> int:
    grant = Mock(side_effect=AssertionError("a renewal was asked"))
    return codex_refresh.take_over({**BAO_ENV, **(environ or {})}, codex_refresh.Deps(grant=grant, opener=bao))


def _block() -> str:
    return aicode_tokens.rc_file().read_text()


@pytest.mark.feature("codex-newer-login-taken-over")
@pytest.mark.parametrize("flag", [{}, FLAG])
def test_a_newer_pair_replaces_the_local_one_while_that_is_still_alive(
    capsys: pytest.CaptureFixture[str], flag: dict[str, str]
) -> None:
    path, bao = _plant(), _vault()
    assert _take_over(bao, flag) == 1
    saved = json.loads(path.read_text())
    assert saved["tokens"] == {"access_token": NEW, "refresh_token": NEXT, "id_token": "id-kept"}
    assert saved["auth_mode"] == "chatgpt"
    assert path.stat().st_mode & 0o777 == 0o600
    assert f"export AH_CX_TOKEN_alpha={NEW}\n" in _block() and OLD not in _block()
    assert not bao.writes
    out = capsys.readouterr()
    assert "alpha" in out.out and "2027-01-25" in out.out
    assert not any(value in out.out + out.err for value in (OLD, NEW, USED, NEXT, BAO_TOKEN))


@pytest.mark.feature("codex-newer-login-taken-over")
def test_a_second_turn_changes_nothing() -> None:
    path, bao = _plant(), _vault()
    assert _take_over(bao) == 1
    kept = path.read_bytes(), _block()
    assert _take_over(bao) == 0
    assert (path.read_bytes(), _block()) == kept


@pytest.mark.feature("codex-newer-login-taken-over")
@pytest.mark.parametrize("local", [NEW, access_token(11)])
def test_a_local_copy_as_new_or_newer_stays_byte_for_byte(local: str) -> None:
    path = _plant(access=local, refresh="rt-own")
    kept = path.read_bytes(), _block()
    assert _take_over(_vault()) == 0
    assert (path.read_bytes(), _block()) == kept


@pytest.mark.feature("codex-newer-login-taken-over")
@pytest.mark.parametrize("remote", [NEW, access_token(1)])
def test_a_machine_with_the_right_takes_nothing_over(authority: Callable[[str], None], remote: str) -> None:
    authority(HERE)
    path, bao = _plant(), _vault(access=remote)
    kept = path.read_bytes(), _block()
    assert _take_over(bao, FLAG) == 0
    assert (path.read_bytes(), _block()) == kept and not bao.requests


@pytest.mark.feature("codex-newer-login-taken-over")
@pytest.mark.parametrize("workspace", ["ws-other", ""])
def test_the_login_of_another_or_an_unnamed_account_under_the_same_name_stays(workspace: str) -> None:
    path = _plant()
    kept = path.read_bytes(), _block()
    assert _take_over(_vault(access=access_token(10, workspace=workspace))) == 0
    assert (path.read_bytes(), _block()) == kept


@pytest.mark.feature("codex-newer-login-taken-over")
@pytest.mark.parametrize(
    "held",
    [
        {"AH_CX_TOKEN_alpha": NEW},
        {"AH_CX_REFRESH_alpha": NEXT},
        {"AH_CX_TOKEN_alpha": "no-date", "AH_CX_REFRESH_alpha": NEXT},
        {"AH_CX_TOKEN_beta": NEW, "AH_CX_REFRESH_beta": NEXT},
    ],
)
def test_half_a_pair_an_undated_one_or_a_login_not_kept_here_changes_nothing(held: dict[str, str]) -> None:
    path = _plant()
    kept = path.read_bytes(), _block()
    assert _take_over(FakeBao(held)) == 0
    assert (path.read_bytes(), _block()) == kept
    assert [home.name for home in codex_login.homes().iterdir()] == ["alpha"]


@pytest.mark.feature("codex-newer-login-taken-over")
def test_an_old_token_in_the_shell_block_alone_is_replaced_and_no_login_is_made() -> None:
    aicode_tokens.write_rc(aicode_tokens.rc_file(), {"AH_CX_TOKEN_alpha": OLD})
    assert _take_over(_vault()) == 1
    assert f"export AH_CX_TOKEN_alpha={NEW}\n" in _block() and NEXT not in _block()
    assert not codex_login.homes().exists()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_a_block_older_than_the_folder_follows_the_vault_and_the_folder_stays() -> None:
    path = _plant(access=NEW, refresh="rt-own", block=OLD)
    kept = path.read_bytes()
    assert _take_over(_vault()) == 1
    assert path.read_bytes() == kept and f"export AH_CX_TOKEN_alpha={NEW}\n" in _block()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_an_openbao_that_does_not_answer_leaves_the_local_copy(capsys: pytest.CaptureFixture[str]) -> None:
    path = _plant()
    kept = path.read_bytes(), _block()
    opener = Mock(side_effect=OSError("no route"))
    assert codex_refresh.take_over(BAO_ENV, codex_refresh.Deps(opener=opener)) == 0
    assert "OpenBao read failed" in capsys.readouterr().out
    assert codex_refresh.take_over({}, codex_refresh.Deps(opener=opener)) == 0
    assert opener.call_count == 1 and (path.read_bytes(), _block()) == kept


@pytest.mark.feature("codex-newer-login-taken-over")
def test_a_sign_in_or_renewal_that_runs_is_never_crossed() -> None:
    path, bao = _plant(), _vault()
    kept = path.read_bytes(), _block()
    with codex_refresh.exclusive() as held:
        assert held
        assert _take_over(bao) == 0
    assert (path.read_bytes(), _block()) == kept and not bao.requests


@pytest.mark.feature("codex-newer-login-taken-over")
def test_one_login_that_cannot_be_written_does_not_hold_the_next(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    alpha, beta = _plant("alpha"), _plant("beta")
    save = codex_refresh._save_auth  # pyright: ignore[reportPrivateUsage]

    def failing(path: Path, fresh: dict[str, str], now: float) -> None:
        if path == alpha:
            raise OSError(28, "No space left on device")
        save(path, fresh, now)

    monkeypatch.setattr(codex_refresh, "_save_auth", failing)
    bao = FakeBao({**_vault("alpha").data, **_vault("beta").data})
    assert _take_over(bao) == 1
    assert "alpha: write failed" in capsys.readouterr().out
    assert json.loads(beta.read_text())["tokens"]["refresh_token"] == NEXT


@pytest.mark.feature("codex-newer-login-taken-over")
def test_a_shell_block_that_could_not_be_written_follows_at_the_next_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    path, bao = _plant(), _vault()
    with monkeypatch.context() as full:
        full.setattr(aicode_tokens, "update_existing", Mock(side_effect=OSError(28, "No space left on device")))
        assert _take_over(bao) == 0
    assert json.loads(path.read_text())["tokens"]["refresh_token"] == NEXT and OLD in _block()
    assert _take_over(bao) == 1
    assert NEW in _block() and OLD not in _block()


@pytest.fixture
def fork(monkeypatch: pytest.MonkeyPatch) -> Mock:
    started = Mock()
    monkeypatch.setattr(codex_take_over_kick, "fork_and_call", started)
    return started


@pytest.mark.feature("codex-newer-login-taken-over")
def test_the_kick_starts_one_turn_and_the_next_a_quarter_of_an_hour_later(tmp_path: Path, fork: Mock) -> None:
    assert codex_take_over_kick.kick(tmp_path, BAO_ENV)
    assert fork.call_args.args == (codex_take_over_kick.turn,)
    assert not codex_take_over_kick.kick(tmp_path, BAO_ENV)
    stamp = tmp_path / codex_take_over_kick.STAMP
    early = time.time() - 14 * 60
    os.utime(stamp, (early, early))
    assert not codex_take_over_kick.kick(tmp_path, BAO_ENV)
    at = time.time() - 15 * 60
    os.utime(stamp, (at, at))
    assert codex_take_over_kick.kick(tmp_path, BAO_ENV)
    assert fork.call_count == 2


@pytest.mark.feature("codex-newer-login-taken-over")
@pytest.mark.parametrize("environ", [{}, {"OPENBAO_URL": BAO_URL}, {"OPENBAO_TOKEN": BAO_TOKEN}])
def test_the_kick_pays_nothing_without_openbao(tmp_path: Path, fork: Mock, environ: dict[str, str]) -> None:
    assert not codex_take_over_kick.kick(tmp_path, environ)
    fork.assert_not_called()
    assert not (tmp_path / codex_take_over_kick.STAMP).exists()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_the_kick_pays_nothing_on_the_machine_that_renews(
    tmp_path: Path, fork: Mock, authority: Callable[[str], None]
) -> None:
    authority(HERE)
    assert not codex_take_over_kick.kick(tmp_path, {**BAO_ENV, **FLAG})
    fork.assert_not_called()
    assert not (tmp_path / codex_take_over_kick.STAMP).exists()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_a_kick_that_cannot_keep_its_stamp_starts_nothing_and_never_breaks_its_caller(
    tmp_path: Path, fork: Mock
) -> None:
    taken = tmp_path / "state"
    taken.write_text("a file where the folder belongs")
    assert not codex_take_over_kick.kick(taken, BAO_ENV)
    fork.assert_not_called()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_a_turn_runs_the_take_over(monkeypatch: pytest.MonkeyPatch) -> None:
    taken = Mock()
    monkeypatch.setattr(codex_refresh, "take_over", taken)
    codex_take_over_kick.turn()
    taken.assert_called_once_with()


@pytest.mark.feature("codex-newer-login-taken-over")
def test_a_session_start_asks_the_kick(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = Mock()
    monkeypatch.setattr(codex_take_over_kick, "kick", asked)
    for other in (codex_refresh_kick, login_warning_kick, mcp_kick):
        monkeypatch.setattr(other, "kick", Mock())
    start_kicks.kick()
    asked.assert_called_once_with()
