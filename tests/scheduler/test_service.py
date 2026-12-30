import asyncio
import fcntl
import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Event
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock

import pytest

if TYPE_CHECKING:
    from scripts.events.bus import StateStore
    from scripts.scheduler.core import Scheduler

pytestmark = pytest.mark.unit


def _hosted() -> dict[str, dict[str, object]]:
    return {"entries": {}}


async def test_one_runner_drains_work_and_refuses_a_second_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    stop = asyncio.Event()
    calls = []

    def drain():
        calls.append("drained")
        stop.set()

    scheduler = SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())
    monkeypatch.setattr(
        service,
        "asyncio",
        SimpleNamespace(
            to_thread=asyncio.to_thread,
            wait_for=asyncio.wait_for,
            Event=Mock(side_effect=AssertionError("supplied stop was ignored")),
        ),
    )
    with service.machine_lock("runner"):
        with pytest.raises(service.AlreadyRunning, match="^scheduler runner is already running$"):
            await service.run(scheduler, stop)
    await service.run(scheduler, stop)
    assert calls == ["drained"]
    with service.machine_lock("runner"):
        pass


async def test_runner_polls_again_after_the_wait_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    stop = asyncio.Event()
    timeouts = []
    drain = Mock()

    async def wait_for(awaitable, *, timeout):
        awaitable.close()
        timeouts.append(timeout)
        if len(timeouts) == 1:
            raise TimeoutError
        stop.set()

    monkeypatch.setattr(service, "asyncio", SimpleNamespace(to_thread=asyncio.to_thread, wait_for=wait_for))
    await service.run(SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock()), stop)
    assert timeouts == [1, 1]
    assert drain.call_count == 2


@pytest.mark.parametrize("failure", ["StoreGone", "StoreSilent"])
async def test_runner_survives_a_redis_that_does_not_answer_yet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    from scripts.scheduler import service
    from scripts.storage import errors as exceptions

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    stop, passes = asyncio.Event(), []

    def drain():
        passes.append(1)
        if len(passes) == 1:
            raise getattr(exceptions, failure)("Timeout reading from socket")
        stop.set()

    await service.run(SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock()), stop)
    assert passes == [1, 1]
    assert capsys.readouterr().err == "scheduler pass skipped: the state store did not answer\n"


async def test_runner_still_stops_on_any_other_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)

    def drain():
        raise KeyError("pending")

    with pytest.raises(KeyError):
        await service.run(SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock()), asyncio.Event())


async def test_a_pass_that_loses_its_dispatch_lock_ends_and_the_next_pass_reacquires_it(monkeypatch, tmp_path, capsys):
    from scripts.events.redis_state import RedisStateStore
    from scripts.scheduler import lease, service
    from scripts.scheduler.core import Scheduler
    from tests.store_double import StoreDouble

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(lease, "Thread", Mock())
    scheduler = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    timer = scheduler.timer(owner="operator", payload="notice", delay=0)
    timer.start()
    deliver, run_due, stop, delivered = scheduler._deliver, scheduler.run_due, asyncio.Event(), []

    def lapsing(entry_id, now, held):
        if not delivered:
            scheduler.change(lambda document: document["lease"].__setitem__("expires", 0))
        delivered.append(entry_id)
        deliver(entry_id, now, held)

    def passing():
        try:
            return run_due()
        finally:
            if timer.state == "fired":
                stop.set()

    monkeypatch.setattr(scheduler, "_deliver", lapsing)
    monkeypatch.setattr(scheduler, "run_due", passing)
    await service.run(scheduler, stop)
    assert delivered == [timer.id, timer.id]
    assert timer.state == "fired"
    assert "lease" not in scheduler.document()
    assert capsys.readouterr().err == "scheduler pass ended: scheduler lost its dispatch lock\n"


@pytest.mark.parametrize("lost", ["LostLock", "Busy"])
async def test_runner_keeps_dispatching_after_a_pass_without_the_dispatch_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], lost: str
) -> None:
    from scripts.scheduler import lease, service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    stop, passes = asyncio.Event(), []

    def drain():
        passes.append(1)
        if len(passes) == 1:
            raise getattr(lease, lost)("the lock moved")
        stop.set()

    await service.run(cast("Scheduler", SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())), stop)
    assert passes == [1, 1]
    assert capsys.readouterr().err == "scheduler pass ended: the lock moved\n"


def test_supervisor_restarts_an_exited_runner_without_machine_timers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    children = [Mock(), Mock()]
    children[0].poll.return_value = 1
    children[1].poll.return_value = 2
    spawn = Mock(side_effect=children)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    monkeypatch.setattr(service, "Event", Mock(side_effect=AssertionError("supplied stop was ignored")))
    stop.wait.side_effect = [False, True]
    assert service.supervise(stop) == 0
    assert spawn.call_count == 2
    assert [call.args[0] for call in spawn.call_args_list] == [
        [sys.executable, "-m", "scripts.scheduler.service", "run"],
        [sys.executable, "-m", "scripts.scheduler.service", "run"],
    ]
    assert all(call.kwargs == {"cwd": Path(service.__file__).resolve().parents[2]} for call in spawn.call_args_list)
    assert [call.args for call in stop.wait.call_args_list] == [(1,), (1,)]
    assert all(not child.terminate.called for child in children)


def test_supervisor_terminates_its_active_child_on_shutdown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    child = Mock()
    child.poll.side_effect = [None]
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=Mock(return_value=child)))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    monkeypatch.setattr(service, "Event", Mock(side_effect=AssertionError("supplied stop was ignored")))
    stop.wait.return_value = True
    assert service.supervise(stop) == 0
    child.terminate.assert_called_once_with()
    child.wait.assert_called_once_with()
    stop.wait.assert_called_once_with(1)


def test_a_supervisor_stopped_before_starting_returns_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    spawn = Mock()
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn))
    stop = Event()
    stop.set()

    assert service.supervise(stop) == 0
    spawn.assert_not_called()


