import json
import os
import re
import signal
import ssl
import subprocess
import sys
import threading
import time
from contextlib import suppress
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from scripts.swarm_ledger import ledger_link
from tests.joined_server import JoinedServer
from tests.swarm_ledger import test_ledger_tls

pytestmark = pytest.mark.unit
cert = test_ledger_tls.cert
ROOT = Path(__file__).resolve().parents[2]
START = ROOT / "deploy/worker/start.sh"
TOKEN = "fixture-github-token-value"


JOINED = "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=fixture-ledger\nAGENTIHOOKS_HIVE_REDIS_URL=redis://joined\n"
REFRESHED = "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=fixture-ledger\nAGENTIHOOKS_HIVE_REDIS_URL=redis://refreshed\n"
OTHER = "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=fixture-old-ledger\nAGENTIHOOKS_HIVE_REDIS_URL=redis://old\n"
MOVED = "AGENTIHOOKS_HIVE_URL=https://tailnet.example:8770\n" + REFRESHED
SAVED = {"refreshed": REFRESHED, "rejoined": OTHER, "moved": MOVED}


def startup(
    tmp_path: Path,
    *,
    credential: str = "mounted",
    refuse: str = "",
    ssh: bool = False,
    sshd_dies: bool = False,
    bundle: bool = False,
    bundle_url: str = "",
) -> tuple[subprocess.CompletedProcess[str], str, Path, Path]:
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "commands"
    sshd = tools / "sshd"
    sshd.write_text(
        '#!/usr/bin/env bash\nprintf "sshd %s\\n" "$*" >> "$COMMAND_LOG"\n[[ "$1" != -D ]] || [[ "$SSHD_DIES" == yes ]] || exec sleep 5 >/dev/null 2>&1\n'
    )
    sshd.chmod(0o755)
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "authorized_keys").write_text("ssh-ed25519 fixture operator\n")
    (keys / "host_key").write_text("fixture host key\n")
    cli = tools / "agentihooks"
    cli.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'if [[ "$*" == "ledger writer serve" ]]; then\n'
        '  printf "%s|%s|%s\\\\n" "${AGENTIHOOKS_SWARM_DATABASE_URL:-}" "$AGENTIHOOKS_HIVE_REDIS_URL" "${MALLOC_ARENA_MAX:-}" >> "$AGENTIHOOKS_HOME/writer-calls"\n'
        '  if [[ "${WRITER_TEST_STATUS:-}" == active ]]; then\n'
        "    trap 'printf stopped > \"$AGENTIHOOKS_HOME/writer-stopped\"; exit 0' TERM INT\n"
        '    printf %s "$$" > "$AGENTIHOOKS_HOME/writer.pid"\n'
        "    for _ in {1..300}; do sleep 0.01; done\n"
        "    exit 8\n"
        "  fi\n"
        '  exit "${WRITER_TEST_STATUS:-0}"\nfi\n'
        'if [[ "$*" == "hive run" && "${WRITER_TEST_STATUS:-}" == active ]]; then\n'
        "  trap 'printf stopped > \"$AGENTIHOOKS_HOME/hive-stopped\"; exit 0' TERM INT\n"
        '  printf %s "$$" > "$AGENTIHOOKS_HOME/hive.pid"\n'
        "  for _ in {1..300}; do\n"
        '    if [[ "${WRITER_TEST_STOP:-}" == hive && -f "$AGENTIHOOKS_HOME/writer.pid" ]]; then exit 9; fi\n'
        "    sleep 0.01\n"
        "  done\n"
        "  exit 8\nfi\n"
        'if [[ "$*" == "hive run" && -n "${WRITER_TEST_STATUS:-}" ]]; then\n'
        "  for _ in {1..700}; do\n"
        '    if [[ -f "$AGENTIHOOKS_HOME/writer-calls" ]] && (( $(wc -l < "$AGENTIHOOKS_HOME/writer-calls") >= 2 )); then exit 9; fi\n'
        "    sleep 0.01\n"
        "  done\n"
        "  exit 8\nfi\n"
        'printf "%s\\n" "$*" >> "$COMMAND_LOG"\n'
        'if [[ "$*" == "bundle unlink" ]]; then rm -f "$AGENTIHOOKS_HOME/linked-bundle"; fi\n'
        'if [[ "$1" == init || "$*" == --query ]]; then\n'
        '  printf "%s|%s|%s|%s|%s" "${AGENTIHOOKS_PROFILE:+set}" "${AGENTIHOOKS_SWARM:+set}" '
        '"${CLAUDE_CONFIG_DIR:+set}" "${CODEX_HOME:+set}" "${COPILOT_HOME:+set}" '
        '> "$AGENTIHOOKS_HOME/session-env-at-${1#--}"\nfi\n'
        'if [[ "$1" == init ]]; then\n'
        '  [[ -f "$AGENTIHOOKS_HOME/state-at-init.json" || ! -f "$AGENTIHOOKS_HOME/state.json" ]] || '
        'cp "$AGENTIHOOKS_HOME/state.json" "$AGENTIHOOKS_HOME/state-at-init.json"\n'
        '  printf "hosted ledger CA\\n" > "$AGENTIHOOKS_HOME/ledger-ca.pem"\n'
        '  [[ "$*" != "init --bundle "* ]] || printf %s "$3" > "$AGENTIHOOKS_HOME/linked-bundle"\n'
        '  [[ "$*" != "init --bundle "* ]] || git -C "$3" rev-parse HEAD > "$AGENTIHOOKS_HOME/bundle-head-at-init"\n'
        '  [[ "$REFUSE" != init ]] || exit 7\n'
        '  [[ "$REFUSE" != bundle-init || "$*" != *" --bundle "* ]] || exit 7\n'
        '  printf %s "${AGENTIHOOKS_PROFILE:-}" > "$AGENTIHOOKS_HOME/profile-env-at-init"\nfi\n'
        'if [[ "$*" == --query ]]; then\n'
        '  [[ "$REFUSE" != query ]] || exit 6\n'
        '  printf "%s\\n" "${WORKER_QUERY_OUTPUT-default (global)}"\nfi\n'
        'if [[ "$1 ${2:-}" == "hive join" ]]; then\n'
        '  printf %s "${LEDGER_CA_PEM:+set}" > "$AGENTIHOOKS_HOME/hive-join-ca-pem"\n'
        '  [[ ! -f "$AGENTIHOOKS_HOME/ledger-ca.pem" ]] || cp "$AGENTIHOOKS_HOME/ledger-ca.pem" "$AGENTIHOOKS_HOME/hive-join-ca-file"\n'
        '  [[ "$REFUSE" != join ]] || exit 9\nfi\n'
        'if [[ "$*" == "deps ensure" ]]; then [[ "$REFUSE" != deps ]] || exit 4; fi\n'
        'if [[ "$*" == "hive run" ]]; then printf %s "${LEDGER_CA_PEM:+set}" > "$AGENTIHOOKS_HOME/hive-run-ca-pem"; fi\n'
        'if [[ "$*" == "hive run" && "${GH_TOKEN:-}" == "$GITHUB_PERSONAL_ACCESS_TOKEN" ]]; then\n'
        '  touch "$AGENTIHOOKS_HOME/gh-token-matches"\nfi\n'
    )
    cli.chmod(0o755)
    home = tmp_path / "state"
    home.mkdir()
    (tmp_path / "home").mkdir(exist_ok=True)
    member = tmp_path / "member"
    member.write_text(JOINED if credential in SAVED else "fixture member credential\n")
    if credential == "delivered":
        (home / "hive.env").write_text("fixture delivered hive env\n")
    if credential in SAVED:
        (home / "hive.env").write_text(SAVED[credential])
        (home / "hive.env").chmod(0o600)
        credential = "mounted"
    repo = tmp_path / "source"
    subprocess.run(["git", "init", "--initial-branch=dev", str(repo)], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "--allow-empty",
            "-m",
            "fixture",
        ],
        check=True,
        capture_output=True,
    )
    env = {
        **os.environ,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "GITHUB_PERSONAL_ACCESS_TOKEN": TOKEN,
        "GITHUB_TOKEN": TOKEN,
        "HIVE_BUNDLE_URL": str(repo) if bundle else bundle_url,
        "HIVE_BUNDLE_REF": os.environ.get("HIVE_BUNDLE_REF", "dev"),
        "AGENTIHOOKS_HOME": str(home),
        "SWARM_HIVE_ID": "worker-pod",
        "AGENTIHOOKS_HIVE_ID": "worker-member",
        "AGENTIHOOKS_DEPLOYMENT": "remote",
        "AGENTIHOOKS_HIVE_REDIS_URL": "redis://localhost:6379/15",
        "HIVE_REPO_ROOT": str(tmp_path / "repos"),
        "HIVE_REPOSITORIES": json.dumps([{"url": str(repo), "name": "checkout", "ref": "dev"}]),
        "HIVE_CREDENTIAL_FILE": str(member) if credential == "mounted" else "",
        "COMMAND_LOG": str(log),
        "REFUSE": refuse,
        "AH_CC_TOKEN_fixture": "fixture $token (value)",
        "AH_CC_TOKEN_quoted": "it's quoted",
        "AH_CC_TOKEN_escaped": "back\\\\slash",
        "SWARM_SECRET": "fixture tick secret",
        "LANGFUSE_PUBLIC_KEY": "fixture-langfuse-public",
        "LANGFUSE_SECRET_KEY": "fixture-langfuse-private",
        "LANGFUSE_HOST": "https://langfuse.example.test",
        "SSHD_DIES": "yes" if sshd_dies else "no",
    }
    if credential != "mounted":
        env["HIVE_DELIVERY_WAIT_S"] = "0"
    if ssh:
        env |= {
            "HIVE_SSHD": str(sshd),
            "HIVE_SSH_AUTHORIZED_KEYS_FILE": str(keys / "authorized_keys"),
            "HIVE_SSH_HOST_KEY_FILE": str(keys / "host_key"),
        }
    result = run_startup(env)
    return result, log.read_text() if log.exists() else "", home, tmp_path / "repos/checkout"


