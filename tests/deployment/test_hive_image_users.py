import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.feature_checks import hive_image_users
from scripts.swarm import fresh_proof, lab_start_check
from scripts.swarm_v2.runtime.base import HIVE_LANES
from tests.deployment import test_worker_hive as worker
from tests.test_port_owner import Listener, other_container

pytestmark = pytest.mark.unit

WORKER_LANES = "ci,dispatch,eng,expert,plan,review"
IMAGE_LOCAL = "/home/worker/.local"
WATCH = """#!/usr/bin/env bash
if [[ "$*" == "hive run" ]]; then
  printf '%s\\n' "$PWD" "$AGENTIHOOKS_HOME" "$NPM_CONFIG_PREFIX" "$PATH" "${HIVE_EXCLUDED-unset}" > "$SEEN"
  if [[ -n "${END_HOLD:-}" ]]; then
    pkill -P "$PPID" -f 'local_secret hold'
    exec sleep 30
  fi
fi
exec "$0-stub" "$@"
"""


def _start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, user: str, settings: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    own, run = tmp_path / "users" / user, worker.run_startup

    def as_user(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        own.mkdir(parents=True, exist_ok=True)
        tools, _, rest = env["PATH"].partition(":")
        (Path(tools) / "agentihooks").rename(Path(tools) / "agentihooks-stub")
        (Path(tools) / "agentihooks").write_text(WATCH)
        (Path(tools) / "agentihooks").chmod(0o755)
        fixed = {"AGENTIHOOKS_HOME", "HIVE_REPO_ROOT", "HIVE_RUNS", "HIVE_EXCLUDED", "KUBERNETES_SERVICE_HOST"}
        kept = {name: value for name, value in env.items() if name not in fixed}
        image = {"PATH": f"{tools}:{IMAGE_LOCAL}/bin:{rest}", "NPM_CONFIG_PREFIX": IMAGE_LOCAL}
        here = {"HOME": str(own), "PYTHONPATH": str(worker.ROOT), "SEEN": str(tmp_path / "seen")}
        return run({**kept, **image, **here, **settings})

    monkeypatch.setattr(worker, "run_startup", as_user)
    result, commands, _, _ = worker.startup(tmp_path, ssh=True)
    return result, commands.splitlines(), own


def _registered(lines: list[str]) -> list[str]:
    return [line for line in lines if not line.startswith("sshd ")]


@pytest.mark.feature("hive-image-master-user")
@pytest.mark.parametrize("settings", [{}, {"HIVE_RUNS": "workers"}], ids=["unset", "named"])
def test_a_start_as_the_worker_user_registers_what_it_always_did(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: dict[str, str]
) -> None:
    result, lines, own = _start(tmp_path, monkeypatch, user="worker", settings=settings)
    assert result.returncode == 0, result.stderr
    assert _registered(lines) == [f"hive join --wait {own}/.agentihooks/hive.env", *worker.RUN]
    folder, state, prefix, path, excluded = (tmp_path / "seen").read_text().splitlines()
    assert (folder, state) == (os.getcwd(), f"{own}/.agentihooks")
    assert (prefix, excluded) == (f"{own}/.local", "unset")
    assert path.split(":")[1] == f"{own}/.local/bin"
    assert "HIVE_EXCLUDED" not in (own / ".agentihooks/hive-container.env").read_text()


@pytest.mark.feature("hive-image-master-user")
@pytest.mark.parametrize("charted", [{}, {"HIVE_EXCLUDED": "master"}], ids=["plain", "with the workers' list"])
def test_a_start_as_the_master_user_takes_only_masters_and_slaves_and_works_from_its_own_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, charted: dict[str, str]
) -> None:
    result, lines, own = _start(tmp_path, monkeypatch, user="master", settings={"HIVE_RUNS": "masters", **charted})
    assert result.returncode == 0, result.stderr
    assert set(WORKER_LANES.split(",")) == HIVE_LANES
    *configured, started, capped, run = worker.RUN
    assert _registered(lines) == [
        f"hive join --wait {own}/.agentihooks/hive.env",
        *configured,
        started.replace("excluded=master ", f"excluded={WORKER_LANES} "),
        f"{capped} excluded={WORKER_LANES}",
        run,
    ]
    folder, state, prefix, path, excluded = (tmp_path / "seen").read_text().splitlines()
    assert (folder, state) == (str(own), f"{own}/.agentihooks")
    assert (prefix, excluded) == (f"{own}/.local", WORKER_LANES)
    assert path.split(":")[1] == f"{own}/.local/bin"
    assert f"HIVE_EXCLUDED={WORKER_LANES}\n" in (own / ".agentihooks/hive-container.env").read_text()
    config = f"{own}/.agentihooks/ssh/sshd_config"
    assert [line for line in lines if line.startswith("sshd ")] == [f"sshd -t -f {config}", f"sshd -D -e -f {config}"]
    assert f"SetEnv PATH=/opt/venv/bin:{own}/.local/bin:" in Path(config).read_text()
    assert "fixture member credential" in (own / ".agentihooks/hive.env").read_text()
    for other in ("home", "state"):
        assert not list((tmp_path / other).iterdir()), other