@pytest.mark.feature("scheduler-runner-reload-on-revision")
def test_supervisor_restarts_its_runner_when_the_checkout_revision_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    revisions = iter(["loaded", "moved"])
    roots = []

    def revision(root: Path) -> str:
        roots.append(root)
        return next(revisions)

    monkeypatch.setattr(service, "revision", revision)
    old, new = Mock(pid=11), Mock(pid=12)
    old.poll.side_effect = [None, 0]
    old.returncode = 0
    new.poll.side_effect = [None]
    spawn = Mock(side_effect=[old, new])
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.side_effect = [False, False, True]
    service.supervise(stop)
    assert spawn.call_count == 2
    old.terminate.assert_called_once_with()
    old.wait.assert_called_once_with()
    new.terminate.assert_called_once_with()
    assert roots == [service.ROOT, service.ROOT]
    assert json.loads((tmp_path / "supervisor.json").read_text())["revision"] == "moved"
    assert capsys.readouterr().err.splitlines()[0] == (
        f"the scheduler supervisor {os.getpid()} restarts its runner 11: the checkout moved from loaded to moved"
    )


@pytest.mark.feature("scheduler-runner-reload-on-revision")
def test_supervisor_keeps_its_runner_when_the_revision_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    revisions = iter(["loaded", "", "loaded"])
    monkeypatch.setattr(service, "revision", lambda root: next(revisions))
    child = Mock(pid=11)
    child.poll.return_value = None
    spawn = Mock(return_value=child)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.side_effect = [False, False, True]
    service.supervise(stop)
    assert spawn.call_count == 1
    child.terminate.assert_called_once_with()
    assert json.loads((tmp_path / "supervisor.json").read_text())["revision"] == "loaded"


@pytest.mark.parametrize("variable", ["REDIS_URL", "AGENTIHOOKS_HIVE_REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL"])
@pytest.mark.parametrize("inherited", [False, True])
def test_agentihooks_starts_one_detached_supervisor_when_redis_is_configured(
    monkeypatch, tmp_path, variable, inherited
):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    monkeypatch.setattr(service, "installed", lambda: True)
    spawn = Mock()
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    assert service.ensure_running({}) is False
    spawn.assert_not_called()
    environ = {variable: "redis://proof.invalid/0", "AGENTIHOOKS_SWARM_STORE": "records"}
    monkeypatch.setattr(service, "os", SimpleNamespace(environ=environ, getpid=service.os.getpid))
    assert service.ensure_running(None if inherited else environ) is True
    call = spawn.call_args
    assert call.args[0] == [sys.executable, "-m", "scripts.scheduler.service", "supervise"]
    assert call.kwargs["env"] == environ
    assert call.kwargs["cwd"] == Path(service.__file__).resolve().parents[2]
    assert call.kwargs["stdin"] == subprocess.DEVNULL
    assert call.kwargs["start_new_session"] is True
    assert call.kwargs["stdout"].name == str(tmp_path / "scheduler.log")
    assert call.kwargs["stderr"] is call.kwargs["stdout"]
    assert call.kwargs["stdout"].closed
    with service.machine_lock("startup"):
        assert service.ensure_running(environ) is False
    with service.machine_lock("supervisor"):
        assert service.ensure_running(environ) is False
        stopped = Event()
        stopped.set()
        with pytest.raises(service.AlreadyRunning, match="^scheduler supervisor is already running$"):
            service.supervise(stopped)
    assert spawn.call_count == 1


def test_service_entrypoint_runs_the_configured_redis_scheduler(monkeypatch):
    from scripts.scheduler import service

    redis = object()
    received = []
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda: redis)

    async def run(scheduler):
        received.append(scheduler.state.redis)

    monkeypatch.setattr(service, "run", run)
    monkeypatch.setattr(service, "supervise", Mock(side_effect=AssertionError("unexpected supervisor")))
    assert service.main(["run"]) == 0
    assert received == [redis]


def test_service_entrypoint_reports_a_duplicate_runner(monkeypatch, capsys):
    from scripts.scheduler import service

    monkeypatch.setattr("scripts.swarm.store.redis_client", object)

    async def duplicate(scheduler):
        raise service.AlreadyRunning("scheduler runner is already running")

    monkeypatch.setattr(service, "run", duplicate)
    monkeypatch.setattr(service, "supervise", Mock(side_effect=AssertionError("unexpected supervisor")))
    assert service.main(["run"]) == 2
    assert capsys.readouterr().err == "scheduler runner is already running\n"


@pytest.mark.parametrize("args", [["--help"], ["wrong-mode"]])
def test_service_entrypoint_names_its_command(monkeypatch, capsys, args):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "supervise", Mock(side_effect=AssertionError("invalid mode was accepted")))
    with pytest.raises(SystemExit) as result:
        service.main(args)
    output = capsys.readouterr()
    assert result.value.code == (0 if args == ["--help"] else 2)
    assert (output.out or output.err).splitlines()[0] == (
        "usage: agentihooks scheduler service [-h] {run,supervise,probe}"
    )


def test_supervisor_entrypoint_stops_on_signals_and_restores_handlers(monkeypatch):
    from scripts.scheduler import service

    handlers = {15: object(), 2: object()}
    previous = dict(handlers)

    def wire(number, handler):
        handlers[number] = handler

    monkeypatch.setattr(
        service,
        "signal",
        SimpleNamespace(SIGTERM=15, SIGINT=2, getsignal=handlers.get, signal=wire, Signals=signal.Signals),
    )
    calls = []

    def supervise(stop):
        assert stop.is_set() is False
        handlers[15](15, None)
        assert stop.is_set() is True
        stop.clear()
        handlers[2](2, None)
        assert stop.is_set() is True
        calls.append("supervised")
        return 0

    monkeypatch.setattr(service, "supervise", supervise)
    assert service.main(["supervise"]) == 0
    assert calls == ["supervised"]
    assert handlers == previous


def test_machine_lock_directory_is_shared_across_profile_configurations(monkeypatch):
    from scripts.scheduler import service

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("AGENTIHOOKS_SWARM_REDIS_URL", raising=False)
    directory = service.runtime_dir()
    monkeypatch.setenv("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh"))
    monkeypatch.setenv("XDG_CONFIG_HOME", "/proof/one")
    monkeypatch.setenv("AGENTIHOOKS_HOME", "/proof/two")
    assert service.runtime_dir() == directory
    assert directory.relative_to(Path.home()).parts == (".cache", "agentihooks", "scheduler")


