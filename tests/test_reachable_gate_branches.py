from pathlib import Path

import pytest

from hooks.lifecycle import owned_clients, reinstall
from scripts import deps_preflight
from scripts.profiles import sidecar


@pytest.mark.feature("reachable-gate-branches")
@pytest.mark.parametrize(
    ("command", "grandchild", "expected"),
    [("bash", False, True), ("codex-code-mode", True, True), ("codex-code-mode", False, False)],
)
def test_codex_child_activity_distinguishes_an_idle_helper(
    tmp_path: Path, command: str, grandchild: bool, expected: bool
) -> None:
    proc = tmp_path / "proc"
    for pid in (101, 102):
        task = proc / str(pid) / "task" / str(pid)
        task.mkdir(parents=True)
        (task / "children").write_text("102" if pid == 101 else "103" if grandchild else "")
        (proc / str(pid) / "fd").mkdir()
    (proc / "102" / "comm").write_text(command)

    assert owned_clients.undeclared_clients(101, "codex-app-server", proc) is expected


@pytest.mark.feature("reachable-gate-branches")
@pytest.mark.parametrize("scheduled", [False, True])
def test_swept_command_status_and_output_follow_the_checkout_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scheduled: bool
) -> None:
    asked: list[Path] = []

    def answer(repo: Path) -> bool:
        asked.append(repo)
        return scheduled

    monkeypatch.setattr(reinstall, "swept", answer)

    assert deps_preflight.main(["swept", str(tmp_path)]) == (0 if scheduled else 1)
    assert asked == [tmp_path]
    assert capsys.readouterr().out == ("swept\n" if scheduled else "")


@pytest.mark.feature("reachable-gate-branches")
@pytest.mark.parametrize(("argv", "quiet"), [(["ensure"], False), (["ensure", "--quiet"], True)])
def test_the_ensure_action_runs_the_preflight_and_answers_its_status(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], quiet: bool
) -> None:
    asked: list[bool] = []

    def ensure(quiet: bool = False, force: bool = False) -> int:
        asked.append(quiet)
        return 7

    monkeypatch.setattr(deps_preflight, "ensure", ensure)

    assert deps_preflight.main(argv) == 7
    assert asked == [quiet]


@pytest.mark.feature("reachable-gate-branches")
@pytest.mark.parametrize(
    ("document", "reason"),
    [
        ("version: 1\nunknown: true\n", "key unknown is unknown"),
        ("- not a mapping\n", "must be a mapping"),
        ("version: true\n", "version must be 1"),
    ],
)
def test_profile_sidecar_rejects_invalid_document_structure(tmp_path: Path, document: str, reason: str) -> None:
    path = tmp_path / sidecar.NAME
    path.write_text(document)

    with pytest.raises(sidecar.DoctrineError, match=reason) as caught:
        sidecar.load(tmp_path, frozenset())

    assert str(path) in str(caught.value)