def run_startup(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    if env.get("WRITER_TEST_STATUS") != "active":
        return subprocess.run(["bash", str(START)], env=env, capture_output=True, text=True)
    home = Path(env["AGENTIHOOKS_HOME"])
    markers = [home / "writer.pid", home / "hive.pid"]
    process = subprocess.Popen(
        ["bash", str(START)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    )
    completed = False
    try:
        if env["WRITER_TEST_STOP"] == "term":
            for _ in range(1500):
                if all(marker.exists() for marker in markers) or process.poll() is not None:
                    break
                time.sleep(0.01)
            process.terminate()
        stdout, stderr = process.communicate(timeout=15)
        for marker in markers:
            with pytest.raises(ProcessLookupError):
                os.kill(int(marker.read_text()), 0)
        completed = True
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    finally:
        if not completed:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)


@pytest.mark.feature("ledger-writer-hosts")
@pytest.mark.parametrize("stop", ["hive", "term"])
def test_worker_stops_live_children_when_the_hive_ends_or_startup_is_terminated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    monkeypatch.setenv("WRITER_TEST_STATUS", "active")
    monkeypatch.setenv("WRITER_TEST_STOP", stop)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == (143 if stop == "term" else 9), result.stderr
    assert (home / "writer-stopped").read_text() == "stopped"
    if stop == "term":
        assert (home / "hive-stopped").read_text() == "stopped"


@pytest.mark.feature("ledger-writer-hosts")
@pytest.mark.parametrize("writer_status", ["0", "7"])
def test_worker_restarts_the_writer_with_the_database_env_and_stops_with_the_hive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer_status: str
) -> None:
    monkeypatch.setenv("WRITER_TEST_STATUS", writer_status)
    monkeypatch.setenv("MALLOC_ARENA_MAX", "13")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_DATABASE_URL", "postgresql://writer.example.test/swarm")
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 9, result.stderr
    assert (home / "writer-calls").read_text().splitlines() == [
        "postgresql://writer.example.test/swarm|redis://localhost:6379/15|2",
        "postgresql://writer.example.test/swarm|redis://localhost:6379/15|2",
    ]


def test_a_container_restart_clears_the_previous_readiness_marker(tmp_path, monkeypatch):
    marker = tmp_path / "ready"
    marker.touch()
    monkeypatch.setenv("HIVE_READY_FILE", str(marker))
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "hive run" in commands
    assert not marker.exists()