def test_same_domain_refuses_a_second_runner_and_distinct_domains_coexist(tmp_path, monkeypatch):
    from scripts.scheduler import service

    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    first = {
        "AGENTIHOOKS_DEPLOYMENT": "cloud",
        "AGENTIHOOKS_HIVE_ID": "first",
        "AGENTIHOOKS_HIVE_REDIS_URL": "redis://one.invalid:6380/2",
    }
    other_member = {**first, "AGENTIHOOKS_HIVE_ID": "second"}
    other_endpoint = {**first, "AGENTIHOOKS_HIVE_REDIS_URL": "redis://two.invalid:6380/2"}
    with service.machine_lock("runner", environ=first):
        with pytest.raises(service.AlreadyRunning):
            with service.machine_lock("runner", environ=dict(first)):
                pass
        with service.machine_lock("runner", environ=other_member):
            with service.machine_lock("runner", environ=other_endpoint):
                assert len({service.runtime_dir(env) for env in (first, other_member, other_endpoint)}) == 3


def test_domain_defaults_keep_equivalent_redis_endpoints_together(tmp_path, monkeypatch):
    from scripts.scheduler import service

    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    default = tmp_path / ".cache" / "agentihooks" / "scheduler"
    assert service.runtime_dir({}) == default
    assert service.runtime_dir({"AGENTIHOOKS_HIVE_ID": "member"}) == default
    assert service.runtime_dir({"AGENTIHOOKS_DEPLOYMENT": "cloud"}) == default
    endpoint = service.runtime_dir({"AGENTIHOOKS_SWARM_REDIS_URL": "redis://scheduler.invalid"})
    assert endpoint.name == "ea64452fbe69cb75783b66872df777d82305b62c912ea1d2a82decf5afde3703"
    assert service.runtime_dir({"AGENTIHOOKS_SWARM_REDIS_URL": "redis://scheduler.invalid:6379/0"}) == endpoint
    assert service.runtime_dir({"AGENTIHOOKS_SWARM_REDIS_URL": "rediss://scheduler.invalid:6379/0"}) != endpoint


def test_supervisor_startup_and_log_use_the_explicit_domain(tmp_path, monkeypatch):
    from scripts.scheduler import service

    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(service, "installed", lambda: True)
    active = {
        "AGENTIHOOKS_DEPLOYMENT": "cloud",
        "AGENTIHOOKS_HIVE_ID": "member",
        "AGENTIHOOKS_HIVE_REDIS_URL": "redis://scheduler.invalid:6380/2",
        "AGENTIHOOKS_SWARM_STORE": "records",
    }
    spawn = Mock()
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    directory = service.runtime_dir(active)
    with service.machine_lock("startup", environ=active):
        assert service.ensure_running(active) is False
    with service.machine_lock("supervisor", environ=active):
        assert service.ensure_running(active) is False
    spawn.assert_not_called()
    assert service.ensure_running(active) is True
    assert spawn.call_args.kwargs["env"] == active
    assert spawn.call_args.kwargs["stdout"].name == str(directory / "scheduler.log")
    assert spawn.call_count == 1


def test_a_supervisor_records_the_root_and_revision_it_loaded_before_its_runner(monkeypatch, tmp_path):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)

    def revision(root):
        assert service.holder({}) is None, "the supervisor read git while holding its lock"
        return f"revision of {root}"

    monkeypatch.setattr(service, "revision", revision)
    monkeypatch.setattr(service.time, "time", lambda: 1_000.0)
    seen = []
    child = Mock()
    child.poll.side_effect = [None]

    def spawn(argv, **kwargs):
        seen.append(json.loads((tmp_path / "supervisor.json").read_text()))
        return child

    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.return_value = True
    service.supervise(stop)
    root = Path(service.__file__).resolve().parents[2]
    assert seen == [{"pid": os.getpid(), "root": str(root), "revision": f"revision of {root}", "started": 1_000.0}]


