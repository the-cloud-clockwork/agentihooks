import json
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import first_delivery

pytestmark = pytest.mark.unit

SCHEDULED = "[OK] Fleet reinstall sweep scheduled on the agentihooks scheduler (0 * * * *)"
ROOT = Path("/opt/agentihooks")
FIVE = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_PROFILE", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")
GIT = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text)
    subprocess.run([*GIT, "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run([*GIT, "-C", str(repo), "commit", "-q", "-m", "msg"], check=True, capture_output=True)


def _origin_and_clone(tmp_path: Path, name: str = "clone") -> tuple[Path, Path]:
    origin = tmp_path / f"{name}-origin"
    subprocess.run(["git", "init", "-q", "-b", "dev", str(origin)], check=True, capture_output=True)
    _commit(origin, "a.txt", "1\n")
    clone = tmp_path / name
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    return origin, clone


@pytest.fixture
def scheduler(monkeypatch):
    from hooks.lifecycle import reinstall
    from tests.store_double import StoreDouble

    live = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    monkeypatch.setattr(reinstall, "_scheduler", lambda: live)
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", Mock(return_value=True))
    return live


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from hooks import config
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    monkeypatch.setattr("scripts.swarm.store.connect", lambda: RedisStore(StoreDouble()))
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "ah-home")
    monkeypatch.setattr("hooks.lifecycle.reinstall.refresh_packages", lambda python, repos: None)
    return tmp_path / "ah-home"


@pytest.mark.feature("fleet-reinstall-sweep")
def test_install_schedules_one_hourly_cron_connected_to_the_sweep_slot(scheduler):
    from hooks.lifecycle import reinstall
    from scripts.scheduler import service

    assert reinstall.install_timer("/venv/bin/python", "/opt/agentihooks") == SCHEDULED
    assert service.ensure_running.call_count == 1  # pyright: ignore[reportFunctionMemberAccess]
    [entry_id] = reinstall.scheduled(scheduler)
    entry = scheduler.get(entry_id)
    assert entry.record["expression"] == reinstall.CRON
    assert any(slot["signal"] == "timeout" for slot in entry.record["slots"])


@pytest.mark.feature("fleet-reinstall-sweep")
def test_the_sweep_schedules_on_the_scheduler_of_this_machine() -> None:
    from hooks.lifecycle import reinstall

    built = reinstall._scheduler()
    assert isinstance(built, Scheduler)
    assert (built.machine, built.namespace) == (socket.gethostname(), None)


@pytest.mark.feature("fleet-reinstall-sweep")
def test_install_cancels_a_prior_live_entry_before_rescheduling(scheduler):
    from hooks.lifecycle import reinstall

    reinstall.install_timer("/venv/bin/python", "/opt/agentihooks")
    reinstall.install_timer("/venv/bin/python", "/opt/agentihooks")
    assert len(reinstall.scheduled(scheduler)) == 1


@pytest.mark.feature("fleet-reinstall-sweep")
def test_scheduled_never_mixes_with_the_gc_timers_entries(scheduler, monkeypatch):
    from hooks.lifecycle import reinstall, timer

    monkeypatch.setattr(timer, "_scheduler", lambda: scheduler)
    monkeypatch.setattr("hooks.lifecycle.maintenance.load_roots", lambda: [])
    timer.install_timer("/venv/bin/python", "/opt/agentihooks")
    reinstall.install_timer("/venv/bin/python", "/opt/agentihooks")
    assert len(reinstall.scheduled(scheduler)) == 1
    assert len(timer.scheduled(scheduler)) == 1


@pytest.mark.feature("fleet-reinstall-sweep")
def test_install_captures_the_notify_address_from_the_swarm_env(scheduler, monkeypatch):
    from hooks.config import AGENTIHOOKS_HOME
    from hooks.lifecycle import reinstall

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")
    reinstall.install_timer("/venv/bin/python", "/opt/agentihooks")
    [entry_id] = reinstall.scheduled(scheduler)
    payload = json.loads(scheduler.get(entry_id).record["payload"])
    assert payload == {
        "python": "/venv/bin/python",
        "root": "/opt/agentihooks",
        "notify": "master@rig-grade-swarm",
        "home": str(AGENTIHOOKS_HOME),
    }


@pytest.mark.feature("fleet-reinstall-sweep")
def test_an_explicit_notify_override_wins_over_the_swarm_env(scheduler, monkeypatch):
    from hooks.lifecycle import reinstall

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")
    monkeypatch.setenv("AGENTIHOOKS_REINSTALL_NOTIFY", "master@other-swarm")
    reinstall.install_timer("/venv/bin/python", "/opt/agentihooks")
    [entry_id] = reinstall.scheduled(scheduler)
    payload = json.loads(scheduler.get(entry_id).record["payload"])
    assert payload["notify"] == "master@other-swarm"


@pytest.mark.feature("fleet-reinstall-sweep")
def test_an_init_run_without_a_swarm_stores_no_address(scheduler, monkeypatch):
    from hooks.lifecycle import reinstall

    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_REINSTALL_NOTIFY", raising=False)
    reinstall.install_timer("/venv/bin/python", "/opt/agentihooks")
    [entry_id] = reinstall.scheduled(scheduler)
    assert json.loads(scheduler.get(entry_id).record["payload"])["notify"] == ""


@pytest.mark.feature("fleet-reinstall-sweep")
def test_remove_timer_cancels_the_cron(scheduler):
    from hooks.lifecycle import reinstall

    reinstall.install_timer("/venv/bin/python", "/opt/agentihooks")
    assert reinstall.remove_timer() == "[OK] Fleet reinstall sweep removed from the agentihooks scheduler"
    assert reinstall.scheduled(scheduler) == []
    assert reinstall.remove_timer() == "[--] agentihooks-reinstall not scheduled"


@pytest.mark.feature("fleet-reinstall-sweep")
def test_reconcile_units_installs_when_enabled_else_removes(scheduler):
    from hooks.lifecycle import reinstall

    assert reinstall.reconcile_units("/venv/bin/python", "/opt/agentihooks", True) == SCHEDULED
    assert reinstall.reconcile_units("/venv/bin/python", "/opt/agentihooks", False) == (
        "[OK] Fleet reinstall sweep removed from the agentihooks scheduler"
    )


@pytest.mark.feature("fleet-reinstall-sweep")
def test_unreachable_redis_reports_and_starts_no_runner(monkeypatch):
    from hooks.lifecycle import reinstall
    from scripts.storage.errors import StoreGone

    def refused():
        raise StoreGone("refused")

    running = Mock()
    monkeypatch.setattr(reinstall, "_scheduler", refused)
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", running)
    assert reinstall.install_timer("/venv/bin/python", "/opt/agentihooks") == (
        "[--] Redis unreachable: fleet reinstall sweep not scheduled"
    )
    running.assert_not_called()
    assert reinstall.remove_timer() == "[--] Redis unreachable: fleet reinstall sweep schedule not checked"


def _manifest(profiles: Path, key: str, home: str, repos: list[Path]) -> None:
    folder = profiles / ".homes" / key / home
    if home == "current":
        target = profiles / ".homes" / key / "a1b2-fresh"
        target.mkdir(parents=True, exist_ok=True)
        folder.symlink_to(target.name)
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"layer": "rule", "locator": {"repo": str(repo), "path": "x.md", "blob": "0"}} for repo in repos]
    (folder / "claude.sources.json").write_text(json.dumps(rows) + "\n")