SERVERS = "local-servers.env"
NAMES = ["AGENTIHOOKS_LOCAL_SECRET", "AGENTIHOOKS_SERENA_ROUTER_PORT", "MCP_PORT"]


@pytest.mark.feature("local-servers-ask-for-a-secret")
@pytest.mark.parametrize(
    ("charted", "ports"),
    [({}, ["8645", "8644"]), ({"MCP_PORT": "9001", "AGENTIHOOKS_SERENA_ROUTER_PORT": "9002"}, ["9002", "9001"])],
    ids=["own", "charted"],
)
def test_a_start_as_the_master_user_keeps_the_ports_and_the_secret_of_its_servers_in_its_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, charted: dict[str, str], ports: list[str]
) -> None:
    result, _, own = _start(tmp_path, monkeypatch, user="master", settings={"HIVE_RUNS": "masters", **charted})
    assert result.returncode == 0, result.stderr
    kept = own / ".agentihooks" / SERVERS
    names, values = zip(*(line.split("=", 1) for line in kept.read_text().splitlines()), strict=True)
    assert list(names) == NAMES
    assert list(values[1:]) == ports
    assert len(values[0]) == 64
    assert kept.stat().st_mode & 0o777 == 0o600
    assert values[0] not in result.stdout + result.stderr
    assert f"{NAMES[0]}={values[0]}\n" in (own / ".agentihooks/hive-container.env").read_text(), "the start exports it"


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_the_next_start_as_the_master_user_keeps_the_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = tmp_path / "users/master/.agentihooks" / SERVERS
    kept.parent.mkdir(parents=True)
    earlier = "ab" * 32
    kept.write_text(f"{NAMES[0]}={earlier}\nMCP_PORT=1\n")
    result, _, _ = _start(tmp_path, monkeypatch, user="master", settings={"HIVE_RUNS": "masters"})
    assert result.returncode == 0, result.stderr
    assert kept.read_text() == f"{NAMES[0]}={earlier}\n{NAMES[1]}=8645\n{NAMES[2]}=8644\n"


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_a_start_as_the_worker_user_asks_for_no_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _, own = _start(tmp_path, monkeypatch, user="worker", settings={})
    assert result.returncode == 0, result.stderr
    assert not (own / ".agentihooks" / SERVERS).exists()
    assert NAMES[0] not in (own / ".agentihooks/hive-container.env").read_text()


def _beside(tmp_path: Path) -> str:
    """The search path of a start that sees the listeners of this machine and none of the processes that hold them."""
    tree, site = other_container(tmp_path / "other"), tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        f"from pathlib import Path\n\nfrom scripts import port_owner\n\nport_owner.PROC = Path({str(tree)!r})\n"
    )
    return f"{site}:{worker.ROOT}"