def test_revision_names_the_checked_out_commit_and_nothing_without_one(tmp_path):
    from scripts.scheduler import service

    git = ["git", "-c", "user.name=proof", "-c", "user.email=proof@invalid", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    assert service.revision(tmp_path) == ""
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "proof"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert service.revision(tmp_path) == head
    assert service.revision(tmp_path / "missing") == ""


def test_revision_asks_git_once_with_a_bounded_wait(monkeypatch):
    from scripts.scheduler import service

    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(service.subprocess, "run", run)
    assert service.revision("/installed") == ""
    assert calls == [
        (["git", "-C", "/installed", "rev-parse", "HEAD"], {"capture_output": True, "text": True, "timeout": 10})
    ]
    monkeypatch.setattr(service.subprocess, "run", Mock(side_effect=FileNotFoundError("git")))
    assert service.revision("/installed") == ""


def test_holder_reads_the_record_of_the_supervisor_holding_its_lock(monkeypatch, tmp_path):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    assert service.holder({}) is None
    record = {"pid": os.getpid(), "root": "/installed", "revision": "r1", "started": 5.0}
    with service.machine_lock("supervisor"):
        assert service.holder({}) == {"pid": os.getpid()}
        (tmp_path / "supervisor.json").write_text(json.dumps(record))
        assert service.holder({}) == record
        (tmp_path / "supervisor.json").write_text(json.dumps({**record, "pid": os.getpid() + 1}))
        assert service.holder({}) == {"pid": os.getpid()}
        (tmp_path / "supervisor.json").write_text("{")
        assert service.holder({}) == {"pid": os.getpid()}
        (tmp_path / "supervisor.json").write_text(f"[{os.getpid()}]")
        assert service.holder({}) == {"pid": os.getpid()}
    assert service.holder({}) is None


def test_holder_reads_the_lock_and_record_of_the_given_domain(monkeypatch, tmp_path):
    from scripts.scheduler import service

    domain = {"AGENTIHOOKS_SWARM_REDIS_URL": "redis://domain.invalid/2"}
    monkeypatch.setattr(
        service, "runtime_dir", lambda environ=None: tmp_path / ("domain" if environ == domain else "default")
    )
    (tmp_path / "domain").mkdir()
    with service.machine_lock("supervisor", environ=domain):
        record = {"pid": os.getpid(), "root": "/installed", "revision": "r1", "started": 5.0}
        (tmp_path / "domain" / "supervisor.json").write_text(json.dumps(record))
        assert service.holder(domain) == record
    with service.machine_lock("supervisor"):
        assert service.holder(domain) is None


def test_holder_of_a_lock_with_no_pid_names_pid_zero(monkeypatch, tmp_path):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    with (tmp_path / "supervisor.lock").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert service.holder({}) == {"pid": 0}


def _clock(monkeypatch, service, slept):
    now = [0.0]
    monkeypatch.setattr(service.time, "monotonic", lambda: now[0])

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(service.time, "sleep", sleep)


def test_drain_terminates_the_supervisor_and_waits_for_its_lock_to_free(monkeypatch, tmp_path):
    from scripts.scheduler import service

    monkeypatch.setattr(
        service, "runtime_dir", lambda environ=None: tmp_path / ("given" if environ == {} else "default")
    )
    (tmp_path / "given").mkdir()
    slept, sent = [], []
    _clock(monkeypatch, service, slept)
    held = service.machine_lock("supervisor", environ={})
    held.__enter__()
    monkeypatch.setattr(service.os, "kill", lambda pid, number: sent.append((pid, number)))
    exits = iter([False, True])

    def sleep(seconds):
        slept.append(seconds)
        if next(exits):
            held.__exit__(None, None, None)

    monkeypatch.setattr(service.time, "sleep", sleep)
    assert service.drain(4242, {}) is True
    assert sent == [(4242, signal.SIGTERM)]
    assert slept == [1, 1]


def test_drain_gives_up_after_its_wait_while_the_supervisor_holds_on(monkeypatch, tmp_path):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    slept = []
    _clock(monkeypatch, service, slept)
    monkeypatch.setattr(service.os, "kill", lambda pid, number: None)
    with service.machine_lock("supervisor"):
        assert service.drain(4242, {}) is False
    assert slept == [1] * 30


def test_drain_of_a_supervisor_already_gone_needs_no_wait(monkeypatch, tmp_path):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)

    def gone(pid, number):
        raise ProcessLookupError(pid)

    monkeypatch.setattr(service.os, "kill", gone)
    monkeypatch.setattr(service.time, "sleep", lambda seconds: pytest.fail("drain waited"))
    assert service.drain(1, {}) is True


@pytest.mark.parametrize("pid", [0, -1])
def test_drain_never_signals_without_a_supervisor_pid(monkeypatch, tmp_path, pid):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service.os, "kill", lambda pid, number: pytest.fail("drain signalled a process group"))
    assert service.drain(pid, {}) is False


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_a_signalled_runner_finishes_the_dispatch_in_hand_and_exits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, number: int
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    dispatched = []

    def run_due():
        if dispatched:
            raise AssertionError("the runner kept dispatching after its signal")
        os.kill(os.getpid(), number)
        dispatched.append("finished")

    def unhandled(number, frame):
        raise AssertionError("the signal reached the process handler")

    previous = signal.signal(number, unhandled)
    try:
        asyncio.run(service.run(SimpleNamespace(document=_hosted, run_due=run_due, collect_runs=Mock())))
    finally:
        signal.signal(number, previous)
    assert dispatched == ["finished"]
    with service.machine_lock("runner"):
        pass


@pytest.mark.parametrize("installed", [False, True])
def test_only_a_supervisor_off_the_installed_code_is_tied_to_its_starter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, installed: bool
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "installed", lambda: installed)
    spawn = Mock()
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    environ = {"AGENTIHOOKS_SWARM_STORE": "records", service.STARTER: "7"}
    assert service.ensure_running(environ) is True
    tied = {} if installed else {service.STARTER: str(os.getpid())}
    assert spawn.call_args.kwargs["env"] == {"AGENTIHOOKS_SWARM_STORE": "records", **tied}
    assert environ[service.STARTER] == "7"


@pytest.mark.parametrize("installed", [False, True])
def test_installed_compares_the_loaded_root_with_the_installed_agentihooks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, installed: bool
) -> None:
    from scripts.scheduler import service

    root = tmp_path / "installed"
    root.mkdir()
    monkeypatch.setattr(service, "ROOT", root)
    monkeypatch.setattr(service, "_package_folder", lambda: None)
    monkeypatch.setattr("scripts.install.install_root", lambda: service.ROOT if installed else tmp_path)
    assert service.installed() is installed


def _tied_supervisor(monkeypatch, tmp_path, service, parents, polls):
    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    child = Mock()
    child.poll.side_effect = polls
    spawn = Mock(return_value=child)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn))
    ppids = iter(parents)
    monkeypatch.setattr(
        service,
        "os",
        SimpleNamespace(environ={service.STARTER: "41"}, getpid=service.os.getpid, getppid=lambda: next(ppids)),
    )
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.return_value = False
    service.supervise(stop)
    return child, spawn, stop


def test_a_tied_supervisor_stops_its_runner_once_its_starter_is_gone(monkeypatch, tmp_path):
    from scripts.scheduler import service

    child, spawn, stop = _tied_supervisor(monkeypatch, tmp_path, service, [41, 41, 1], [None, None, None])
    spawn.assert_called_once()
    child.terminate.assert_called_once_with()
    child.wait.assert_called_once_with()
    assert stop.wait.call_count == 3


def test_a_tied_supervisor_ends_between_runners_once_its_starter_is_gone(monkeypatch, tmp_path):
    from scripts.scheduler import service

    child, spawn, stop = _tied_supervisor(monkeypatch, tmp_path, service, [41, 1], [1, 1])
    assert spawn.call_count == 2
    child.terminate.assert_not_called()
    assert stop.wait.call_count == 2


