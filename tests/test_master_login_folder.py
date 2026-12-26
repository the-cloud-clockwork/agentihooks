"""A master's session runs in a linked folder of its own; its slot folder holds the login and nothing of the profile."""

import json
import os
from collections.abc import Mapping
from pathlib import Path

import pytest

from scripts import aicode_tokens, openbao_kv
from scripts import master_claude_login as login
from scripts import master_login_chain as chain
from scripts.claude_config import ROUTE_FOLDER
from scripts.profiles import binding, homes, render
from scripts.routing import claude_ai, login_folder_check, native_login

ACCOUNT = {"emailAddress": "master@example.com"}
FOUND = "masteratexample_com"
GRANT = {"accessToken": "access", "refreshToken": "refresh", "expiresAt": 2000}
LOGIN_FILES = {login.CREDENTIALS, login.CONFIG}
STORE = "CLAUDE_SECURESTORAGE_CONFIG_DIR"


@pytest.fixture(autouse=True)
def quiet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    monkeypatch.delenv(binding.REPORT, raising=False)


@pytest.fixture
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(render, "rendered_root", lambda: tmp_path / "ah" / "profiles")
    return tmp_path / "ah"


def _render(out: Path, persona: str) -> Path:
    out.mkdir(parents=True)
    (out / "settings.json").write_text("{}")
    (out / "CLAUDE.md").write_text(persona)
    (out / login.CONFIG).write_text(json.dumps({"mcpServers": {"a": {}}}))
    (out / "skills" / "one").mkdir(parents=True)
    (out / "skills" / "one" / "SKILL.md").write_text("skill")
    return out


@pytest.fixture
def rendered(ah: Path) -> Path:
    return _render(ah / "profiles" / ".homes" / "master" / "abc-1" / "claude", "persona")


def _environ(rendered: Path, name: str = "master@a-1") -> dict[str, str]:
    return {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_AGENT_NAME": name, "CLAUDE_CONFIG_DIR": str(rendered)}


def _slot(number: int = 1) -> Path:
    target = login.home(number)
    target.mkdir(parents=True)
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: GRANT}))
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    return target


def _folder(ah: Path, name: str = "master@a-1") -> Path:
    return ah / ROUTE_FOLDER / aicode_tokens.slug(name) / "claude"


def _entries(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()}