RUN = [
    "bundle unlink",
    "init --profile default --exact-profile",
    "--query",
    "herdr configure",
    "herdr check",
    "deps ensure",
    "hive set --wait --keep --reason the worker started worker-member ui=no ephemeral=yes draining=no excluded=master master-swarms= prefer=",
    "hive set --wait --reason the chart sets the agent cap worker-member max-agents=auto",
    "hive run",
]


def test_the_charted_placement_rank_is_registered_on_every_start(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_PREFER", "eng:1,ci:1,plan:1")
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (
        "hive set --wait --keep --reason the worker started worker-member ui=no ephemeral=yes draining=no excluded=master master-swarms= "
        "prefer=eng:1,ci:1,plan:1"
    ) in commands.splitlines()


@pytest.mark.feature("hive-chart-capabilities")
def test_the_charted_capabilities_are_registered_on_every_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HIVE_CAPABILITIES", "anton,gpu")
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (
        "hive set --wait --keep --reason the worker started worker-member ui=no ephemeral=yes draining=no excluded=master master-swarms= "
        "prefer= capabilities=anton,gpu"
    ) in commands.splitlines()


@pytest.mark.feature("hive-chart-capabilities")
def test_an_empty_charted_capability_list_clears_the_stored_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HIVE_CAPABILITIES", "")
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (
        "hive set --wait --keep --reason the worker started worker-member ui=no ephemeral=yes draining=no excluded=master master-swarms= "
        "prefer= capabilities="
    ) in commands.splitlines()


@pytest.mark.feature("hive-chart-capabilities")
def test_a_pod_from_a_chart_without_the_setting_keeps_the_stored_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HIVE_CAPABILITIES", raising=False)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not any("capabilities=" in line for line in commands.splitlines())


@pytest.mark.feature("hub-admission-pinned-hive")
@pytest.mark.parametrize("pinned", ["yes", "no"])
def test_the_charted_pin_is_registered_on_every_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: str
) -> None:
    monkeypatch.setenv("HIVE_PINNED", pinned)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (
        "hive set --wait --keep --reason the worker started worker-member ui=no ephemeral=yes draining=no excluded=master master-swarms= "
        f"prefer= pinned={pinned}"
    ) in commands.splitlines()


@pytest.mark.feature("hub-admission-pinned-hive")
def test_a_pod_from_a_chart_without_the_pin_setting_writes_no_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HIVE_PINNED", raising=False)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not any("pinned=" in line for line in commands.splitlines())