@pytest.mark.feature("fleet-reinstall-sweep")
def test_repo_set_is_just_its_own_root_without_any_rendered_home(tmp_path):
    from hooks.lifecycle import reinstall

    assert reinstall.repo_set(tmp_path / "agentihooks", tmp_path / "profiles") == [(tmp_path / "agentihooks").resolve()]


@pytest.mark.feature("fleet-reinstall-sweep")
def test_repo_set_is_the_repos_the_current_homes_compiled(tmp_path):
    from hooks.lifecycle import reinstall

    own, bundle, kernel = (tmp_path / name for name in ("agentihooks", "bundle", "kernel"))
    profiles = tmp_path / "profiles"
    _manifest(profiles, "engineer", "current", [bundle, own, kernel])
    _manifest(profiles, "master", "current", [bundle, own])
    assert reinstall.repo_set(own, profiles) == [own.resolve(), bundle.resolve(), kernel.resolve()]


@pytest.mark.feature("fleet-reinstall-sweep")
def test_repo_set_never_includes_a_fleet_repo_the_install_never_compiled(tmp_path):
    from hooks.lifecycle import reinstall

    own, bundle, stale = (tmp_path / name for name in ("agentihooks", "bundle", "stale-overlay"))
    (tmp_path / "antoncore" / ".git").mkdir(parents=True)
    profiles = tmp_path / "profiles"
    _manifest(profiles, "engineer", "current", [bundle])
    _manifest(profiles, "engineer", "0a1b-old", [stale])
    (profiles / ".homes" / "broken" / "current").mkdir(parents=True)
    (profiles / ".homes" / "broken" / "current" / "claude.sources.json").write_text("not json")
    found = reinstall.repo_set(own, profiles)
    assert found == [own.resolve(), bundle.resolve()]
    assert (tmp_path / "antoncore").resolve() not in found


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_never_touches_a_clone_outside_its_repo_set(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    origin, inside = _origin_and_clone(tmp_path, "inside")
    outer_origin, outside = _origin_and_clone(tmp_path, "outside")
    _commit(origin, "a.txt", "2\n")
    _commit(outer_origin, "a.txt", "2\n")
    head = subprocess.run(
        ["git", "-C", str(outside), "rev-parse", "HEAD", "origin/dev"], capture_output=True, text=True
    )
    init = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "run_init", init)
    refresh = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "refresh_rules", refresh)
    reinstall.run_sweep("/venv/bin/python", ROOT, [inside], "")
    after = subprocess.run(
        ["git", "-C", str(outside), "rev-parse", "HEAD", "origin/dev"], capture_output=True, text=True
    )
    assert after.stdout == head.stdout
    assert not (outside / ".git" / "FETCH_HEAD").exists()
    assert (outside / "a.txt").read_text() == "1\n"
    assert (inside / "a.txt").read_text() == "2\n"


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_clean_clone_strictly_behind_dev_is_told_to_reinstall(tmp_path):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "2\n")
    assert reinstall.decide(clone) == reinstall.Decision.REINSTALL


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_clean_clone_already_on_the_fetched_head_is_up_to_date(tmp_path):
    from hooks.lifecycle import reinstall

    _origin, clone = _origin_and_clone(tmp_path)
    assert reinstall.decide(clone) == reinstall.Decision.UP_TO_DATE


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_dirty_clone_is_skipped_even_when_strictly_behind(tmp_path):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "2\n")
    (clone / "a.txt").write_text("local edit\n")
    assert reinstall.decide(clone) == reinstall.Decision.SKIP_DIRTY