def _unit_home(monkeypatch, tmp_path, service, *, marked, installed, returncode=0):
    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(service, "installed", lambda: True)
    environ = {"AGENTIHOOKS_SWARM_STORE": "records", "AGENTIHOOKS_SWARM_REDIS_URL": "redis://unit.invalid:6379/0"}
    directory = service.runtime_dir(environ)
    directory.mkdir(parents=True)
    if marked:
        (directory / "agentihooks-scheduler.service").write_text("agentihooks-scheduler.service")
    if installed:
        units = tmp_path / ".config" / "systemd" / "user"
        units.mkdir(parents=True)
        (units / "agentihooks-scheduler.service").write_text("[Service]\n")
    spawn, run = Mock(), Mock(return_value=subprocess.CompletedProcess([], returncode))
    monkeypatch.setattr(
        service,
        "subprocess",
        SimpleNamespace(
            Popen=spawn,
            run=run,
            DEVNULL=subprocess.DEVNULL,
            SubprocessError=subprocess.SubprocessError,
        ),
    )
    return environ, spawn, run


def test_a_runtime_folder_its_unit_owns_starts_the_scheduler_unit_instead_of_a_child(monkeypatch, tmp_path):
    from scripts.scheduler import service

    environ, spawn, run = _unit_home(monkeypatch, tmp_path, service, marked=True, installed=True)
    assert service.ensure_running(environ) is True
    spawn.assert_not_called()
    run.assert_called_once_with(
        ["systemctl", "--user", "start", "--no-block", "agentihooks-scheduler.service"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
        check=False,
    )
    with service.machine_lock("supervisor", environ=environ):
        assert service.ensure_running(environ) is False
    run.assert_called_once()


def test_a_scheduler_unit_that_will_not_start_falls_back_to_a_child(monkeypatch, tmp_path):
    from scripts.scheduler import service

    environ, spawn, run = _unit_home(monkeypatch, tmp_path, service, marked=True, installed=True, returncode=1)
    assert service.ensure_running(environ) is True
    run.assert_called_once()
    assert spawn.call_args.args[0] == [sys.executable, "-m", "scripts.scheduler.service", "supervise"]


@pytest.mark.parametrize("failure", [OSError("no systemctl"), subprocess.TimeoutExpired("systemctl", 30)])
def test_a_scheduler_unit_start_that_raises_falls_back_to_a_child(monkeypatch, tmp_path, failure):
    from scripts.scheduler import service

    environ, spawn, run = _unit_home(monkeypatch, tmp_path, service, marked=True, installed=True)
    run.side_effect = failure
    assert service.ensure_running(environ) is True
    assert spawn.call_count == 1


@pytest.mark.parametrize(("marked", "installed"), [(True, False), (False, True), (False, False)])
def test_a_runtime_folder_without_the_unit_mark_and_its_unit_file_spawns_a_child(
    monkeypatch, tmp_path, marked, installed
):
    from scripts.scheduler import service

    environ, spawn, run = _unit_home(monkeypatch, tmp_path, service, marked=marked, installed=installed)
    assert service.ensure_running(environ) is True
    run.assert_not_called()
    assert spawn.call_args.args[0] == [sys.executable, "-m", "scripts.scheduler.service", "supervise"]


def test_a_supervisor_started_by_its_unit_marks_its_runtime_folder_before_it_locks(monkeypatch, tmp_path):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path / "scheduler")
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_UNIT", "1")
    stopped = Event()
    stopped.set()
    (tmp_path / "scheduler").mkdir()
    with service.machine_lock("supervisor"):
        with pytest.raises(service.AlreadyRunning):
            service.supervise(stopped)
    assert (tmp_path / "scheduler" / "agentihooks-scheduler.service").read_text() == "agentihooks-scheduler.service"


def test_a_supervisor_started_by_its_unit_drains_one_started_outside_it_then_takes_the_lock(
    monkeypatch, tmp_path, capsys
):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_UNIT", "1")
    asked, drained = [], []
    monkeypatch.setattr(service, "holder", lambda environ: asked.append(environ) or {"pid": 4242})
    monkeypatch.setattr(service, "drain", lambda pid, environ: drained.append((pid, environ)) or True)
    stopped = Event()
    stopped.set()
    service.supervise(stopped)
    assert asked == [os.environ]
    assert drained == [(4242, os.environ)]
    assert capsys.readouterr() == ("", "the scheduler unit takes over from supervisor 4242, started outside it\n")
    assert json.loads((tmp_path / "supervisor.json").read_text())["pid"] == os.getpid()


@pytest.mark.parametrize(("unit", "held"), [("1", None), ("1", "self"), ("", 4242)])
def test_a_supervisor_drains_no_holder_unless_its_unit_started_it_and_another_holds(monkeypatch, tmp_path, unit, held):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_UNIT", unit)
    pid = os.getpid() if held == "self" else held
    monkeypatch.setattr(service, "holder", lambda environ: None if pid is None else {"pid": pid})
    monkeypatch.setattr(service, "drain", Mock(side_effect=AssertionError("drained without cause")))
    stopped = Event()
    stopped.set()
    service.supervise(stopped)


def test_a_supervisor_started_by_its_unit_creates_and_marks_a_new_runtime_folder(monkeypatch, tmp_path):
    from scripts.scheduler import service

    folder = tmp_path / "cache" / "scheduler"
    monkeypatch.setattr(service, "runtime_dir", lambda *_args: folder)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_UNIT", "1")
    stopped = Event()
    stopped.set()
    service.supervise(stopped)
    assert (folder / "agentihooks-scheduler.service").read_text() == "agentihooks-scheduler.service"


