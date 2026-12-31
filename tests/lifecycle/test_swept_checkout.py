"""One answer says whether the hourly sweep looks after a checkout, and the end of a worktree reads it."""

from pathlib import Path

import pytest

from hooks import config
from hooks.lifecycle import reinstall
from scripts import deps_preflight, tool_deps
from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The checkout the command runs from, on a machine with a scheduler and no sweep yet."""
    live = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    monkeypatch.setattr(reinstall, "_scheduler", lambda: live)
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", lambda environ: True)
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "home")
    root = tmp_path / "installed"
    root.mkdir()
    monkeypatch.setattr(tool_deps, "SOURCE", root.resolve())
    return root


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_the_installed_checkout_is_swept_once_its_sweep_is_scheduled(installed: Path) -> None:
    assert not reinstall.swept(installed)
    reinstall.install_timer("python", str(installed))
    assert reinstall.swept(installed)
    reinstall.remove_timer()
    assert not reinstall.swept(installed)


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_a_link_to_the_installed_checkout_is_that_checkout(installed: Path, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(installed)
    reinstall.install_timer("python", str(link))
    assert reinstall.swept(link)
    assert reinstall.swept(installed)


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_another_checkout_and_the_sweep_of_another_root_answer_no(installed: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    reinstall.install_timer("python", str(installed))
    assert not reinstall.swept(other)
    reinstall.install_timer("python", str(other))
    assert not reinstall.swept(installed)
    assert not reinstall.swept(other)


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_an_install_that_replaces_the_sweep_meanwhile_changes_no_answer(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def replaced(_self: Scheduler, entry_id: str) -> None:
        raise KeyError(entry_id)

    reinstall.install_timer("python", str(installed))
    monkeypatch.setattr(Scheduler, "get", replaced)
    assert reinstall.swept(installed)


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_a_silent_scheduler_leaves_the_word_to_a_sweep_that_finished_here(
    installed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreGone

    def gone() -> Scheduler:
        raise StoreGone("refused")

    monkeypatch.setattr(reinstall, "_scheduler", gone)
    assert not reinstall.swept(installed)
    reinstall.save_seen({str(tmp_path): "a" * 40})
    assert not reinstall.swept(installed)
    reinstall.save_seen({str(installed.resolve()): "a" * 40})
    assert reinstall.swept(installed)
    assert not reinstall.swept(tmp_path)


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_the_deps_command_prints_the_answer_for_a_script(
    installed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reinstall.install_timer("python", str(installed))
    assert deps_preflight.main(["swept", str(installed)]) == 0
    assert capsys.readouterr().out == "swept\n"
    assert deps_preflight.main(["swept", str(tmp_path)]) == 1
    assert capsys.readouterr().out == ""


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
@pytest.mark.parametrize("argv", [["swept"], ["sync", "/some/checkout"]])
def test_only_the_swept_question_takes_a_checkout_and_it_needs_one(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        deps_preflight.main(argv)


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_the_registered_check_passes_on_this_build() -> None:
    from scripts.feature_checks import worktree_done_checkout
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["worktree-done-keeps-installed-checkout"] is worktree_done_checkout.stays
    assert worktree_done_checkout.stays() is True


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
@pytest.mark.parametrize("answer", [True, False])
def test_the_registered_check_fails_once_every_checkout_gets_one_answer(
    monkeypatch: pytest.MonkeyPatch, answer: bool
) -> None:
    from scripts.feature_checks import worktree_done_checkout

    def same(_repo: Path) -> bool:
        return answer

    monkeypatch.setattr(reinstall, "swept", same)
    assert worktree_done_checkout.stays() is False


@pytest.mark.feature("worktree-done-keeps-installed-checkout")
def test_the_registered_check_fails_once_the_script_moves_the_swept_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import worktree_done_checkout

    deaf = tmp_path / "wt.sh"
    deaf.write_text(worktree_done_checkout.SCRIPT.read_text().replace("deps swept", "deps nothing"))
    monkeypatch.setattr(worktree_done_checkout, "SCRIPT", deaf)
    assert worktree_done_checkout.stays() is False