@pytest.mark.feature("fleet-reinstall-sweep")
def test_an_untracked_file_alone_still_counts_as_clean(tmp_path):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "2\n")
    (clone / "untracked.txt").write_text("scratch\n")
    assert reinstall.decide(clone) == reinstall.Decision.REINSTALL


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_clone_with_a_local_commit_origin_lacks_is_diverged(tmp_path):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "2\n")
    _commit(clone, "b.txt", "local\n")
    assert reinstall.decide(clone) == reinstall.Decision.SKIP_DIVERGED


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_clone_on_another_branch_is_left_alone(tmp_path):
    from hooks.lifecycle import reinstall

    _origin, clone = _origin_and_clone(tmp_path)
    subprocess.run(["git", "-C", str(clone), "checkout", "-q", "-b", "topic"], check=True, capture_output=True)
    assert reinstall.decide(clone) == reinstall.Decision.SKIP_OFF_DEV


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_reinstalls_a_behind_clone_and_fast_forwards_it(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "2\n")
    before = (clone / "a.txt").read_text()
    init_calls = []
    monkeypatch.setattr(reinstall, "run_init", lambda python, cwd: init_calls.append((python, cwd)) or True)
    refresh = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "refresh_rules", refresh)
    [outcome] = reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    assert outcome.decision is reinstall.Decision.REINSTALL
    assert outcome.forwarded is True
    assert (clone / "a.txt").read_text() == "2\n" != before
    assert init_calls == [("/venv/bin/python", ROOT)]
    refresh.assert_called_once_with("/venv/bin/python", ROOT)


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_runs_init_once_for_several_behind_clones(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    first_origin, first = _origin_and_clone(tmp_path, "first")
    second_origin, second = _origin_and_clone(tmp_path, "second")
    _commit(first_origin, "a.txt", "2\n")
    _commit(second_origin, "a.txt", "2\n")
    init = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "run_init", init)
    refresh = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "refresh_rules", refresh)
    outcomes = reinstall.run_sweep("/venv/bin/python", ROOT, [first, second], "")
    assert [outcome.forwarded for outcome in outcomes] == [True, True]
    init.assert_called_once_with("/venv/bin/python", ROOT)
    refresh.assert_called_once_with("/venv/bin/python", ROOT)


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_failed_init_is_retried_by_the_next_sweep(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "2\n")
    init = Mock(side_effect=[False, True])
    monkeypatch.setattr(reinstall, "run_init", init)
    refresh = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "refresh_rules", refresh)
    sent = Mock()
    monkeypatch.setattr(reinstall, "send_notice", sent)
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "m@s")
    refresh.assert_not_called()
    sent.assert_called_once_with("m@s", reinstall.INIT_FAILED)
    [outcome] = reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    assert outcome.decision is reinstall.Decision.UP_TO_DATE
    assert init.call_count == 2
    refresh.assert_called_once_with("/venv/bin/python", ROOT)
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    assert init.call_count == 2


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_fetch_failure_is_logged_and_never_notified_as_dirty(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    subprocess.run(["git", "-C", str(clone), "remote", "set-url", "origin", str(tmp_path / "gone")], check=True)
    sent = Mock()
    monkeypatch.setattr(reinstall, "send_notice", sent)
    [outcome] = reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "m@s")
    assert outcome.decision is reinstall.Decision.FETCH_FAILED
    sent.assert_not_called()
    [error] = json.loads((home / "reinstall-sweep.log").read_text())["errors"]
    assert error.startswith(f"{clone}: git fetch: ")
    assert "gone" in error


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_git_timeout_is_a_fetch_failure_and_the_run_is_still_logged(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    _origin, clone = _origin_and_clone(tmp_path)
    real = subprocess.run

    def slow(args, **kwargs):
        if args[:2] == ["git", "fetch"]:
            raise subprocess.TimeoutExpired(args, 60)
        return real(args, **kwargs)

    monkeypatch.setattr(reinstall.subprocess, "run", slow)
    [outcome] = reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    assert outcome.decision is reinstall.Decision.FETCH_FAILED
    assert json.loads((home / "reinstall-sweep.log").read_text())["outcomes"][0]["decision"] == "fetch_failed"


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_never_touches_an_up_to_date_clone(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    _origin, clone = _origin_and_clone(tmp_path)
    init = Mock()
    monkeypatch.setattr(reinstall, "run_init", init)
    [outcome] = reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    assert outcome == reinstall.Outcome(clone, reinstall.Decision.UP_TO_DATE, False)
    init.assert_not_called()


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_checkout_moved_between_sweeps_by_something_else_is_installed_next(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    init = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "run_init", init)
    refresh = Mock(return_value=True)
    monkeypatch.setattr(reinstall, "refresh_rules", refresh)
    [outcome] = reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    assert outcome == reinstall.Outcome(clone, reinstall.Decision.UP_TO_DATE, False)
    init.assert_not_called()
    _commit(origin, "a.txt", "2\n")
    subprocess.run(["git", "-C", str(clone), "fetch", "-q", "origin", "dev"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(clone), "merge", "-q", "--ff-only", "origin/dev"], check=True, capture_output=True)
    [outcome] = reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    assert outcome == reinstall.Outcome(clone, reinstall.Decision.UP_TO_DATE, False)
    init.assert_called_once_with("/venv/bin/python", ROOT)


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_notifies_once_for_a_dirty_clone_and_stays_quiet_on_the_same_state(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "a.txt", "2\n")
    (clone / "a.txt").write_text("local edit\n")
    sent = Mock()
    monkeypatch.setattr(reinstall, "send_notice", sent)
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "master@rig-grade-swarm")
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "master@rig-grade-swarm")
    sent.assert_called_once()
    assert sent.call_args.args[0] == "master@rig-grade-swarm"


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_notifies_again_when_the_bad_state_changes(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    _origin, clone = _origin_and_clone(tmp_path)
    subprocess.run(["git", "-C", str(clone), "checkout", "-q", "-b", "topic"], check=True, capture_output=True)
    sent = Mock()
    monkeypatch.setattr(reinstall, "send_notice", sent)
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "m@s")
    subprocess.run(["git", "-C", str(clone), "checkout", "-q", "dev"], check=True, capture_output=True)
    (clone / "a.txt").write_text("dirty\n")
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "m@s")
    assert sent.call_count == 2
    assert {call.args[1] for call in sent.call_args_list} == {
        reinstall.notice_text(clone, reinstall.Decision.SKIP_OFF_DEV),
        reinstall.notice_text(clone, reinstall.Decision.SKIP_DIRTY),
    }


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_without_a_notify_address_logs_only(tmp_path, home, monkeypatch):
    from hooks.lifecycle import reinstall

    _origin, clone = _origin_and_clone(tmp_path)
    subprocess.run(["git", "-C", str(clone), "checkout", "-q", "-b", "topic"], check=True, capture_output=True)
    sent = Mock()
    monkeypatch.setattr(reinstall, "send_notice", sent)
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    sent.assert_not_called()


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_sweep_logs_one_utc_timestamped_line_per_run(tmp_path, home):
    from hooks.lifecycle import reinstall

    _origin, clone = _origin_and_clone(tmp_path)
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    reinstall.run_sweep("/venv/bin/python", ROOT, [clone], "")
    lines = (home / "reinstall-sweep.log").read_text().splitlines()
    assert len(lines) == 2
    entry = json.loads(lines[0])
    assert entry["ts"].endswith("Z") and "T" in entry["ts"]
    assert entry["outcomes"] == [{"repo": str(clone), "decision": "up_to_date", "forwarded": False}]
    assert entry["init"] is None