@pytest.mark.parametrize("value", [None, ""])
def test_a_supervisor_started_outside_its_unit_leaves_no_mark(monkeypatch, tmp_path, value):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    if value is None:
        monkeypatch.delenv("AGENTIHOOKS_SCHEDULER_UNIT", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_UNIT", value)
    stopped = Event()
    stopped.set()
    service.supervise(stopped)
    assert not (tmp_path / "agentihooks-scheduler.service").exists()


@pytest.mark.parametrize(
    ("environ", "identity"),
    [
        ({}, ["memory", "", "", "", None]),
        (
            {
                "AGENTIHOOKS_BUS": "nats",
                "AGENTIHOOKS_BUS_URL": "nats://bus:4222",
                "AGENTIHOOKS_DEPLOYMENT": "distributed",
                "AGENTIHOOKS_HIVE_ID": "h1",
            },
            ["nats", "nats://bus:4222", "distributed", "h1", None],
        ),
    ],
    ids=["defaults", "named"],
)
def test_a_bus_runtime_folder_is_named_by_its_bus_identity(environ, identity):
    import hashlib

    from scripts.scheduler import service

    folder = service.runtime_dir({"AGENTIHOOKS_STATE_BACKEND": "bus", **environ})
    digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    assert folder == Path.home() / ".cache" / "agentihooks" / "scheduler" / digest


def test_a_supervisor_names_each_runner_exit_and_its_respawn(monkeypatch, tmp_path, capsys):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    children = [Mock(pid=101, returncode=1), Mock(pid=102, returncode=-9)]
    for child in children:
        child.poll.return_value = child.returncode
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=Mock(side_effect=children)))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.side_effect = [False, True]
    service.supervise(stop)
    assert capsys.readouterr().err.splitlines() == [
        "the scheduler runner 101 exited with code 1",
        f"the scheduler supervisor {os.getpid()} starts its runner again",
        "the scheduler runner 102 exited with code -9",
    ]


@pytest.mark.parametrize(("parents", "polls"), [([41, 41, 1], [None, None, None]), ([41, 1], [1, 1])])
def test_a_tied_supervisor_names_its_gone_starter_as_the_reason_it_stops(monkeypatch, tmp_path, capsys, parents, polls):
    from scripts.scheduler import service

    _tied_supervisor(monkeypatch, tmp_path, service, parents, polls)
    said = capsys.readouterr().err.splitlines()
    assert said[-1] == f"the scheduler supervisor {os.getpid()} stops: its starter 41 is gone"
    assert sum("is gone" in line for line in said) == 1


@pytest.mark.parametrize(("unit", "suffix"), [("", ""), ("1", " from its unit")])
def test_a_signalled_supervisor_names_the_signal_and_its_unit(monkeypatch, capsys, unit, suffix):
    from scripts.scheduler import service

    monkeypatch.setenv(service.UNIT_ENV, unit)

    def supervise(stop):
        os.kill(os.getpid(), signal.SIGTERM)
        os.kill(os.getpid(), signal.SIGINT)
        assert stop.is_set() is True
        return 0

    monkeypatch.setattr(service, "supervise", supervise)
    assert service.main(["supervise"]) == 0
    pid = os.getpid()
    assert capsys.readouterr().err.splitlines() == [
        f"the scheduler supervisor {pid} stops on SIGTERM{suffix}",
        f"the scheduler supervisor {pid} stops on SIGINT{suffix}",
    ]


def test_a_supervisor_that_raises_names_the_exception_it_exits_on(monkeypatch, capsys):
    from scripts.scheduler import service

    def supervise(stop):
        raise RuntimeError("the runner record is unreadable")

    monkeypatch.setattr(service, "supervise", supervise)
    with pytest.raises(RuntimeError, match="^the runner record is unreadable$"):
        service.main(["supervise"])
    assert capsys.readouterr().err == (
        f"the scheduler supervisor {os.getpid()} exits on RuntimeError: the runner record is unreadable\n"
    )


def _monotonic(service: ModuleType, monkeypatch: pytest.MonkeyPatch, readings: list[int]) -> None:
    ticks = iter(readings)
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: next(ticks), time=service.time.time))


@pytest.mark.feature("scheduler-unreachable-endpoint-stop")
async def test_a_runner_stops_once_its_state_store_stays_silent_past_the_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.scheduler import service
    from scripts.storage import errors as exceptions

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof-323133-t1749-2")
    _monotonic(service, monkeypatch, [0, 100, 300, 400])
    stop, passes = asyncio.Event(), []

    def drain() -> None:
        passes.append(1)
        if len(passes) == 4:
            stop.set()
        raise exceptions.StoreGone("Connection refused")

    assert (
        await service.run(
            cast("Scheduler", SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())), stop
        )
        is True
    )
    assert passes == [1, 1, 1]
    assert capsys.readouterr().err.splitlines() == [
        "scheduler pass skipped: the state store did not answer",
        "scheduler pass skipped: the state store did not answer",
        "scheduler stops: the state store did not answer for 300 seconds",
    ]


@pytest.mark.feature("scheduler-unreachable-endpoint-stop")
async def test_an_answer_restarts_the_silence_bound(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.scheduler import service
    from scripts.storage import errors as exceptions

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof-323133-t1749-2")
    _monotonic(service, monkeypatch, [0, 299, 598])
    stop, passes = asyncio.Event(), []

    def drain() -> None:
        passes.append(1)
        if len(passes) == 4:
            stop.set()
        if len(passes) != 2:
            raise exceptions.StoreGone("Connection refused")

    assert (
        await service.run(
            cast("Scheduler", SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())), stop
        )
        is False
    )
    assert passes == [1, 1, 1, 1]


@pytest.mark.feature("scheduler-unreachable-endpoint-stop")
@pytest.mark.parametrize("answer", ["Busy", "StoreRefused", "StateConflict"])
async def test_a_store_that_answers_with_an_error_restarts_the_silence_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: str
) -> None:
    from scripts.events.state import StateConflict
    from scripts.scheduler import service
    from scripts.scheduler.lease import Busy
    from scripts.storage import errors as exceptions

    answers = {"Busy": Busy, "StoreRefused": exceptions.StoreRefused, "StateConflict": StateConflict}

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof-323133-t1749-2")
    _monotonic(service, monkeypatch, [0, 300])
    stop, passes = asyncio.Event(), []

    def drain() -> None:
        passes.append(1)
        if len(passes) == 2:
            raise answers[answer]("held")
        if len(passes) == 4:
            stop.set()
            return
        raise exceptions.StoreGone("Connection refused")

    assert (
        await service.run(
            cast("Scheduler", SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())), stop
        )
        is False
    )
    assert passes == [1, 1, 1, 1]


