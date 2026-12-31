"""What the scheduler service starts with: the settings on its lists, and nothing of the agent whose launch starts it."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hooks.mcp import _session
from scripts import access_env, init_agent, proof_own_ledger, runtime_env
from scripts.scheduler import service
from scripts.swarm_ledger import ledger_link

pytestmark = pytest.mark.unit

PROOF = "proof-a1b2c3-store-1"
BASE = {"HOME": "/home/op", "PATH": os.environ["PATH"], "AGENTIHOOKS_SWARM_STORE": "records"}
AGENT = {
    *init_agent.SWARM_IDENTITY,
    *_session.CALLER_VARIABLES,
    *_session.SESSION_VARIABLES,
    "AGENTIHOOKS_LEDGER_AGENT_TOKEN",
    "AGENTIHOOKS_SWARM_REPO",
    "AGENTIHOOKS_SLOT_EXECUTION",
    "AGENTIHOOKS_PREDECESSOR_SESSION",
    "AGENTIHOOKS_PROFILE",
    "AGENTIHOOKS_QUICK_SWARM",
    "AH_CC_TOKEN_one",
    "CLAUDECODE",
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "HERDR_PANE_ID",
    "SWARM_SECRET",
    service.UNIT_ENV,
    "A_NAME_NOBODY_LISTED",
}
JOB = "import json, os; print(json.dumps(sorted(os.environ)))"
RUNNER = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {JOB!r}], check=True)"


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list["subprocess.Popen[bytes]"]:
    """The processes the service starts, each in place of the supervisor a runner that runs one job."""
    found: list[subprocess.Popen[bytes]] = []

    def spawn(*args: object, **kwargs: object) -> "subprocess.Popen[bytes]":
        found.append(subprocess.Popen(*args, **kwargs))  # type: ignore[call-overload]
        return found[-1]

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "installed", lambda: True)
    monkeypatch.setattr(service, "_command", lambda mode: [sys.executable, "-c", RUNNER])
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    return found


def _given(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, environ: dict[str, str]) -> dict[str, str]:
    """The variables a caller with these gives the service, which leaves the caller's own as they are."""
    found: list[dict[str, str]] = []

    def spawn(_command: list[str], **kwargs: dict[str, str]) -> SimpleNamespace:
        found.append(kwargs["env"])
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(service, "installed", lambda: True)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    before = dict(environ)
    assert service.ensure_running(environ) is True
    assert environ == before
    return found[0]


@pytest.mark.feature("scheduler-carries-no-agent")
def test_a_job_of_a_scheduler_an_agent_started_sees_nothing_of_that_agent(
    started: list["subprocess.Popen[bytes]"], tmp_path: Path
) -> None:
    assert service.ensure_running({**BASE, **dict.fromkeys(AGENT, "one agent")}) is True
    assert started[0].wait(timeout=30) == 0
    seen = set(json.loads((tmp_path / "scheduler.log").read_text()))
    assert seen & AGENT == set()
    assert set(BASE) <= seen


@pytest.mark.feature("scheduler-carries-no-agent")
@pytest.mark.parametrize(
    "needed",
    [
        dict.fromkeys(runtime_env.STORE_NAMES - {"AGENTIHOOKS_STATE_BACKEND", "AGENTIHOOKS_STATE_BUS_BUCKETS"}, "set"),
        {
            "AGENTIHOOKS_STATE_BACKEND": "bus",
            "AGENTIHOOKS_STATE_BUS_BUCKETS": "names",
            "AGENTIHOOKS_SCHEDULER_STATE_BACKEND": "bus",
            "AGENTIHOOKS_SWARM_OLD_VOLUME": "/old",
            "AGENTIHOOKS_SWARM_KEY_PREFIX": "scratch",
            "REDIS_KEY_PREFIX": "scratch",
        },
        dict.fromkeys(proof_own_ledger.NAMES | {"LEDGER_CA_FILE", "LEDGER_CA_PEM"}, "set"),
        dict.fromkeys([*access_env.NAMES, ledger_link.TLS_CERT_ENV, ledger_link.TLS_KEY_ENV], "made up"),
        {
            "AGENTIHOOKS_HIVE_ID": "hive-one",
            "AGENTIHOOKS_HIVE_NAME": "one",
            "AGENTIHOOKS_HIVE_URL": "https://hive.invalid",
            "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "made up",
            "AGENTIHOOKS_HIVE_WRITE_BOTH": "names",
            "AGENTIHOOKS_HIVE_WRITE_LEAD": "nats",
            "SWARM_HIVE_ID": "hive-one",
            "AGENTIHOOKS_CONTROLLER_CREDENTIAL": "made up",
        },
        {
            "USER": "op",
            "SHELL": "/bin/zsh",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "SSH_AUTH_SOCK": "/run/user/1000/agent",
            "HERDR_SOCKET_PATH": "/run/herdr.sock",
            "AGENTIHOOKS_HOME": "/home/op/.agentihooks",
            "WORKTREE_ROOT": "/worktrees",
            "SSL_CERT_FILE": "/etc/ca.pem",
            "OPENBAO_URL": "https://bao.invalid",
            "OPENBAO_TOKEN": "made up",
            "GITHUB_TOKEN": "made up",
        },
    ],
    ids=["store", "keys", "ledger", "ledger login", "hive", "logins and paths"],
)
def test_the_jobs_keep_the_logins_paths_and_swarm_settings_they_need(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, needed: dict[str, str]
) -> None:
    environ = {**needed, **BASE}
    assert _given(monkeypatch, tmp_path, environ) == environ


@pytest.mark.feature("scheduler-carries-no-agent")
@pytest.mark.parametrize(
    ("swarm", "scoped", "kept"),
    [(PROOF, "", True), ("one", "1", True), ("one", "", False)],
    ids=["a proof", "a scoped bus", "any other"],
)
def test_the_swarm_reaches_the_service_only_where_it_names_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, swarm: str, scoped: str, kept: bool
) -> None:
    bus = {"AGENTIHOOKS_STATE_BACKEND": "bus", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://one:4222"}
    environ = {**BASE, **bus, "AGENTIHOOKS_SWARM": swarm, "AGENTIHOOKS_BUS_SCOPED": scoped}
    given = _given(monkeypatch, tmp_path, environ)
    assert given == {name: value for name, value in environ.items() if kept or name != "AGENTIHOOKS_SWARM"}
    assert service.runtime_dir(given) == service.runtime_dir(environ)


@pytest.mark.feature("scheduler-carries-no-agent")
def test_a_store_setting_a_proof_left_empty_stays_empty(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://proof.invalid:4222"}
    proof = {**BASE, "AGENTIHOOKS_SWARM": PROOF, **store}
    environ = {**proof, **runtime_env.proof_store(proof)}
    given = _given(monkeypatch, tmp_path, environ)
    assert {name for name in runtime_env.STORE_NAMES if given.get(name) == ""} >= {"REDIS_URL", "AGENTIHOOKS_BUS_BIND"}
    assert given == environ