@pytest.mark.feature("own-servers-port-owner")
@pytest.mark.parametrize("name", ["MCP_PORT", "AGENTIHOOKS_SERENA_ROUTER_PORT", "HIVE_SSH_PORT"])
def test_a_start_as_the_master_user_stops_before_a_server_whose_port_is_held_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    taken = Listener()
    settings = {"HIVE_RUNS": "masters", "PYTHONPATH": _beside(tmp_path), name: str(taken.port)}
    result, lines, _ = _start(tmp_path, monkeypatch, user="master", settings=settings)
    assert taken.received() == b""
    assert result.returncode == 1, result.stderr
    assert f"worker-hive: port {taken.port} is held by user {os.getuid()} outside this container" in result.stderr
    assert not [line for line in lines if not line.startswith("sshd -t")], "neither sshd nor the hive came up"


@pytest.mark.feature("own-servers-port-owner")
def test_a_start_as_the_master_user_asks_for_its_own_ports_and_not_for_those_of_an_earlier_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = Listener()
    kept = tmp_path / "users/master/.agentihooks" / SERVERS
    kept.parent.mkdir(parents=True)
    kept.write_text(f"{NAMES[0]}={'ab' * 32}\nMCP_PORT={taken.port}\n")
    settings = {"HIVE_RUNS": "masters", "PYTHONPATH": _beside(tmp_path)}
    result, _, _ = _start(tmp_path, monkeypatch, user="master", settings=settings)
    assert taken.received() == b""
    assert result.returncode == 0, result.stderr


@pytest.mark.feature("own-servers-port-owner")
def test_a_masters_container_ends_when_the_hold_of_its_ports_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = {"HIVE_RUNS": "masters", "END_HOLD": "yes"}
    result, _, _ = _start(tmp_path, monkeypatch, user="master", settings=settings)
    assert (tmp_path / "seen").exists(), "the hive ran until then"
    assert result.returncode != 0, "a hive that outlives the hold would leave the ports to anyone"


@pytest.mark.feature("own-servers-port-owner")
def test_a_start_as_the_worker_user_asks_nobody_who_holds_a_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = Listener()
    held = dict.fromkeys(["MCP_PORT", "AGENTIHOOKS_SERENA_ROUTER_PORT", "HIVE_SSH_PORT"], str(taken.port))
    settings = {"PYTHONPATH": _beside(tmp_path), **held}
    result, lines, own = _start(tmp_path, monkeypatch, user="worker", settings=settings)
    assert taken.received() == b""
    assert result.returncode == 0, result.stderr
    assert _registered(lines) == [f"hive join --wait {own}/.agentihooks/hive.env", *worker.RUN]


@pytest.mark.feature("hive-image-master-user")
@pytest.mark.parametrize("runs", ["master", "both", "workers masters"])
def test_a_start_that_names_neither_workers_nor_masters_stops_before_it_does_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runs: str
) -> None:
    result, lines, own = _start(tmp_path, monkeypatch, user="master", settings={"HIVE_RUNS": runs})
    assert result.returncode == 1
    assert f"HIVE_RUNS is workers or masters, not '{runs}'" in result.stderr
    assert lines == []
    assert not list(own.iterdir())


@pytest.mark.feature("hive-image-master-user")
def test_the_live_check_passes_only_on_a_hive_image_with_the_master_user_that_runs_workers_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    check = fresh_proof.CHECKS["hive-image-master-user"]
    users = {"master": SimpleNamespace(pw_uid=10002, pw_gid=10002, pw_dir="/home/master")}
    own = SimpleNamespace(pw_dir=str(tmp_path))
    monkeypatch.setattr(hive_image_users, "START", tmp_path / "start.sh")
    accounts = SimpleNamespace(getpwnam=users.__getitem__, getpwuid=lambda _: own)
    monkeypatch.setattr(hive_image_users, "pwd", accounts)
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(lab_start_check.CannotTell, match="does not run the hive image"):
        check()
    shipped = (worker.ROOT / "deploy/worker/start.sh").read_text()
    (tmp_path / "start.sh").write_text(shipped)
    assert check() is True
    (tmp_path / "start.sh").write_text(shipped.replace("HIVE_RUNS:=workers", "HIVE_RUNS:=masters"))
    assert check() is False
    (tmp_path / "start.sh").write_text(shipped)
    monkeypatch.setenv("HOME", "/home/worker")
    assert check() is False
    monkeypatch.setenv("HOME", str(tmp_path))
    users["master"].pw_dir = "/home/worker"
    assert check() is False
    users.clear()
    assert check() is False