@pytest.mark.feature("fleet-reinstall-sweep")
def test_run_init_starts_with_the_five_session_override_variables_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.lifecycle import reinstall

    for name in FIVE:
        monkeypatch.setenv(name, "set")
    monkeypatch.setenv("AGENTIHOOKS_KEPT_PROBE", "kept")
    ran = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(reinstall.subprocess, "run", ran)
    assert reinstall.run_init("/venv/bin/python", tmp_path) is True
    assert reinstall.refresh_rules("/venv/bin/python", tmp_path) is True
    [init_call, schedule_call, refresh_call] = ran.call_args_list
    for call in (init_call, schedule_call, refresh_call):
        env = call.kwargs["env"]
        assert not any(env.get(name) for name in FIVE)
        assert env["AGENTIHOOKS_KEPT_PROBE"] == "kept"
        assert call.kwargs["cwd"] == tmp_path
    assert init_call.args[0] == ["/venv/bin/python", "-m", "scripts.install", "init", "--defer-profile-render"]
    assert schedule_call.args[0] == [
        "/venv/bin/python",
        "-m",
        "scripts.install",
        "swarm-terminal",
        "install",
        "--if-configured",
    ]
    assert refresh_call.args[0] == ["/venv/bin/python", "-m", "scripts.install", "refresh-rules"]


