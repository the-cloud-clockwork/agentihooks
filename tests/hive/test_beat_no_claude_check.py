from pathlib import Path

import pytest

from scripts.swarm.lab_start_check import CannotTell

pytestmark = pytest.mark.feature("hive-beat-no-claude")


def watching(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    from scripts.feature_checks import hive_beat_no_claude as check

    now = [0.0]
    monkeypatch.setattr(check.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(check.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(check, "service_pid", lambda: 10)
    monkeypatch.setattr(check, "descendants", lambda pid: {11: "python"})
    monkeypatch.setattr(check, "completed_beat", lambda: int(now[0] // 15) + 1)
    return now


@pytest.mark.feature("hive-beat-no-claude")
def test_installed_service_has_three_new_beats_and_no_claude_for_one_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    now = watching(monkeypatch)
    assert check.check() is True
    assert now[0] >= 60


@pytest.mark.parametrize("name", ["claude", "claude.exe"])
@pytest.mark.feature("hive-beat-no-claude")
def test_any_claude_descendant_fails_the_observation(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    watching(monkeypatch)
    monkeypatch.setattr(check, "descendants", lambda pid: {11: name})
    assert check.check() is False


@pytest.mark.feature("hive-beat-no-claude")
def test_stalled_complete_beats_do_not_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    watching(monkeypatch)
    monkeypatch.setattr(check, "completed_beat", lambda: 1)
    assert check.check() is False


@pytest.mark.feature("hive-beat-no-claude")
def test_replaced_service_does_not_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    now = watching(monkeypatch)
    monkeypatch.setattr(check, "service_pid", lambda: 10 if now[0] < 30 else 20)
    assert check.check() is False


@pytest.mark.feature("hive-beat-no-claude")
def test_missing_installed_service_is_not_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    watching(monkeypatch)
    monkeypatch.setattr(check, "service_pid", lambda: 0)
    with pytest.raises(CannotTell):
        check.check()


@pytest.mark.feature("hive-beat-no-claude")
def test_descendants_are_read_from_every_service_thread_and_no_other_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    for pid, tid, children, name in [
        (10, 10, "11", "python"),
        (10, 12, "13", "python"),
        (11, 11, "14", "python"),
        (13, 13, "", "helper"),
        (14, 14, "", "claude"),
        (20, 20, "21", "other"),
        (21, 21, "", "claude"),
    ]:
        thread = tmp_path / str(pid) / "task" / str(tid)
        thread.mkdir(parents=True, exist_ok=True)
        (thread / "children").write_text(children)
        (tmp_path / str(pid) / "comm").write_text(name)
    monkeypatch.setattr(check, "PROC", tmp_path)
    assert check.descendants(10) == {11: "python", 13: "helper", 14: "claude"}


@pytest.mark.feature("hive-beat-no-claude")
def test_a_descendant_exiting_during_traversal_does_not_hide_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    thread = tmp_path / "10" / "task" / "10"
    thread.mkdir(parents=True)
    (thread / "children").write_text("11")
    (tmp_path / "11").mkdir()
    (tmp_path / "11" / "comm").write_text("python")
    monkeypatch.setattr(check, "PROC", tmp_path)
    assert check.descendants(10) == {11: "python"}
    with pytest.raises(FileNotFoundError):
        check.descendants(20)


def process(proc: Path, pid: int, *argv: str) -> None:
    (proc / str(pid)).mkdir()
    (proc / str(pid) / "stat").write_text(f"{pid} (python) S 1 {pid} {pid} {'0 ' * 15}7")
    (proc / str(pid) / "cmdline").write_bytes(b"\0".join(word.encode() for word in argv) + b"\0")
    (proc / str(pid) / "comm").write_text("python\n")


@pytest.mark.feature("hive-beat-no-claude")
def test_a_pod_without_systemd_names_its_service_by_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import hive_beat_no_claude as check

    monkeypatch.setattr(check.shutil, "which", lambda name: None)
    monkeypatch.setattr(check, "PROC", tmp_path)
    process(tmp_path, 5, "/opt/venv/bin/python", "/opt/venv/bin/agentihooks", "ledger", "writer", "serve")
    process(tmp_path, 4, "hive", "run")
    process(tmp_path, 6, "bash", "-c", "agentihooks hive run")
    process(tmp_path, 7, "/opt/venv/bin/python", "/opt/venv/bin/other", "hive", "run")
    assert check.service_pid() == 0
    process(tmp_path, 8, "/opt/venv/bin/python", "/opt/venv/bin/agentihooks", "hive", "run")
    assert check.service_pid() == 8
    process(tmp_path, 9, "/opt/venv/bin/python", "/opt/venv/bin/agentihooks", "hive", "run")
    assert check.service_pid() == 0


@pytest.mark.feature("hive-beat-no-claude")
def test_a_machine_with_systemd_still_asks_it_for_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    from subprocess import CompletedProcess

    from scripts.feature_checks import hive_beat_no_claude as check

    def answered(command: list[str], **_: object) -> CompletedProcess[str]:
        return CompletedProcess(command, 0, "42\n", "")

    monkeypatch.setattr(check.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(check.subprocess, "run", answered)
    assert check.service_pid() == 42