@pytest.mark.feature("scheduler-unreachable-endpoint-stop")
@pytest.mark.parametrize("swarm", ["rig-grade-swarm", ""])
async def test_a_runner_outside_a_proof_swarm_keeps_waiting_for_its_state_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, swarm: str
) -> None:
    from scripts.scheduler import service
    from scripts.storage import errors as exceptions

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", swarm)
    _monotonic(service, monkeypatch, [0, 300, 600, 900])
    stop, passes = asyncio.Event(), []

    def drain() -> None:
        passes.append(1)
        if len(passes) == 4:
            stop.set()
        raise exceptions.StoreGone("Connection refused")

    assert (
        await service.run(
            cast("Scheduler", SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())), stop
        )
        is False
    )
    assert passes == [1, 1, 1, 1]


@pytest.mark.feature("scheduler-unreachable-endpoint-stop")
def test_only_a_refused_or_timed_out_call_counts_as_an_unanswered_state_store() -> None:
    from nats import errors

    from scripts.events import state
    from scripts.storage.errors import StoreGone, StoreSilent

    assert state.unanswered({}) == (StoreGone, StoreSilent, OSError)
    assert state.unanswered({"AGENTIHOOKS_STATE_BACKEND": "bus"}) == (
        errors.ConnectionClosedError,
        errors.NoServersError,
        errors.TimeoutError,
        OSError,
    )


@pytest.mark.feature("scheduler-unreachable-endpoint-stop")
@pytest.mark.parametrize(("silent", "code"), [(True, 3), (False, 0)])
def test_the_runner_entrypoint_exits_with_the_unreachable_code_only_when_it_stopped_on_silence(
    monkeypatch: pytest.MonkeyPatch, silent: bool, code: int
) -> None:
    from scripts.scheduler import service

    async def run(scheduler: object) -> bool:
        return silent

    monkeypatch.setattr(service, "Scheduler", Mock())
    monkeypatch.setattr(service, "run", run)
    assert service.main(["run"]) == code


@pytest.mark.feature("scheduler-unreachable-endpoint-stop")
def test_a_supervisor_ends_without_a_new_runner_once_its_runner_stopped_on_silence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    child = Mock(pid=101, returncode=3)
    child.poll.return_value = 3
    spawn = Mock(side_effect=[child, AssertionError("a silent endpoint got a new runner")])
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.return_value = False
    assert service.supervise(stop) == 3
    spawn.assert_called_once()
    assert capsys.readouterr().err.splitlines() == [
        "the scheduler runner 101 exited with code 3",
        f"the scheduler supervisor {os.getpid()} stops: its state store did not answer",
    ]


REFUSALS = [
    ("LoginRefused", "invalid username-password pair or user is disabled."),
    ("LoginMalformed", "wrong number of arguments for 'auth' command"),
    ("NotPermitted", "this user has no permissions to run the 'hello' command"),
]


@pytest.mark.feature("scheduler-credential-refusal-stop")
@pytest.mark.parametrize(("refusal", "text"), REFUSALS)
@pytest.mark.parametrize("swarm", ["rig-grade-swarm", "proof-323133-t1749-2"])
async def test_a_refused_credential_stops_the_runner_on_its_first_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    refusal: str,
    text: str,
    swarm: str,
) -> None:
    from scripts.scheduler import service
    from scripts.storage import errors as exceptions

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", swarm)
    stop, passes = asyncio.Event(), []

    def drain() -> None:
        passes.append(1)
        if len(passes) == 2:
            stop.set()
        raise getattr(exceptions, refusal)(text)

    with pytest.raises(service.Refused, match=f"^{refusal}: "):
        await service.run(
            cast("Scheduler", SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())), stop
        )
    assert passes == [1]
    assert capsys.readouterr().err == f"scheduler stops: the state store refused its credential ({refusal}: {text})\n"


@pytest.mark.feature("scheduler-credential-refusal-stop")
@pytest.mark.parametrize(
    ("failure", "text"),
    [
        ("StoreGone", "Connection refused"),
        ("StoreSilent", "Timeout reading from socket"),
        ("StoreRefused", "held"),
    ],
)
async def test_a_store_that_times_out_drops_or_answers_an_error_still_gets_a_new_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], failure: str, text: str
) -> None:
    from scripts.scheduler import service
    from scripts.storage import errors as exceptions

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")
    stop, passes = asyncio.Event(), []

    def drain() -> None:
        passes.append(1)
        if len(passes) == 2:
            stop.set()
            return
        raise getattr(exceptions, failure)(text)

    assert (
        await service.run(
            cast("Scheduler", SimpleNamespace(document=_hosted, run_due=drain, collect_runs=Mock())), stop
        )
        is False
    )
    assert passes == [1, 1]
    assert capsys.readouterr().err == "scheduler pass skipped: the state store did not answer\n"


@pytest.mark.feature("scheduler-credential-refusal-stop")
def test_only_a_refused_login_or_acl_counts_as_a_refused_credential() -> None:
    from nats import errors

    from scripts.events import state
    from scripts.storage.errors import LoginMalformed, LoginRefused, NotPermitted

    assert state.refused({}) == (LoginRefused, LoginMalformed, NotPermitted)
    assert state.refused({"AGENTIHOOKS_STATE_BACKEND": "bus"}) == (errors.AuthorizationError,)


@pytest.mark.feature("scheduler-credential-refusal-stop")
def test_the_runner_entrypoint_exits_with_the_refused_code_when_its_credential_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.scheduler import service

    async def run(scheduler: object) -> bool:
        raise service.Refused("LoginRefused: invalid username-password pair or user is disabled.")

    monkeypatch.setattr(service, "Scheduler", Mock())
    monkeypatch.setattr(service, "run", run)
    assert service.main(["run"]) == 4


@pytest.mark.feature("scheduler-credential-refusal-stop")
def test_a_supervisor_ends_without_a_new_runner_once_its_runner_was_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    child = Mock(pid=101, returncode=4)
    child.poll.return_value = 4
    spawn = Mock(side_effect=[child, AssertionError("a refused credential got a new runner")])
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.return_value = False
    assert service.supervise(stop) == 4
    spawn.assert_called_once()
    assert capsys.readouterr().err.splitlines() == [
        "the scheduler runner 101 exited with code 4",
        f"the scheduler supervisor {os.getpid()} stops: its state store refused its credential",
    ]