GUARDED_INIT = """import os
import sys

import hooks.config

if os.environ.get("AGENTIHOOKS_SWARM") or os.environ.get("AGENTIHOOKS_PROFILE"):
    sys.exit("agent sessions cannot change the install")
"""


@pytest.mark.feature("fleet-reinstall-sweep")
def test_an_env_file_of_the_hive_never_brings_a_session_variable_back_into_the_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.lifecycle import reinstall

    state = tmp_path / "state"
    state.mkdir()
    (state / "hive-container.env").write_text("AGENTIHOOKS_PROFILE=engineer\nAGENTIHOOKS_SWARM=some-swarm\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "__init__.py").touch()
    (tmp_path / "scripts" / "install.py").write_text(GUARDED_INIT)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(state))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[2]))
    monkeypatch.delenv("AGENTIHOOKS_PROFILE", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    assert reinstall.run_init(sys.executable, tmp_path) is True


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_failed_init_is_named_in_the_log_with_its_tokens_hidden(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.lifecycle import reinstall

    token = "ghs_" + "a1B2" * 9
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "__init__.py").touch()
    (root / "scripts" / "install.py").write_text(f"import sys\nsys.exit('init refused {token}')\n")
    origin, clone = _origin_and_clone(tmp_path)
    _commit(origin, "b.txt", "2\n")
    reinstall.run_sweep(sys.executable, root, [clone], "")
    text = (home / "reinstall-sweep.log").read_text()
    entry = json.loads(text)
    assert entry["init"] is False
    assert len(entry["errors"]) == 1
    assert entry["errors"][0].startswith("agentihooks init: init refused ")
    assert token not in text


@pytest.mark.feature("fleet-reinstall-sweep")
def test_send_notice_runs_the_msg_send_command_as_the_sweep_identity(monkeypatch):
    from hooks.lifecycle import reinstall

    ran = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(reinstall.subprocess, "run", ran)
    reinstall.send_notice("master@rig-grade-swarm", "left /x untouched")
    args, kwargs = ran.call_args
    assert args[0][-3:] == ["send", "master@rig-grade-swarm", "left /x untouched"]
    assert kwargs["env"]["AGENTIHOOKS_AGENT_NAME"] == reinstall.SWEEP_IDENTITY


@pytest.mark.feature("fleet-reinstall-sweep")
def test_the_sweep_slot_detaches_one_subprocess_per_delivery(monkeypatch):
    from hooks.lifecycle import reinstall
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    started = Mock()
    monkeypatch.setattr(reinstall.subprocess, "Popen", started)
    payload = {
        "python": "/venv/bin/python",
        "root": "/opt/agentihooks",
        "notify": "master@rig-grade-swarm",
        "home": "/home/u/.agentihooks",
    }
    event = {"payload": json.dumps(payload)}
    state = RedisStateStore(redis, "scheduler")
    reinstall.sweep(event, "delivery-1", state)
    reinstall.sweep(event, "delivery-1", state)
    started.assert_called_once()
    assert first_delivery(state, reinstall.UNIT, "delivery-1") is False
    assert started.call_args.args == (["nice", "-n", "10", "/venv/bin/python", "-m", "scripts.reinstall_cli"],)
    kwargs = dict(started.call_args.kwargs)
    env = kwargs.pop("env")
    assert env["AGENTIHOOKS_REINSTALL_NOTIFY"] == "master@rig-grade-swarm"
    assert env["AGENTIHOOKS_HOME"] == "/home/u/.agentihooks"
    assert kwargs == {
        "cwd": "/opt/agentihooks",
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "start_new_session": True,
    }


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_sweep_that_cannot_start_never_crashes_the_runner(monkeypatch):
    from hooks.lifecycle import reinstall

    logged = Mock()
    monkeypatch.setattr("hooks.common.log", logged)
    monkeypatch.setattr(reinstall.subprocess, "Popen", Mock(side_effect=FileNotFoundError("nice")))
    payload = {"python": "/gone/python", "root": "/opt/agentihooks", "notify": "", "home": "/home/u/.agentihooks"}
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    assert reinstall.sweep({"payload": json.dumps(payload)}, "delivery-1", RedisStateStore(redis, "scheduler")) is None
    logged.assert_called_once_with("fleet reinstall sweep failed to start", {"error": "nice"})


@pytest.mark.feature("fleet-reinstall-sweep")
def test_the_detached_cli_sweeps_the_compiled_repo_set_with_the_notify_env(tmp_path, home, monkeypatch):
    from scripts import reinstall_cli

    ran = Mock()
    monkeypatch.setattr(reinstall_cli, "run_sweep", ran)
    monkeypatch.setattr("scripts.profiles.render.rendered_root", lambda: tmp_path / "profiles")
    own = Path(reinstall_cli.__file__).resolve().parents[1]
    _manifest(tmp_path / "profiles", "engineer", "current", [tmp_path / "bundle"])
    monkeypatch.setenv(reinstall_cli.NOTIFY_ENV, "master@rig-grade-swarm")
    watched = Mock()
    monkeypatch.setattr(reinstall_cli.claude_slot_smoke, "watch", watched)
    assert reinstall_cli.main() == 0
    watched.assert_called_once_with(own, home / "slot-smoke.json")
    ran.assert_called_once_with(sys.executable, own, [own, (tmp_path / "bundle").resolve()], "master@rig-grade-swarm")


@pytest.mark.feature("fleet-reinstall-sweep")
def test_a_sweep_still_running_makes_the_next_one_skip(tmp_path, home, monkeypatch):
    import fcntl

    from scripts import reinstall_cli

    ran = Mock()
    monkeypatch.setattr(reinstall_cli, "run_sweep", ran)
    monkeypatch.setattr("scripts.profiles.render.rendered_root", lambda: tmp_path / "profiles")
    home.mkdir(parents=True, exist_ok=True)
    with (home / "reinstall-sweep.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert reinstall_cli.main() == 0
    ran.assert_not_called()