@pytest.mark.feature("master-session-linked-folder")
def test_a_master_launch_runs_in_a_linked_folder_of_its_own_and_keeps_its_login_in_the_slot(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    monkeypatch.chdir(tmp_path)
    executed: list[dict[str, str]] = []
    monkeypatch.setattr(login.os, "execvpe", lambda binary, argv, env: executed.append(env))
    login.launch_claude("/opt/claude", [], _environ(rendered), "")
    (env,) = executed
    home = Path(env["CLAUDE_CONFIG_DIR"])
    assert home == _folder(ah)
    assert env[STORE] == str(slot)
    for name in ("CLAUDE.md", "settings.json", "skills"):
        assert (home / name).is_symlink() and (home / name).resolve() == (rendered / name).resolve()
    assert not (home / login.CREDENTIALS).exists()
    assert json.loads((home / login.CONFIG).read_text())[login.ACCOUNT] == ACCOUNT
    assert _entries(slot) == LOGIN_FILES


@pytest.mark.feature("master-session-linked-folder")
def test_the_front_door_launch_runs_in_a_linked_folder_of_its_own(ah: Path, rendered: Path, tmp_path: Path) -> None:
    slot = _slot()
    child, found, number = claude_ai._front(_environ(rendered), tmp_path)
    home = Path(child["CLAUDE_CONFIG_DIR"])
    assert (found, number, home) == (FOUND, 1, _folder(ah))
    assert child[STORE] == str(slot)
    assert (home / "CLAUDE.md").is_symlink() and (home / "CLAUDE.md").read_text() == "persona"
    assert _entries(slot) == LOGIN_FILES


@pytest.mark.feature("master-session-linked-folder")
def test_a_folder_that_is_the_login_folder_of_no_slot_is_refused_by_name(
    ah: Path, rendered: Path, tmp_path: Path
) -> None:
    with pytest.raises(login.LoginRefused, match=f"^{tmp_path} is the login folder of no slot$"):
        claude_ai.session(_environ(rendered), tmp_path, FOUND)


@pytest.mark.feature("master-session-linked-folder")
def test_what_an_older_version_copied_into_a_slot_is_set_aside_and_never_deleted(
    ah: Path, rendered: Path, tmp_path: Path
) -> None:
    slot = _slot()
    (slot / "CLAUDE.md").write_text("copied persona")
    (slot / "settings.json").write_text("{}")
    (slot / binding.FILE).write_text("{}")
    (slot / "plans").mkdir()
    (slot / "plans" / "kept.md").write_text("a plan")
    assert login.prepare(_environ(rendered), tmp_path) == (slot, FOUND)
    assert _entries(slot) == LOGIN_FILES
    assert json.loads((slot / login.CREDENTIALS).read_text()) == {login.GRANT: GRANT}
    assert json.loads((slot / login.CONFIG).read_text())[login.ACCOUNT] == ACCOUNT
    (aside,) = login.root().glob("copy-*")
    assert (aside / "CLAUDE.md").read_text() == "copied persona"
    assert (aside / "plans" / "kept.md").read_text() == "a plan"


@pytest.mark.feature("master-session-linked-folder")
def test_a_slot_another_master_still_runs_in_is_left_as_it_is(ah: Path, rendered: Path, tmp_path: Path) -> None:
    slot = _slot()
    (slot / "CLAUDE.md").write_text("the persona a running master reads")
    login.claim("master@old-1", os.getppid())
    child, _, _ = claude_ai._front(_environ(rendered), tmp_path)
    assert (slot / "CLAUDE.md").read_text() == "the persona a running master reads"
    assert not list(login.root().glob("copy-*"))
    assert (Path(child["CLAUDE_CONFIG_DIR"]), child[STORE]) == (_folder(ah), str(slot))


def _process_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: Path, store: Path) -> None:
    listed = tmp_path / "proc" / "41"
    listed.mkdir(parents=True)
    (listed / "environ").write_bytes(f"CLAUDE_CONFIG_DIR={config}\0{STORE}={store}\0".encode())
    monkeypatch.setattr(homes, "PROC", tmp_path / "proc")