@pytest.mark.feature("scheduler-credential-refusal-stop")
@pytest.mark.parametrize("code", [4, 0])
def test_the_supervisor_entrypoint_exits_with_the_code_its_supervisor_stopped_on(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "supervise", lambda stop: code)
    assert service.main(["supervise"]) == code


def _stopped_supervisor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int, run: Callable[..., object]) -> Mock:
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    monkeypatch.setattr(service, "installed", lambda: True)
    runner = Mock(pid=101, returncode=code)
    runner.poll.return_value = code
    spawn = Mock(side_effect=[runner, None, None, None])
    monkeypatch.setattr(
        service,
        "subprocess",
        SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL, run=run, SubprocessError=subprocess.SubprocessError),
    )
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.return_value = code == 0
    assert service.supervise(stop) == code
    return spawn


@pytest.mark.feature("scheduler-refused-restart-skip")
@pytest.mark.parametrize("code", [3, 0])
def test_a_supervisor_that_stopped_on_silence_or_cleanly_is_started_again_on_the_next_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int
) -> None:
    from scripts.scheduler import service

    (tmp_path / service.REFUSAL).touch()
    probe = Mock(side_effect=AssertionError("a scheduler that was not refused got a probe"))
    spawn = _stopped_supervisor(monkeypatch, tmp_path, code, probe)
    assert not (tmp_path / service.REFUSAL).exists()
    assert (
        service.ensure_running(
            {"AGENTIHOOKS_SWARM_STORE": "records", "AGENTIHOOKS_SWARM_REDIS_URL": "redis://swarm.invalid:6379/3"}
        )
        is True
    )
    assert spawn.call_count == 2
    assert spawn.call_args.args == (service._command("supervise"),)


@pytest.mark.feature("scheduler-refused-restart-skip")
def test_the_wait_pass_starts_no_scheduler_after_a_refused_exit_while_its_ping_answers_and_its_reads_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.scheduler import service
    from scripts.storage import errors as exceptions
    from scripts.swarm import store

    acl = {"refused": True}
    commands: list[str] = []

    def command(name: str, answer: object) -> Callable[..., object]:
        def call(*_args: object) -> object:
            commands.append(name)
            if acl["refused"] and name != "ping":
                raise exceptions.NotPermitted(f"this user has no permissions to run the '{name}' command")
            return answer

        return call

    client = SimpleNamespace(ping=command("ping", True), hget=command("hget", None))
    monkeypatch.setattr(store, "_pooled_client", lambda pid: client)
    probes: list[tuple[list[str], dict[str, object]]] = []

    def probe(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        probes.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, service.main(argv[-1:]))

    spawn = _stopped_supervisor(monkeypatch, tmp_path, 4, probe)
    environ = {"AGENTIHOOKS_SWARM_STORE": "records", "AGENTIHOOKS_SWARM_REDIS_URL": "redis://swarm.invalid:6379/3"}
    assert [service.ensure_running(environ) for _ in range(3)] == [False, False, False]
    assert spawn.call_count == 1
    assert commands == ["ping", "hget"] * 3
    assert (tmp_path / service.REFUSAL).is_file()
    acl["refused"] = False
    assert service.ensure_running(environ) is True
    assert spawn.call_count == 2
    assert spawn.call_args.args == (service._command("supervise"),)
    assert not (tmp_path / service.REFUSAL).exists()
    assert service.ensure_running(environ) is True
    called = {"cwd": service.ROOT, "env": environ, "stdin": subprocess.DEVNULL, "capture_output": True, "timeout": 30}
    assert probes == [(service._command("probe"), called)] * 4


@pytest.mark.feature("scheduler-refused-restart-skip")
@pytest.mark.parametrize(
    "outcome",
    [subprocess.TimeoutExpired(["probe"], 30), OSError("no interpreter"), subprocess.CompletedProcess(["probe"], 1)],
    ids=["timeout", "unstarted", "crashed"],
)
def test_a_probe_that_fails_times_out_or_cannot_start_keeps_a_refused_scheduler_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: object
) -> None:
    from scripts.scheduler import service

    spawn = _stopped_supervisor(monkeypatch, tmp_path, 4, Mock(side_effect=[outcome]))
    monkeypatch.setattr(service, "runtime_dir", lambda environ=None: tmp_path if environ else tmp_path / "unread")
    assert (
        service.ensure_running(
            {"AGENTIHOOKS_SWARM_STORE": "records", "AGENTIHOOKS_SWARM_REDIS_URL": "redis://swarm.invalid:6379/3"}
        )
        is False
    )
    assert spawn.call_count == 1
    assert (tmp_path / service.REFUSAL).is_file()


@pytest.mark.feature("scheduler-refused-restart-skip")
def test_the_probe_returns_the_refused_code_when_the_bus_refuses_its_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nats import errors

    from scripts.scheduler import service
    from scripts.scheduler.core import Scheduler

    keys: list[str] = []

    def get(key: str) -> None:
        keys.append(key)
        raise errors.AuthorizationError()

    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "bus")
    scheduler = Scheduler(cast("StateStore", SimpleNamespace(get=get)))
    assert service.probe(scheduler) == service.REFUSED
    assert keys == [scheduler.name("entries")]


def test_a_takeover_whose_old_supervisor_will_not_drain_says_so(monkeypatch, tmp_path, capsys):
    from scripts.scheduler import service

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "revision", lambda root: "loaded")
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_UNIT", "1")
    monkeypatch.setattr(service, "holder", lambda environ: {"pid": 4242})
    monkeypatch.setattr(service, "drain", lambda pid, environ: False)
    stopped = Event()
    stopped.set()
    service.supervise(stopped)
    assert capsys.readouterr().err.splitlines() == [
        "the scheduler unit takes over from supervisor 4242, started outside it",
        "the scheduler supervisor 4242 still held its lock after 30 seconds",
    ]


def test_a_supervisor_already_running_prints_one_reason_line(monkeypatch, capsys):
    from scripts.scheduler import service

    def supervise(stop):
        raise service.AlreadyRunning("scheduler supervisor is already running")

    monkeypatch.setattr(service, "supervise", supervise)
    assert service.main(["supervise"]) == 2
    assert capsys.readouterr().err == "scheduler supervisor is already running\n"
