"""A checkout the reinstall sweep cannot bring to dev reaches the front door master seat of the swarm that works on it."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import ANY, Mock

import pytest

from hooks.lifecycle import reinstall
from scripts import ci_persona_room as room
from scripts.storage.errors import StoreGone
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PYTHON = "/venv/bin/python"
SWARM = "stuck-swarm"
SEAT = f"master@{SWARM}"
GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "msg")


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    path = tmp_path / "origin"
    path.mkdir()
    _git(path, "init", "-q", "-b", "dev")
    _commit(path, "a.txt", "1\n")
    return path


@pytest.fixture
def checkout(tmp_path: Path, origin: Path) -> Path:
    path = tmp_path / "checkout"
    _git(tmp_path, "clone", "-q", str(origin), str(path))
    return path


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from hooks import config

    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "ah-home")
    monkeypatch.setattr(reinstall, "run_init", Mock(return_value=True))
    monkeypatch.setattr(reinstall, "refresh_rules", Mock(return_value=True))
    monkeypatch.setattr(reinstall, "refresh_packages", Mock(return_value=None))
    return tmp_path / "ah-home"


@pytest.fixture
def swarms(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    store = RedisStore(StoreDouble())
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    return store


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Mock:
    notice = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "send_notice", notice)
    return notice


def _works_on(store: RedisStore, repo: Path, slug: str = SWARM) -> None:
    store.create(SwarmConfig(slug, str(repo), 1, 1))


def _sweep(checkout: Path, notify: str = "") -> reinstall.Outcome:
    [outcome] = reinstall.run_sweep(PYTHON, checkout, [checkout], notify)
    return outcome


def _state(home: Path) -> dict[str, Any]:
    return json.loads((home / "reinstall-state.json").read_text())


@pytest.mark.feature("checkout-stuck-reaches-master")
@pytest.mark.parametrize("stored", ["", "operator"])
def test_a_refusal_goes_to_the_master_seat_of_the_running_swarm_on_the_checkout(
    checkout: Path, home: Path, swarms: RedisStore, sent: Mock, stored: str
) -> None:
    _works_on(swarms, checkout)
    (checkout / "a.txt").write_text("local edit\n")
    assert _sweep(checkout, stored).decision is reinstall.Decision.SKIP_DIRTY
    sent.assert_called_once_with(SEAT, reinstall.notice_text(checkout, reinstall.Decision.SKIP_DIRTY))
    assert _state(home) == {str(checkout): "skip_dirty"}
    assert (checkout / "a.txt").read_text() == "local edit\n"


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_local_only_commit_is_kept_and_told_to_the_master_seat(
    origin: Path, checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, checkout)
    _commit(origin, "a.txt", "2\n")
    _commit(checkout, "b.txt", "local\n")
    head = _git(checkout, "rev-parse", "HEAD")
    assert _sweep(checkout).decision is reinstall.Decision.SKIP_DIVERGED
    sent.assert_called_once_with(SEAT, reinstall.notice_text(checkout, reinstall.Decision.SKIP_DIVERGED))
    assert _git(checkout, "rev-parse", "HEAD") == head


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_an_address_the_install_was_given_wins_over_the_running_swarm(
    checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, checkout)
    (checkout / "a.txt").write_text("local edit\n")
    _sweep(checkout, "master@other-swarm")
    assert [call.args[0] for call in sent.call_args_list] == ["master@other-swarm"]


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_failed_init_is_told_once_to_the_master_seat_until_one_works(
    origin: Path, checkout: Path, home: Path, swarms: RedisStore, sent: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _works_on(swarms, checkout)
    _commit(origin, "a.txt", "2\n")
    monkeypatch.setattr(reinstall, "run_init", Mock(side_effect=[False, False, True]))
    for _ in range(2):
        _sweep(checkout)
        assert _state(home) == {"agentihooks init": "failed"}
    sent.assert_called_once_with(SEAT, reinstall.INIT_FAILED)
    _sweep(checkout)
    assert _state(home) == {}


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_without_a_swarm_on_the_checkout_nothing_is_sent_until_one_runs(
    tmp_path: Path, checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, tmp_path / "elsewhere", "other-swarm")
    (checkout / "a.txt").write_text("local edit\n")
    _sweep(checkout)
    sent.assert_not_called()
    assert _state(home) == {}
    _works_on(swarms, checkout)
    _sweep(checkout)
    assert [call.args[0] for call in sent.call_args_list] == [SEAT]


@pytest.mark.feature("checkout-stuck-reaches-master")
@pytest.mark.parametrize(("state", "told"), [("paused", [SEAT]), ("stopped", [])])
def test_a_paused_swarm_still_hears_of_its_checkout_and_a_stopped_one_does_not(
    checkout: Path, home: Path, swarms: RedisStore, sent: Mock, state: str, told: list[str]
) -> None:
    _works_on(swarms, checkout)
    swarms.update(SWARM, state=state)
    (checkout / "a.txt").write_text("local edit\n")
    _sweep(checkout)
    assert [call.args[0] for call in sent.call_args_list] == told


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_store_that_does_not_answer_leaves_the_notice_for_the_next_sweep(
    checkout: Path, home: Path, sent: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import store

    (checkout / "a.txt").write_text("local edit\n")
    for error in (store.Unreachable("no store"), StoreGone("lost while reading")):
        monkeypatch.setattr(store, "connect", Mock(side_effect=error))
        assert _sweep(checkout).decision is reinstall.Decision.SKIP_DIRTY
    sent.assert_not_called()
    assert _state(home) == {}


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_refused_notice_is_sent_again_and_only_a_sent_one_is_stored_as_told(
    checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, checkout)
    (checkout / "a.txt").write_text("local edit\n")
    sent.side_effect = [False, True]
    _sweep(checkout)
    assert _state(home) == {}
    _sweep(checkout)
    _sweep(checkout)
    assert sent.call_count == 2
    assert _state(home) == {str(checkout): "skip_dirty"}


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_changed_state_whose_notice_is_refused_forgets_the_older_one(
    checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, checkout)
    (checkout / "a.txt").write_text("local edit\n")
    _sweep(checkout)
    _git(checkout, "checkout", "-q", "-b", "topic")
    sent.return_value = False
    _sweep(checkout)
    assert _state(home) == {}


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_third_failed_fetch_in_a_row_is_told_once_with_its_reason(
    tmp_path: Path, checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, checkout)
    _git(checkout, "remote", "set-url", "origin", str(tmp_path / "gone"))
    told: list[int] = []
    for _ in range(5):
        assert _sweep(checkout).decision is reinstall.Decision.FETCH_FAILED
        told.append(sent.call_count)
    assert told == [0, 0, 1, 1, 1]
    address, text = sent.call_args.args
    assert address == SEAT
    assert text.startswith(
        f"Fleet reinstall sweep could not bring {checkout} to origin/dev 3 times in a row: {checkout}: git fetch: "
    )
    assert "gone" in text


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_count_git_refuses_is_told_with_the_reason_git_gave(
    checkout: Path, home: Path, swarms: RedisStore, sent: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _works_on(swarms, checkout)
    real = reinstall._git  # pyright: ignore[reportPrivateUsage]

    def refused(cwd: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        if args[0] == "rev-list":
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: bad object HEAD")
        return real(cwd, *args, timeout=timeout)

    monkeypatch.setattr(reinstall, "_git", refused)
    for _ in range(3):
        assert _sweep(checkout).decision is reinstall.Decision.FETCH_FAILED
    assert sent.call_args.args[1].endswith(f"in a row: {checkout}: git rev-list: fatal: bad object HEAD")


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_third_failed_fast_forward_in_a_row_is_told_once_and_a_recovery_starts_the_count_again(
    origin: Path, checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, checkout)
    _commit(origin, "new.txt", "from dev\n")
    (checkout / "new.txt").write_text("local and untracked\n")
    told: list[int] = []
    for _ in range(4):
        assert _sweep(checkout) == reinstall.Outcome(checkout, reinstall.Decision.REINSTALL, False)
        told.append(sent.call_count)
    assert told == [0, 0, 1, 1]
    assert f"{checkout}: git merge: " in sent.call_args.args[1]
    assert (checkout / "new.txt").read_text() == "local and untracked\n"
    (checkout / "new.txt").rename(checkout / "kept.txt")
    assert _sweep(checkout).forwarded is True
    assert _state(home) == {}


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_refused_notice_of_a_stuck_checkout_is_sent_by_the_next_sweep(
    tmp_path: Path, checkout: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    _works_on(swarms, checkout)
    _git(checkout, "remote", "set-url", "origin", str(tmp_path / "gone"))
    sent.side_effect = [False, True]
    for _ in range(5):
        _sweep(checkout)
    assert sent.call_count == 2


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_count_git_answers_without_two_numbers_is_told_without_a_reason(
    checkout: Path, home: Path, swarms: RedisStore, sent: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _works_on(swarms, checkout)
    real = reinstall._git  # pyright: ignore[reportPrivateUsage]

    def short(cwd: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        if args[0] == "rev-list":
            return subprocess.CompletedProcess(["git", *args], 0, "1\n", "")
        return real(cwd, *args, timeout=timeout)

    monkeypatch.setattr(reinstall, "_git", short)
    for _ in range(3):
        assert _sweep(checkout).decision is reinstall.Decision.FETCH_FAILED
    sent.assert_called_once_with(
        SEAT,
        f"Fleet reinstall sweep could not bring {checkout} to origin/dev 3 times in a row: git gave no reason",
    )


@pytest.mark.feature("checkout-stuck-reaches-master")
@pytest.mark.parametrize("inherited", [None, "operator"])
def test_an_install_outside_a_swarm_never_stores_the_operator_as_the_address(
    monkeypatch: pytest.MonkeyPatch, inherited: str | None
) -> None:
    scheduler = Mock()
    monkeypatch.setattr(reinstall, "_scheduler", Mock(return_value=scheduler))
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", Mock(return_value=True))
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv(reinstall.NOTIFY_ENV, raising=False)
    if inherited:
        monkeypatch.setenv(reinstall.NOTIFY_ENV, inherited)
    reinstall.install_timer(PYTHON, "/opt/agentihooks")
    assert json.loads(scheduler.cron.call_args.kwargs["payload"])["notify"] == ""


@pytest.mark.feature("checkout-stuck-reaches-master")
@pytest.mark.parametrize(("status", "taken", "logged"), [(0, True, []), (1, False, [f"notice to {SEAT}: refused"])])
def test_a_notice_counts_as_sent_only_when_the_inbox_took_it(
    monkeypatch: pytest.MonkeyPatch, status: int, taken: bool, logged: list[str]
) -> None:
    errors: list[str] = []
    ran = Mock(return_value=subprocess.CompletedProcess(["send"], status, "", "refused"))
    monkeypatch.setattr(reinstall, "_errors", errors)
    monkeypatch.setattr(reinstall.subprocess, "run", ran)
    assert reinstall.send_notice(SEAT, "text") is taken
    ran.assert_called_once_with(
        [sys.executable, "-m", "scripts.inbox.cli", "send", SEAT, "text"],
        env=ANY,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert errors == logged


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_a_notice_that_times_out_counts_as_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    errors: list[str] = []
    monkeypatch.setattr(reinstall, "_errors", errors)
    monkeypatch.setattr(reinstall.subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("send", 30)))
    assert reinstall.send_notice(SEAT, "text") is False
    assert errors == [f"notice to {SEAT}: timed out"]


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_inbox_keeps_the_notice_for_an_empty_master_seat_and_refuses_the_operator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.inbox import cli
    from scripts.inbox.seats import SeatRegistry
    from scripts.inbox.store import InboxStore

    redis = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", reinstall.SWEEP_IDENTITY)
    seats = SeatRegistry(redis)
    seats.occupy(SEAT, "stuck-swarm-master-1", at=1)
    seats.record_exit("stuck-swarm-master-1", SEAT, "stopped")
    assert cli.main(["send", SEAT, "left the checkout untouched"]) == 0
    assert [item.text for item in InboxStore(redis).inbox(SEAT)] == ["left the checkout untouched"]
    assert cli.main(["send", "operator", "left the checkout untouched"]) == 1


def _persona(checkout: Path, home: Path) -> str:
    bundle = home / "bundle"
    (bundle / "profiles" / "master").mkdir(parents=True, exist_ok=True)
    master = "name: master\nextends: [package:master]\ndisclosure: off\n"
    (bundle / "profiles" / "master" / "profile.yml").write_text(master)
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    owned = {"AGENTIHOOKS_HOME": str(home), "AGENTIHOOKS_BUNDLE_PATH": str(bundle), "PYTHONSAFEPATH": ""}
    return room.compiled(checkout, home / "scratch", {**kept, **owned})


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_sweep_brings_the_fix_of_a_too_long_master_persona_to_a_stale_checkout(
    tmp_path: Path, origin: Path, home: Path, swarms: RedisStore, sent: Mock
) -> None:
    for folder in ("scripts", "hooks", "profiles"):
        shutil.copytree(
            ROOT / folder, origin / folder, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "node_modules")
        )
    role = "profiles/package/roles/master/CLAUDE.md"
    fixed = (origin / role).read_text()
    _commit(origin, role, fixed + "x" * room.CEILING)
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", "-q", str(origin), str(checkout))
    _commit(origin, role, fixed)

    with pytest.raises(ValueError, match="Profile master compiled to .* Claude Code limit is 150000"):
        _persona(checkout, tmp_path / "launch")
    assert _sweep(checkout).forwarded is True

    assert 0 < len(_persona(checkout, tmp_path / "launch")) <= room.CEILING
    sent.assert_not_called()
