"""The seat words smoke leaves no seeded login behind, whether it ends red, stopped or killed. The login is made up, the
terminal server a stand in and no session starts."""

import json
from pathlib import Path
from typing import Any

import pytest

from hooks import proc
from scripts.feature_checks import seat_words_leave_no_login as check
from scripts.swarm import fresh_proof
from scripts.swarm import seat_words_smoke as smoke

pytestmark = pytest.mark.unit
SEEDED: dict[str, dict[str, Any]] = {smoke.login.GRANT: {"accessToken": "made up"}, smoke.login.ACCOUNT: {}}


@pytest.mark.feature("master-seat-words-smoke")
def test_a_red_run_leaves_no_login_and_keeps_its_logs(tmp_path: Path) -> None:
    done = check.ended(tmp_path / "home", "red")
    assert done.returncode == check.ENDINGS["red"], done.stderr
    record = json.loads(done.stdout)
    assert [(run["passed"], run["why"]) for run in record["runs"]] == [(False, "probe")] * 2
    assert all("stand in server" in run["logs"]["herdr.log"] for run in record["runs"])
    assert not check.logins(tmp_path / "home")


@pytest.mark.feature("master-seat-words-smoke")
def test_a_run_red_before_its_first_pane_keeps_its_logs_and_leaves_no_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def furnished(rig: smoke.Rig) -> None:
        (Path(rig.environ["HOME"]) / ".claude").mkdir(parents=True)

    def served(rig: smoke.Rig, name: str, *_: str) -> None:
        (rig.folder / f"{name}.log").write_text("the server found no terminal")

    def never(what: str, *_: Any) -> None:
        assert len(check.logins(tmp_path)) == 2
        raise smoke.Red(f"not in time: {what}")

    monkeypatch.setattr(smoke, "_furnish", furnished)
    monkeypatch.setattr(smoke, "wait", never)
    monkeypatch.setattr(smoke.Rig, "serve", served)
    record = smoke.play("quick", {"HOME": str(tmp_path)}, print, SEEDED)
    assert (record["passed"], record["stage"]) == (False, "throwaway computer")
    assert record["why"] == "not in time: a herdr server"
    assert record["logs"] == {"herdr.log": "the server found no terminal"}
    assert not list((tmp_path / "scratchpad").iterdir())


@pytest.mark.feature("master-seat-words-smoke")
def test_a_stopped_run_removes_both_folders_at_once(tmp_path: Path) -> None:
    home = tmp_path / "home"
    done = check.ended(home, "stopped")
    assert done.returncode == check.ENDINGS["stopped"], done.stderr
    assert not (home / "late").exists()
    assert not list((home / "scratchpad").iterdir())
    servers = [proc.find(int(one.suffix[1:])) for one in (home / "programs").glob("herdr.*")]
    assert len(servers) == 2
    assert all(server is None or server.state == proc.ZOMBIE for server in servers)


@pytest.mark.feature("master-seat-words-smoke")
def test_the_next_look_of_the_hive_takes_the_login_of_a_killed_run_and_leaves_its_logs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    done = check.ended(home, "killed")
    assert done.returncode == check.ENDINGS["killed"], done.stderr
    assert len(check.logins(home)) == 4
    slot = tmp_path / "slot" / smoke.login.CREDENTIALS
    slot.parent.mkdir()
    slot.write_text("a login slot")
    for folder in (home / "scratchpad").iterdir():
        (folder / "home" / "linked").symlink_to(slot.parent)
        (folder / "home" / "former-login-1.json").write_text("made up")
    other = home / "scratchpad" / "another-task" / smoke.login.CREDENTIALS
    other.parent.mkdir()
    other.touch()
    check.looked(home)
    assert check.logins(home) == [other]
    assert not list((home / "scratchpad").glob("words-*/home"))
    assert slot.read_text() == "a login slot"
    assert len(list((home / "scratchpad").glob("words-*/herdr.log"))) == 2


@pytest.mark.feature("master-seat-words-smoke")
def test_the_look_of_the_hive_leaves_a_live_run_its_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def furnished(rig: smoke.Rig) -> None:
        (Path(rig.environ["HOME"]) / ".claude").mkdir(parents=True)

    def ready(*_: Any) -> bool:
        return True

    def pane(*_: Any) -> str:
        return json.dumps({"result": {"root_pane": {"pane_id": "w1:p1"}}})

    monkeypatch.setattr(smoke, "_furnish", furnished)
    monkeypatch.setattr(smoke, "wait", ready)
    monkeypatch.setattr(smoke.Rig, "serve", ready)
    monkeypatch.setattr(smoke.Rig, "run", pane)
    with smoke.computer("quick", {"HOME": str(tmp_path)}, SEEDED):
        seeded = check.logins(tmp_path)
        check.looked(tmp_path)
        assert check.logins(tmp_path) == seeded and len(seeded) == 2
    assert not check.logins(tmp_path)


@pytest.mark.feature("master-seat-words-smoke")
def test_the_fresh_session_check_is_registered_and_holds() -> None:
    assert fresh_proof.CHECKS["seat-words-leave-no-login"] is check.holds
    assert check.holds()