@pytest.mark.feature("hive-code-names")
def test_the_charted_release_is_registered_as_what_the_hive_was_made_under(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HIVE_NAME", "swarm-hive-002")
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (
        "hive set --wait --keep --reason the worker started worker-member ui=no ephemeral=yes draining=no excluded=master master-swarms= "
        "prefer= made-as=swarm-hive-002"
    ) in commands.splitlines()


@pytest.mark.feature("hive-start-keeps-drain")
@pytest.mark.parametrize(
    ("switch", "call"),
    [
        ("true", "hive set --wait --keep --started --reason the worker started worker-member ui=no ephemeral=yes "),
        ("false", "hive set --wait --keep --reason the worker started worker-member ui=no ephemeral=yes draining=no "),
    ],
)
def test_a_start_asks_for_no_plain_undrain_only_while_the_hive_names_its_pods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: str, call: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", switch)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    [started] = [line for line in commands.splitlines() if line.startswith("hive set --wait --keep")]
    assert started == f"{call}excluded=master master-swarms= prefer="


@pytest.mark.feature("worker-start-waits-to-register")
@pytest.mark.parametrize("switch", ["true", "false"])
def test_every_registry_write_of_a_start_is_told_to_wait_for_the_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", switch)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    written = [line for line in commands.splitlines() if line.startswith("hive set")]
    assert len(written) == 2
    assert [line for line in written if not line.startswith("hive set --wait ")] == []


def test_the_charted_agent_cap_replaces_the_stored_cap_on_every_start(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_MAX_AGENTS", "12")
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    lines = commands.splitlines()
    assert "hive set --wait --reason the chart sets the agent cap worker-member max-agents=12" in lines
    assert not any(line.startswith("hive set --wait --keep") and "max-agents" in line for line in lines)


def test_mounted_member_clones_repo_and_configures_before_run(tmp_path):
    result, commands, home, repo = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert commands.splitlines() == [f"hive join --wait {home / 'hive.env'}", *RUN]
    assert (repo / ".git").is_dir()
    assert (home / "hive.env").stat().st_mode & 0o777 == 0o600
    assert "fixture member credential" not in result.stdout + result.stderr
    container_env = home / "hive-container.env"
    assert container_env.stat().st_mode & 0o777 == 0o600
    assert "AGENTIHOOKS_HIVE_ID=worker-member\n" in container_env.read_text()
    assert "COMMAND_LOG=" not in container_env.read_text()
    sourced = subprocess.run(
        ["bash", "-c", 'set -a; . "$1"; printf %s "$AH_CC_TOKEN_fixture"', "_", str(container_env)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert sourced.stdout == "fixture $token (value)"
    assert "AH_CC_TOKEN_quoted" not in container_env.read_text()
    assert "AH_CC_TOKEN_quoted holds a quote or backslash" in result.stderr
    assert "AH_CC_TOKEN_escaped=" not in container_env.read_text()
    assert "SWARM_SECRET=" not in container_env.read_text()


def test_the_mounted_invite_is_joined_before_worker_configuration(tmp_path):
    result, commands, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    joined = f"hive join --wait {home / 'hive.env'}"
    assert joined in commands.splitlines()
    assert commands.index(joined) < commands.index("hive set") < commands.index("hive run")


def test_a_refused_invite_never_runs_the_worker(tmp_path):
    result, commands, _, _ = startup(tmp_path, refuse="join")
    assert result.returncode != 0
    assert "hive set" not in commands
    assert "hive run" not in commands


def test_the_container_env_carries_the_langfuse_settings_to_sshd_sessions(tmp_path):
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    sourced = subprocess.run(
        [
            "env",
            "-i",
            "bash",
            "-c",
            'set -a; . "$1"; printf "%s|%s|%s" "$LANGFUSE_PUBLIC_KEY" "$LANGFUSE_SECRET_KEY" "$LANGFUSE_HOST"',
            "_",
            str(home / "hive-container.env"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert sourced.stdout == "fixture-langfuse-public|fixture-langfuse-private|https://langfuse.example.test"


@pytest.mark.feature("landing-grade-service-address")
def test_ssh_commands_load_the_scheduler_address_without_changing_the_push_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotenv import dotenv_values

    scheduler = "https://scheduler.example.test:9108"
    remote = "https://remote.example.test:8790/owner/repository.git"
    monkeypatch.setenv("CI_LAB_URL", scheduler)
    monkeypatch.setenv("AGENTIHOOKS_LAB_REMOTE", remote)
    monkeypatch.setenv("CI_LAB_URL_OTHER", "https://unrelated.example.test")
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    saved = dotenv_values(home / "hive-container.env")
    assert saved.get("CI_LAB_URL") == scheduler
    assert saved.get("AGENTIHOOKS_LAB_REMOTE") == remote
    assert "CI_LAB_URL_OTHER" not in saved
    loaded = subprocess.run(
        [
            sys.executable,
            "-c",
            "import hooks.config; import os, sys; "
            "assert os.environ.get('CI_LAB_URL') == sys.argv[1]; "
            "assert os.environ.get('AGENTIHOOKS_LAB_REMOTE') == sys.argv[2]",
            scheduler,
            remote,
        ],
        env={
            "HOME": str(tmp_path / "home"),
            "AGENTIHOOKS_HOME": str(home),
            "PATH": os.defpath,
            "PYTHONPATH": str(ROOT),
        },
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert loaded.returncode == 0, loaded.stderr


@pytest.mark.feature("brain-settings-handed-on")
def test_the_container_env_carries_brain_clients_to_sshd_sessions(tmp_path, monkeypatch):
    from dotenv import dotenv_values

    brain = {
        "BRAIN_URL": "http://brain.example.test:8080",
        "BRAIN_ENABLED": "true",
        "KB_ROUTER_TOKEN": "fixture-brain-client",
        "SWARM_BRAIN_MCP_KEY": "fixture-brain-mcp",
    }
    monkeypatch.setenv("AMYGDALA_ENABLED", "true")
    for name, value in brain.items():
        monkeypatch.setenv(name, value)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    saved = dotenv_values(home / "hive-container.env")
    assert {name: saved.get(name) for name in brain} == brain
    assert "AMYGDALA_ENABLED" not in saved


@pytest.mark.feature("brain-settings-handed-on")
def test_a_shared_server_started_later_finds_the_brain_address_and_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotenv import dotenv_values

    needed = {name: f"fixture-{name.lower()}" for name in ("BRAIN_MCP_URL", "MCP_PROXY_API_KEY")}
    for name, value in needed.items():
        monkeypatch.setenv(name, value)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    saved = dotenv_values(home / "hive-container.env")
    assert {name: saved.get(name) for name in needed} == needed


@pytest.mark.feature("master-login-one-store")
@pytest.mark.parametrize("cluster", [True, False])
def test_the_start_script_tells_the_sessions_of_a_cluster_pod_that_they_run_in_one(tmp_path, monkeypatch, cluster):
    from dotenv import dotenv_values

    if cluster:
        monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.43.0.1")
    else:
        monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    saved = dotenv_values(home / "hive-container.env")
    assert saved.get("AGENTIHOOKS_HIVE_CLUSTER_POD") == ("true" if cluster else None)
    assert "KUBERNETES_SERVICE_HOST" not in saved


@pytest.mark.feature("hive-container-env-mcp-keys")
def test_the_container_env_carries_mcp_gateway_keys_to_sshd_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotenv import dotenv_values

    keys = {"MCP_KEY_GATEWAY": "fixture-gateway", "MCP_KEY_GATEWAY_MASTER": "fixture-gateway-master"}
    for name, value in keys.items():
        monkeypatch.setenv(name, value)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    saved = dotenv_values(home / "hive-container.env")
    assert {name: saved.get(name) for name in keys} == keys


def test_a_delivered_hive_env_runs_without_waiting(tmp_path):
    result, commands, home, _ = startup(tmp_path, credential="delivered")
    assert result.returncode == 0, result.stderr
    assert commands.splitlines() == [f"hive join --wait {home / 'hive.env'}", *RUN]
    assert (home / "hive.env").read_text() == "fixture delivered hive env\n"


def test_a_restart_keeps_the_refreshed_credential_of_the_same_member(tmp_path):
    result, _, home, _ = startup(tmp_path, credential="refreshed")

    assert result.returncode == 0, result.stderr
    assert (home / "hive.env").read_text() == REFRESHED


def test_a_new_join_replaces_the_saved_credential_of_another_member(tmp_path):
    result, _, home, _ = startup(tmp_path, credential="rejoined")

    assert result.returncode == 0, result.stderr
    assert (home / "hive.env").read_text() == JOINED
    assert (home / "hive.env").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("credential", "hive_url", "saved"),
    [
        ("moved", "https://anton.example:8770", MOVED.replace("tailnet.example", "anton.example")),
        ("moved", "", MOVED),
        (
            "refreshed",
            "https://anton.example:8770/?a=1&b=2",
            "AGENTIHOOKS_HIVE_URL=https://anton.example:8770/?a=1&b=2\n" + REFRESHED,
        ),
    ],
)
def test_the_charted_hive_url_replaces_the_endpoint_in_the_saved_credential(
    tmp_path, monkeypatch, credential, hive_url, saved
):
    monkeypatch.delenv("AGENTIHOOKS_HIVE_URL", raising=False)
    if hive_url:
        monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", hive_url)
    result, _, home, _ = startup(tmp_path, credential=credential)

    assert result.returncode == 0, result.stderr
    assert (home / "hive.env").read_text() == saved
    assert (home / "hive.env").stat().st_mode & 0o777 == 0o600


def test_no_delivered_credential_by_the_deadline_never_runs_the_worker(tmp_path):
    result, commands, _, _ = startup(tmp_path, credential="none")
    assert result.returncode == 1
    assert commands == ""
    assert result.stderr.splitlines()[-1] == (
        "worker-hive: no member credential was delivered within 0s; run agentihooks hive add from the UI hive"
    )


def test_ssh_serves_the_mounted_keys_before_waiting_for_a_delivered_credential(tmp_path):
    result, commands, home, _ = startup(tmp_path, credential="none", ssh=True)
    assert result.returncode == 1
    state = home / "ssh"
    assert commands.splitlines() == [f"sshd -t -f {state}/sshd_config", f"sshd -D -e -f {state}/sshd_config"]


def test_ssh_checks_its_config_then_serves_the_mounted_keys_before_init(tmp_path: Path) -> None:
    result, commands, home, _ = startup(tmp_path, ssh=True)
    assert result.returncode == 0, result.stderr
    state = home / "ssh"
    config = (state / "sshd_config").read_text()
    assert commands.splitlines()[0:5] == [
        f"sshd -t -f {state}/sshd_config",
        f"sshd -D -e -f {state}/sshd_config",
        f"hive join --wait {home / 'hive.env'}",
        "bundle unlink",
        "init --profile default --exact-profile",
    ]
    assert (state / "host_key").stat().st_mode & 0o777 == 0o600
    assert f"AuthorizedKeysFile {tmp_path}/keys/authorized_keys\n" in config
    assert "Port 2222\n" in config
    assert "AllowTcpForwarding no\n" in config
    assert "PasswordAuthentication no\n" in config


@pytest.mark.feature("hive-worker-runs-its-image-release")
def test_ssh_sessions_resolve_the_image_release_cli_before_the_persistent_home(tmp_path: Path) -> None:
    result, _, home, _ = startup(tmp_path, ssh=True)
    assert result.returncode == 0, result.stderr
    config = (home / "ssh" / "sshd_config").read_text()
    path = next(word for word in config.split() if word.startswith("PATH="))
    folders = path.removeprefix("PATH=").split(":")
    assert folders[:2] == ["/opt/venv/bin", f"{tmp_path / 'home'}/.local/bin"]


def test_an_sshd_that_dies_at_start_never_runs_the_worker(tmp_path: Path) -> None:
    result, commands, _, _ = startup(tmp_path, ssh=True, sshd_dies=True)
    assert result.returncode != 0
    assert not any(line.startswith("init") for line in commands.splitlines())


@pytest.mark.feature("hive-worker-profile-chain")
@pytest.mark.parametrize("profile", ["coding,memory", "custom"])
@pytest.mark.parametrize(("bundle", "refuse"), [(False, ""), (True, ""), (True, "bundle-init")])
def test_the_hive_environment_profile_is_installed_and_verified_before_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str, bundle: bool, refuse: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", profile)
    for variable in ("AGENTIHOOKS_SWARM", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME"):
        monkeypatch.setenv(variable, str(tmp_path / variable))
    names = profile.split(",")
    installed = f"chain: [{', '.join(names)}]" if len(names) > 1 else profile
    monkeypatch.setenv("WORKER_QUERY_OUTPUT", f"{installed} (global)\ncodex: {installed} (global)")
    result, commands, home, _ = startup(tmp_path, bundle=bundle, refuse=refuse)
    assert result.returncode == 0, result.stderr
    lines = commands.splitlines()
    installs = [line for line in lines if line.startswith("init")]
    assert len(installs) == (2 if refuse else 1)
    assert all(line.endswith(f"--profile {profile} --exact-profile") for line in installs)
    assert (home / "profile-env-at-init").read_text() == ""
    assert (home / "session-env-at-init").read_text() == "||||"
    assert (home / "session-env-at-query").read_text() == "||||"
    assert lines.index(installs[-1]) < lines.index("--query") < lines.index("herdr configure")
    assert commands.endswith("hive run\n")


@pytest.mark.feature("hive-worker-profile-chain")
@pytest.mark.parametrize("reported", ["default (global)", "chain: [memory, coding] (global)", "not installed", ""])
def test_a_mismatched_installed_profile_refuses_hive_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reported: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "coding,memory")
    monkeypatch.setenv("WORKER_QUERY_OUTPUT", reported)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode != 0
    assert "installed profile" in result.stderr
    assert "--query" in commands.splitlines()
    assert "herdr configure" not in commands
    assert "hive set" not in commands
    assert "hive run" not in commands


@pytest.mark.feature("hive-worker-profile-chain")
def test_a_failed_profile_query_refuses_hive_start(tmp_path: Path) -> None:
    result, commands, _, _ = startup(tmp_path, refuse="query")
    assert result.returncode == 6
    assert commands.splitlines()[-1] == "--query"
    assert "herdr configure" not in commands
    assert "hive run" not in commands


@pytest.mark.feature("hive-worker-profile-chain")
@pytest.mark.parametrize("profile", [None, ""])
@pytest.mark.parametrize("bundle", [False, True])
def test_an_absent_or_empty_hive_profile_installs_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str | None, bundle: bool
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_PROFILE", raising=False)
    if profile is not None:
        monkeypatch.setenv("AGENTIHOOKS_PROFILE", profile)
    result, commands, _, _ = startup(tmp_path, bundle=bundle)
    assert result.returncode == 0, result.stderr
    lines = commands.splitlines()
    installs = [line for line in lines if line.startswith("init")]
    assert len(installs) == 1
    assert installs[0].endswith("--profile default --exact-profile")
    assert lines.index(installs[0]) < lines.index("--query") < lines.index("herdr configure")
    assert lines[-1] == "hive run"


@pytest.mark.feature("hive-worker-profile-chain")
@pytest.mark.parametrize("profile", ["missing-profile", "coding,", ",coding", "coding,,memory", "   "])
def test_an_invalid_hive_profile_refuses_install_and_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", profile)
    result, commands, _, _ = startup(tmp_path, refuse="init")
    assert result.returncode == 7
    assert commands.splitlines()[-1] == f"init --profile {profile} --exact-profile"
    assert "--query" not in commands.splitlines()
    assert "herdr configure" not in commands
    assert "hive set" not in commands
    assert "hive run" not in commands


@pytest.mark.feature("hive-worker-profile-chain")
@pytest.mark.parametrize(
    "reported",
    [
        "chain: [coding, memory] (global)\ncodex: default (global)",
        "chain: [coding, memory] (global)\ncopilot: chain: [memory, coding] (global)",
        "chain: [coding, memory] (global)\ncodex:",
        "chain: [coding, memory] (global)\ncodex: not installed",
        "chain: [coding, memory] (global)\ncodex: chain: [coding, memory] (local)",
        "chain: [coding, memory] (global)\nunknown: chain: [coding, memory] (global)",
        "chain: [coding, memory] (global) trailing",
        "chain: [coding,, memory] (global)",
        "settings: custom",
        "coding,memory (global)",
    ],
)
def test_every_reported_target_must_have_a_matching_global_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reported: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "coding,memory")
    monkeypatch.setenv("WORKER_QUERY_OUTPUT", reported)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode != 0
    assert "installed profile" in result.stderr
    assert "--query" in commands.splitlines()
    assert "herdr configure" not in commands
    assert "hive set" not in commands
    assert "hive run" not in commands


@pytest.mark.feature("hive-worker-profile-chain")
@pytest.mark.parametrize("settings", [False, True])
def test_matching_target_queries_allow_whitespace_between_chain_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: bool
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "coding,memory")
    records = [
        "claude: chain: [ coding ,memory ] (global)",
        "codex: chain: [coding, memory] (global)",
        "copilot: chain: [coding,memory] (global)",
    ]
    if settings:
        records += ["settings: custom", "codex: settings: custom", "copilot: settings: custom"]
    monkeypatch.setenv("WORKER_QUERY_OUTPUT", "\n".join(records))
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert commands.splitlines().index("--query") < commands.splitlines().index("herdr configure")
    assert commands.endswith("hive run\n")


def test_failed_profile_init_never_runs_the_worker(tmp_path: Path) -> None:
    result, commands, _, _ = startup(tmp_path, refuse="init")
    assert result.returncode == 7
    assert commands.splitlines()[-1] == "init --profile default --exact-profile"


def test_failed_init_with_the_bundle_runs_again_on_the_package_roles(tmp_path: Path) -> None:
    result, commands, home, repo = startup(tmp_path, refuse="bundle-init", bundle=True)
    assert result.returncode == 0, result.stderr
    assert (
        "worker-hive: agentihooks init with the bundle failed; init runs on the package roles alone\n" in result.stderr
    )
    assert commands.splitlines()[0:8] == [
        f"hive join --wait {home / 'hive.env'}",
        f"init --bundle {repo.parent / 'agentihooks-bundle'} --profile default --exact-profile",
        "bundle unlink",
        "init --profile default --exact-profile",
        "--query",
        "herdr configure",
        "herdr check",
        "deps ensure",
    ]
    assert not (home / "linked-bundle").exists()
    assert commands.endswith("hive run\n")


def test_failed_init_with_the_bundle_and_on_the_package_roles_never_runs_the_worker(tmp_path: Path) -> None:
    result, commands, _, _ = startup(tmp_path, refuse="init", bundle=True)
    assert result.returncode == 7
    assert commands.splitlines()[-1] == "init --profile default --exact-profile"
    assert "hive set" not in commands


def test_bundle_is_cloned_beside_the_repos_and_linked_by_init(tmp_path: Path) -> None:
    result, commands, _, repo = startup(tmp_path, bundle=True)
    assert result.returncode == 0, result.stderr
    bundle = repo.parent / "agentihooks-bundle"
    assert (bundle / ".git").is_dir()
    branch = subprocess.run(["git", "-C", str(bundle), "branch", "--show-current"], capture_output=True, text=True)
    assert branch.stdout == "dev\n"
    assert commands.splitlines()[1:6] == [
        f"init --bundle {bundle} --profile default --exact-profile",
        "--query",
        "herdr configure",
        "herdr check",
        "deps ensure",
    ]
    assert (repo.parent.parent / "state/linked-bundle").read_text() == str(bundle)
    assert commands.endswith("hive run\n")


def head(repo):
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout


def commit(repo, message):
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "--allow-empty",
            "-m",
            message,
        ],
        check=True,
        capture_output=True,
    )
    return head(repo)


def kept_bundle(tmp_path, ref="dev"):
    origin = tmp_path / "bundle-origin"
    subprocess.run(["git", "init", f"--initial-branch={ref}", str(origin)], check=True, capture_output=True)
    commit(origin, "old doctrine")
    kept = tmp_path / "repos/agentihooks-bundle"
    subprocess.run(["git", "clone", "--branch", ref, str(origin), str(kept)], check=True, capture_output=True)
    return origin, kept


def test_a_kept_bundle_clone_is_fast_forwarded_to_its_origin_ref_before_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin, kept = kept_bundle(tmp_path, ref="release")
    new = commit(origin, "new doctrine")
    monkeypatch.setenv("HIVE_BUNDLE_REF", "release")
    result, commands, home, _ = startup(tmp_path, bundle_url=str(origin))
    assert result.returncode == 0, result.stderr
    assert (home / "bundle-head-at-init").read_text() == new
    assert head(kept) == new
    assert commands.splitlines()[1:6] == [
        f"init --bundle {kept} --profile default --exact-profile",
        "--query",
        "herdr configure",
        "herdr check",
        "deps ensure",
    ]


def test_a_kept_bundle_clone_that_cannot_fast_forward_is_logged_and_kept(tmp_path: Path) -> None:
    origin, kept = kept_bundle(tmp_path)
    commit(origin, "new doctrine")
    local = commit(kept, "local only")
    result, commands, home, _ = startup(tmp_path, bundle_url=str(origin))
    assert result.returncode == 0, result.stderr
    assert "worker-hive: bundle fast forward failed; init runs on the kept clone\n" in result.stderr
    assert (home / "bundle-head-at-init").read_text() == local
    assert head(kept) == local
    assert commands.splitlines()[1:6] == [
        f"init --bundle {kept} --profile default --exact-profile",
        "--query",
        "herdr configure",
        "herdr check",
        "deps ensure",
    ]


INSTALL_ENV_TARGET = re.compile(
    r"(?m)^(?![ \t]*(?:#|echo|printf)\b)[^\n]*\b(?:scripts\.hive\.linked_profiles|agentihooks[ \t]+init|scripts\.install)\b[^\n]*$"
)


@pytest.mark.feature("hive-worker-start-install-env-scrub")
def test_every_global_install_path_runs_through_install_env_defined_first() -> None:
    text = START.read_text()
    matches = list(INSTALL_ENV_TARGET.finditer(text))
    assert matches
    defined_at = text.index("install_env=(")
    for match in matches:
        assert match.start() > defined_at, match.group(0)
        assert '"${install_env[@]}"' in match.group(0), match.group(0)


def _install_env_words() -> list[str]:
    text = START.read_text()
    start = text.index("install_env=(")
    end = text.index(")", start) + 1
    assignment = text[start:end]
    script = f'{assignment}\nprintf "%s\\0" "${{install_env[@]}}"\n'
    result = subprocess.run(["bash", "-c", script], capture_output=True, check=True)
    return result.stdout.decode().split("\0")[:-1]


@pytest.mark.feature("hive-worker-start-install-env-scrub")
def test_install_env_keeps_the_rendered_home_guard_passing_with_a_profile_carrying_environment(
    tmp_path: Path,
) -> None:
    home = tmp_path / "agentihooks-home"
    home.mkdir()
    (home / "hive-container.env").write_text("AGENTIHOOKS_PROFILE=probe-profile\nAGENTIHOOKS_SWARM=probe-swarm\n")
    env = dict(os.environ)
    env["AGENTIHOOKS_PROFILE"] = "probe-profile"
    env["AGENTIHOOKS_SWARM"] = "probe-swarm"
    command = [
        *_install_env_words(),
        f"AGENTIHOOKS_HOME={home}",
        sys.executable,
        "-c",
        "import scripts.install as i; i._refuse_inside_rendered_home()",
    ]
    result = subprocess.run(command, env=env, cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_linked_profiles_are_cloned_and_registered_before_init(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origin = tmp_path / "linked-origin"
    origin.mkdir()
    subprocess.run(["git", "init", "--initial-branch=dev", str(origin)], check=True, capture_output=True)
    profile = origin / "profiles" / "memory"
    profile.mkdir(parents=True)
    (profile / "profile.yml").write_text("name: memory\n")
    subprocess.run(["git", "-C", str(origin), "add", "profiles/memory/profile.yml"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(origin),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-m",
            "fixture",
        ],
        check=True,
        capture_output=True,
    )
    monkeypatch.setenv(
        "HIVE_LINKED_PROFILES",
        json.dumps([{"name": "memory", "url": str(origin), "ref": "dev", "path": "profiles/memory"}]),
    )
    worker = tmp_path / "worker"
    worker.mkdir()
    result, commands, home, _ = startup(worker)
    assert result.returncode == 0, result.stderr
    cloned = next((worker / "repos/.linked-profiles/memory").glob("*/profiles/memory"))
    assert (cloned / "profile.yml").read_text() == "name: memory\n"
    registered = json.loads((home / "state-at-init.json").read_text())["linked_profiles"]
    assert [(entry["name"], Path(entry["path"]).resolve()) for entry in registered] == [("memory", cloned.resolve())]
    assert "init --profile default --exact-profile" in commands.splitlines()
    assert "HIVE_LINKED_PROFILES=" in (home / "hive-container.env").read_text()


def test_a_failed_linked_profile_clone_refuses_hive_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "HIVE_LINKED_PROFILES",
        json.dumps([{"name": "memory", "url": str(tmp_path / "absent"), "ref": "dev", "path": "."}]),
    )
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode != 0
    assert not any(line.startswith("init") for line in commands.splitlines())
    assert "hive run" not in commands.splitlines()


def test_github_token_reaches_git_by_reference_and_is_never_written(tmp_path):
    result, _, home, repo = startup(tmp_path, bundle=True)
    assert result.returncode == 0, result.stderr
    config = (tmp_path / "home/.gitconfig").read_text()
    assert "scripts.github_app_cli credential" in config
    assert (home / "gh-token-matches").exists()
    assert "GH_TOKEN" not in (home / "hive-container.env").read_text()
    written = [path for root in (tmp_path / "home", home, repo.parent) for path in root.rglob("*") if path.is_file()]
    assert not [path for path in written if TOKEN.encode() in path.read_bytes()]
    assert TOKEN not in result.stdout + result.stderr
    fill = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        env={**os.environ, "HOME": str(tmp_path / "home"), "HIVE_GITHUB_AUTH_MODE": "token", "GITHUB_TOKEN": TOKEN},
        capture_output=True,
        text=True,
    )
    assert fill.returncode == 0, fill.stderr
    assert f"username=x-access-token\npassword={TOKEN}\n" in fill.stdout


def test_failed_deps_ensure_still_runs_the_hive(tmp_path):
    result, commands, _, _ = startup(tmp_path, bundle=True, refuse="deps")
    assert result.returncode == 0, result.stderr
    assert "worker-hive: agentihooks deps ensure failed" in result.stderr
    assert commands.endswith("hive run\n")


@pytest.mark.feature("gws-hive-signed-in")
@pytest.mark.parametrize("declared", ["", "gws"])
def test_a_start_writes_no_shared_gws_sign_in_and_deletes_an_earlier_one_where_masters_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: str
) -> None:
    monkeypatch.setenv("HIVE_MASTER_SERVICES", declared)
    monkeypatch.setenv("OPENBAO_URL", "https://bao.example.test")
    shared = tmp_path / "home" / ".config" / "gws"
    shared.mkdir(parents=True)
    names = [".encryption_key", "client_secret.json", "credentials.enc", "sa_token_cache.json", "token_cache.json"]
    for name in names:
        (shared / name).write_text("fixture")
    result, commands, home, _ = startup(tmp_path, bundle=True)
    assert result.returncode == 0, result.stderr
    assert not any(line.startswith("gws") for line in commands.splitlines())
    assert sorted(path.name for path in shared.iterdir()) == ([] if declared else names)
    assert not (home / "master-services" / "pending").exists()
    assert commands.endswith("hive run\n")


@pytest.mark.feature("hive-master-services-restored")
def test_a_start_with_missing_master_inputs_names_them_and_still_runs_the_hive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HIVE_MASTER_SERVICES", "openbao claude-login")
    monkeypatch.setenv("OPENBAO_URL", "https://bao.example.test")
    monkeypatch.delenv("OPENBAO_TOKEN", raising=False)
    result, commands, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "openbao: OPENBAO_TOKEN is missing\n" in result.stderr
    assert "claude-login: OPENBAO_TOKEN is missing\n" in result.stderr
    assert "bao.example.test" not in result.stderr
    assert commands.splitlines()[1:] == RUN
    assert (home / "master-services" / "pending").is_file()


@pytest.mark.feature("hive-master-services-restored")
def test_a_start_restores_the_declared_openbao_access_without_printing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotenv import dotenv_values

    class Lookup(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            accepted = self.path == "/v1/auth/token/lookup-self" and self.headers["X-Vault-Token"] == "fixture-bao"
            self.send_response(200 if accepted else 403)
            self.end_headers()

    server = JoinedServer(("127.0.0.1", 0), Lookup)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("HIVE_MASTER_SERVICES", "openbao")
    monkeypatch.setenv("OPENBAO_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("OPENBAO_TOKEN", "fixture-bao")
    try:
        result, _, home, _ = startup(tmp_path)
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode == 0, result.stderr
    access = home / "master-services" / "access.env"
    assert dotenv_values(access)["OPENBAO_TOKEN"] == "fixture-bao"
    assert access.stat().st_mode & 0o777 == 0o600
    assert not (home / "master-services" / "pending").exists()
    assert "OPENBAO_TOKEN" not in (home / "hive-container.env").read_text()
    assert "fixture-bao" not in result.stdout + result.stderr


@pytest.mark.feature("hive-master-services-restored")
def test_a_start_that_declares_no_master_service_needs_no_master_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HIVE_MASTER_SERVICES", "OPENBAO_URL", "OPENBAO_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    result, commands, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "OPENBAO" not in result.stderr
    assert commands.splitlines()[1:] == RUN
    assert not (home / "master-services").exists()


def test_a_failed_bundle_clone_is_logged_and_the_hive_runs_on_the_package_roles(tmp_path: Path) -> None:
    result, commands, _, repo = startup(tmp_path, bundle_url=str(tmp_path / "missing-bundle"))
    assert result.returncode == 0, result.stderr
    assert "worker-hive: bundle clone failed; init runs on the package roles alone\n" in result.stderr
    assert not (repo.parent / "agentihooks-bundle").exists()
    assert commands.splitlines()[1:7] == [
        "bundle unlink",
        "init --profile default --exact-profile",
        "--query",
        "herdr configure",
        "herdr check",
        "deps ensure",
    ]
    assert commands.endswith("hive run\n")


def test_an_emptied_origin_unlinks_the_bundle_a_persistent_home_kept(tmp_path: Path) -> None:
    kept = tmp_path / "repos/agentihooks-bundle"
    (kept / ".git").mkdir(parents=True)
    result, commands, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"init --bundle {kept} --profile default --exact-profile" not in commands
    assert commands.splitlines()[1:7] == [
        "bundle unlink",
        "init --profile default --exact-profile",
        "--query",
        "herdr configure",
        "herdr check",
        "deps ensure",
    ]


def test_the_mounted_ledger_ca_replaces_the_one_init_wrote_with_the_system_roots_kept(tmp_path, monkeypatch, cert):
    pem = Path(cert[0]).read_text()
    monkeypatch.setenv("LEDGER_CA_PEM", pem)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    placed = (home / "ledger-ca.pem").read_text()
    assert "hosted ledger CA" not in placed
    assert placed.endswith(pem.strip() + "\n")
    assert placed.startswith(Path(ssl.get_default_verify_paths().cafile).read_text())
    context = ledger_link.transport({"AGENTIHOOKS_HOME": str(home)}).get("context")
    assert context is not None
    assert context.cert_store_stats()["x509_ca"] > 1


def test_without_a_mounted_ledger_ca_the_one_init_wrote_stays(tmp_path, monkeypatch):
    monkeypatch.delenv("LEDGER_CA_PEM", raising=False)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (home / "ledger-ca.pem").read_text() == "hosted ledger CA\n"


@pytest.mark.parametrize("mounted_first", [False, True])
def test_ledger_ca_cases_ignore_inherited_mount_in_either_order(tmp_path, monkeypatch, cert, mounted_first):
    monkeypatch.setenv("LEDGER_CA_PEM", Path(cert[0]).read_text())
    cases = [
        test_without_a_mounted_ledger_ca_the_one_init_wrote_stays,
        test_the_mounted_ledger_ca_replaces_the_one_init_wrote_with_the_system_roots_kept,
    ]
    if mounted_first:
        cases.reverse()
    for index, case in enumerate(cases):
        root = tmp_path / str(index)
        root.mkdir()
        with monkeypatch.context() as isolated:
            if case is test_without_a_mounted_ledger_ca_the_one_init_wrote_stays:
                case(root, isolated)
            else:
                case(root, isolated, cert)


def test_the_workspace_venv_of_the_repo_instructions_resolves_to_the_image_python(tmp_path):
    result, _, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    prefix = subprocess.run(
        ["python3", "-c", "import sys; print(sys.prefix)"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert (tmp_path / "home/dev/tcc-ecosystem/.venv").resolve() == Path(prefix).resolve()


def git_identity(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path / "home"), "GIT_CONFIG_NOSYSTEM": "1"}
    read = [["git", "config", "--global", key] for key in ("user.name", "user.email")]
    return [subprocess.run(argv, env=env, capture_output=True, text=True).stdout.strip() for argv in read]


def test_a_hive_without_a_git_identity_commits_as_the_hive(tmp_path):
    result, _, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert git_identity(tmp_path) == ["agentihooks hive", "agentihooks-hive@users.noreply.github.com"]


def test_a_configured_git_identity_is_kept(tmp_path):
    (tmp_path / "home").mkdir()
    (tmp_path / "home/.gitconfig").write_text("[user]\n\tname = Operator\n\temail = operator@example.test\n")
    result, _, _, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert git_identity(tmp_path) == ["Operator", "operator@example.test"]


def test_hive_run_and_the_agents_it_launches_never_inherit_the_inline_ledger_ca(tmp_path, monkeypatch, cert):
    monkeypatch.setenv("LEDGER_CA_PEM", Path(cert[0]).read_text())
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (home / "hive-run-ca-pem").read_text() == ""


def test_hive_join_trusts_the_system_roots_beside_the_mounted_ledger_ca(tmp_path, monkeypatch, cert):
    pem = Path(cert[0]).read_text()
    monkeypatch.setenv("LEDGER_CA_PEM", pem)
    result, _, home, _ = startup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert (home / "hive-join-ca-pem").read_text() == ""
    trusted = (home / "hive-join-ca-file").read_text()
    assert trusted.startswith(Path(ssl.get_default_verify_paths().cafile).read_text())
    assert trusted.endswith(pem.strip() + "\n")
