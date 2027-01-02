from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml


@pytest.mark.feature("test-memory-room-one-owner")
@pytest.mark.parametrize("fixture", ["red", "alias", "clean"])
def test_copied_room_checks_are_red_and_shared_calls_are_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fixture: str
) -> None:
    from scripts.ci_memory_room import main

    folder = tmp_path / "tests"
    folder.mkdir()
    source = Path(__file__).parent / "fixtures" / "ci_memory_room" / f"{fixture}.txt"
    (folder / "helper.py").write_text(source.read_text())
    assert main(["--root", str(tmp_path)]) == (0 if fixture == "clean" else 1)
    if fixture != "clean":
        assert "tests/helper.py" in capsys.readouterr().out


@pytest.mark.feature("test-memory-room-one-owner")
def test_another_copy_in_a_legacy_reader_file_is_red(tmp_path: Path) -> None:
    from scripts.ci_memory_room import main

    folder = tmp_path / "tests" / "swarm_ledger"
    folder.mkdir(parents=True)
    source = (Path(__file__).parent / "fixtures" / "ci_memory_room" / "red.txt").read_text()
    legacy = folder / "chrome.py"
    legacy.write_text(source.replace("has_room", "in_memory"))
    assert main(["--root", str(tmp_path)]) == 0
    legacy.write_text(legacy.read_text() + "\n" + source.replace("has_room", "another_copy"))
    assert main(["--root", str(tmp_path)]) == 1


@pytest.mark.feature("test-memory-room-one-owner")
def test_shared_room_reader_preserves_missing_folder_and_free_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import test_memory_room as memory_room

    seen = []

    def usage(folder: Path) -> SimpleNamespace:
        seen.append(folder)
        return SimpleNamespace(free=32 << 20)

    monkeypatch.setattr(memory_room.shutil, "disk_usage", usage)
    assert memory_room.free_bytes(tmp_path / "missing") == 0
    file = tmp_path / "file"
    file.touch()
    assert memory_room.free_bytes(file) == 0
    assert seen == []
    assert memory_room.free_bytes(tmp_path) == 32 << 20
    assert seen == [tmp_path]


@pytest.mark.feature("test-memory-room-one-owner")
def test_current_test_helpers_have_no_unowned_room_readers() -> None:
    from scripts.ci_memory_room import main

    assert main(["--root", str(Path(__file__).resolve().parents[1])]) == 0


@pytest.mark.feature("test-memory-room-one-owner")
def test_both_lint_gates_refuse_copied_room_checks(tmp_path: Path) -> None:
    from scripts import ci_prepush

    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "ci_memory_room.py").touch()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "agentihooks"\n')
    steps = ci_prepush._lint_steps(tmp_path)
    assert any(command[1:4] == ["-m", "scripts.ci_memory_room", "--root"] for _, command in steps)
    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    step = next(
        step
        for step in workflow["jobs"]["lint"]["steps"]
        if step.get("name") == "Refuse copied test memory room checks"
    )
    assert 'cd "$RUNNER_TEMP/grader"' in step["run"]
    assert 'python -m scripts.ci_memory_room --root "$GITHUB_WORKSPACE"' in step["run"]


@pytest.mark.feature("test-memory-room-one-owner")
def test_registered_memory_room_check_reads_the_shared_helper() -> None:
    from scripts.feature_checks.registered import memory_room_helper

    assert memory_room_helper.check()


@pytest.mark.feature("test-memory-room-one-owner")
@pytest.mark.parametrize("free", [0, 1 << 30])
def test_registered_memory_room_check_refuses_constant_room_answers(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    from scripts import test_memory_room
    from scripts.swarm import fresh_proof

    monkeypatch.setattr(test_memory_room, "free_bytes", lambda _folder: free)
    assert fresh_proof.CHECKS["memory-room-helper"]() is False