@pytest.mark.feature("master-session-linked-folder")
def test_a_start_that_is_no_front_door_sets_an_older_copy_aside_too(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    (slot / "CLAUDE.md").write_text("copied persona")
    (slot / "skills").mkdir()
    _process_table(tmp_path, monkeypatch, _folder(ah), slot)
    child, found, number = claude_ai.prepare(_environ(rendered, "slave@a-1"), tmp_path, 1)
    assert (found, number, child[STORE]) == (FOUND, 1, str(slot))
    assert _entries(slot) == LOGIN_FILES
    assert json.loads((slot / login.CREDENTIALS).read_text()) == {login.GRANT: GRANT}
    (aside,) = login.root().glob("copy-*")
    assert (aside / "CLAUDE.md").read_text() == "copied persona"
    assert (aside / "skills").is_dir()


@pytest.mark.feature("master-session-linked-folder")
@pytest.mark.parametrize("front_door", [True, False])
def test_a_slot_a_live_process_runs_in_without_a_claim_is_left_as_it_is_by_every_start(
    front_door: bool, ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    (slot / "CLAUDE.md").write_text("the persona a running session reads")
    _process_table(tmp_path, monkeypatch, slot, slot)
    restored: list[Path] = []
    monkeypatch.setattr(login, "restore", lambda stored, target, force=False: bool(restored.append(target)))
    if front_door:
        child, _, _ = claude_ai._front(_environ(rendered), tmp_path)
    else:
        child, _, _ = claude_ai.prepare(_environ(rendered, "slave@a-1"), tmp_path, 1)
    assert (slot / "CLAUDE.md").read_text() == "the persona a running session reads"
    assert not list(login.root().glob("copy-*"))
    assert restored == []
    assert child[STORE] == str(slot)


@pytest.mark.feature("master-session-linked-folder")
def test_a_slot_without_a_login_is_restored_though_a_process_names_its_folder(
    ah: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    (slot / login.CREDENTIALS).unlink()
    (slot / "CLAUDE.md").write_text("copied persona")
    _process_table(tmp_path, monkeypatch, slot, slot)
    restored: list[Path] = []
    monkeypatch.setattr(login, "restore", lambda stored, target, force=False: bool(restored.append(target)))
    claude_ai._restored(None, 1, {}, "slave@a-1")
    assert restored == [slot]
    assert _entries(slot) == {login.CONFIG}


@pytest.mark.feature("master-session-linked-folder")
def test_an_older_copy_is_set_aside_once_every_other_holder_runs_in_a_folder_of_its_own(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    (slot / "CLAUDE.md").write_text("copied persona")
    login.claim("master@old-1", 1)
    with monkeypatch.context() as first:
        first.setattr(login.os, "getpid", os.getppid)
        claude_ai._front(_environ(rendered, "master@rig-1"), tmp_path)
    assert (slot / "CLAUDE.md").read_text() == "copied persona"
    login._drop(login.root(), "master@old-1", 1)
    claude_ai._front(_environ(rendered, "master@rig-2"), tmp_path)
    assert login.holders(login.root()) == {"master@rig-1": os.getppid(), "master@rig-2": os.getpid()}
    assert _entries(slot) == LOGIN_FILES
    (aside,) = login.root().glob("copy-*")
    assert (aside / "CLAUDE.md").read_text() == "copied persona"


@pytest.mark.feature("master-session-linked-folder")
def test_a_login_in_progress_on_a_slot_keeps_a_joining_master_from_touching_it(
    ah: Path, rendered: Path, tmp_path: Path
) -> None:
    slot = _slot()
    (slot / "backups").mkdir()
    login.claim("master@browser-1", os.getppid(), alone=True)
    claude_ai._front(_environ(rendered), tmp_path)
    assert (slot / "backups").is_dir()
    assert not list(login.root().glob("copy-*"))


@pytest.mark.feature("master-session-linked-folder")
def test_a_login_file_is_replaced_whole_so_a_reader_never_meets_half_of_it(
    ah: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    before = (slot / login.CREDENTIALS).read_bytes()

    def torn(path: Path, text: str) -> None:
        path.write_bytes(text[:5].encode())
        raise OSError("no space left")

    with monkeypatch.context() as broken, pytest.raises(OSError, match="no space left"):
        broken.setattr(Path, "write_text", torn)
        login._write(slot / login.CREDENTIALS, {login.GRANT: {"accessToken": "renewed"}})
    assert (slot / login.CREDENTIALS).read_bytes() == before
    assert _entries(slot) == LOGIN_FILES


@pytest.mark.feature("master-session-linked-folder")
def test_two_writers_of_one_slot_file_each_stage_a_file_of_their_own(ah: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slot = _slot()
    real, first = Path.replace, [True]

    def replace(staged: Path, target: Path) -> Path:
        if first:
            first.clear()
            login._write(slot / login.CONFIG, {"writer": "second"})
        return real(staged, target)

    monkeypatch.setattr(Path, "replace", replace)
    login._write(slot / login.CONFIG, {"writer": "first"})
    assert json.loads((slot / login.CONFIG).read_text()) == {"writer": "first"}
    assert _entries(slot) == LOGIN_FILES


@pytest.mark.feature("master-session-linked-folder")
def test_what_claude_code_keeps_beside_the_login_and_the_account_file_stays_in_the_slot(
    ah: Path, rendered: Path, tmp_path: Path
) -> None:
    slot = _slot()
    beside = {f"{login.CREDENTIALS}.lock", f"{login.CONFIG}.backup"}
    for name in (*beside, "CLAUDE.md"):
        (slot / name).write_text("{}")
    login.prepare(_environ(rendered), tmp_path)
    assert _entries(slot) == LOGIN_FILES | beside


@pytest.mark.feature("master-session-linked-folder")
def test_a_browser_login_inside_a_taken_slot_keeps_a_joining_master_from_touching_it(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot, own = _slot(), os.getpid()
    expired, during = [True], list[tuple[set[str], list[Path]]]()

    def check(environ: Mapping[str, str], account: str) -> dict[str, object]:
        if expired and environ["AGENTIHOOKS_AGENT_NAME"] == "master@a-1":
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    def authorize(environ: Mapping[str, str], target: Path) -> str:
        (target / "backups").mkdir()
        with monkeypatch.context() as second:
            second.setattr(login.os, "getpid", lambda: own)
            claude_ai._front(_environ(rendered, "master@rig-2"), tmp_path)
        during.append((_entries(target), list(login.root().glob("copy-*"))))
        expired.clear()
        return "success"

    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(chain, "authorize", authorize)
    monkeypatch.setattr(chain, "notification", lambda *_: None)
    monkeypatch.setattr(login.os, "getpid", os.getppid)
    assert login.prepare_launch(_environ(rendered), tmp_path) == (slot, FOUND)
    assert during == [(LOGIN_FILES | {"backups"}, [])]


@pytest.mark.feature("master-session-linked-folder")
def test_two_masters_on_one_slot_each_read_their_own_profile(
    ah: Path, rendered: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    other = _render(ah / "profiles" / ".homes" / "doctor" / "abc-2" / "claude", "doctor persona")
    with monkeypatch.context() as first:
        first.setattr(login.os, "getpid", os.getppid)
        rig, _, _ = claude_ai._front(_environ(rendered, "master@rig-1"), tmp_path)
    doctor, _, _ = claude_ai._front(_environ(other, "master@doctor-1"), tmp_path)
    assert rig[STORE] == doctor[STORE] == str(slot)
    assert (Path(rig["CLAUDE_CONFIG_DIR"]) / "CLAUDE.md").read_text() == "persona"
    assert (Path(doctor["CLAUDE_CONFIG_DIR"]) / "CLAUDE.md").read_text() == "doctor persona"
    assert _entries(slot) == LOGIN_FILES


@pytest.mark.feature("master-session-linked-folder")
def test_the_stop_checkpoint_finds_the_slot_by_the_storage_variable(ah: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    slot = _slot(2)
    kept: list[tuple[Path, int]] = []
    monkeypatch.setattr(login, "keep", lambda bao, target, epoch, number: kept.append((target, number)) or True)
    monkeypatch.setattr(login.openbao_kv, "from_env", lambda environ: "bao")
    monkeypatch.setattr(login, "stored", lambda bao, number=None: {})
    assert login.checkpoint({"CLAUDE_CONFIG_DIR": str(_folder(ah)), STORE: str(slot)}) is True
    assert login.checkpoint({"CLAUDE_CONFIG_DIR": str(_folder(ah))}) is False
    assert kept == [(slot, 2)]


@pytest.mark.feature("master-session-linked-folder")
def test_the_login_check_runs_in_the_linked_folder_and_leaves_nothing_in_the_slot(
    ah: Path, rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slot = _slot()
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(
        native_login, "check", lambda environ, account: seen.append((environ["CLAUDE_CONFIG_DIR"], environ[STORE]))
    )
    assert login.checked(slot, _environ(rendered), FOUND) is True
    assert seen == [(str(_folder(ah)), str(slot))]
    assert _entries(slot) == LOGIN_FILES


@pytest.mark.feature("master-session-linked-folder")
def test_the_profile_report_of_a_master_launch_is_rehomed_onto_its_linked_folder(
    ah: Path, rendered: Path, tmp_path: Path
) -> None:
    _slot()
    (rendered / "CLAUDE.md").write_text(binding.persona("persona"))
    (rendered.parent / "claude.sources.json").write_text("[]")
    binding.write(rendered, "master", "claude")
    report = tmp_path / "report.json"
    binding.request(report, "master", "claude", rendered)
    child, _, _ = claude_ai._front({**_environ(rendered), binding.REPORT: str(report)}, tmp_path)
    home, found = Path(child["CLAUDE_CONFIG_DIR"]), json.loads(report.read_text())
    assert home == _folder(ah)
    assert found["rendered"] == json.loads((home / binding.FILE).read_text())
    assert (found["rendered"]["home"], found["state"]) == (str(home.resolve()), "pending")


@pytest.mark.feature("master-session-linked-folder")
def test_the_login_folder_check_reads_the_folder_of_a_master(ah: Path, rendered: Path, tmp_path: Path) -> None:
    _slot()
    child, _, _ = claude_ai._front(_environ(rendered), tmp_path)
    assert login_folder_check.differences(child) == []
    settings = Path(child["CLAUDE_CONFIG_DIR"]) / "settings.json"
    settings.unlink()
    settings.write_text("{}")
    assert login_folder_check.differences(child) == ["settings.json"]
