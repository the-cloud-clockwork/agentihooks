import contextlib
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts import owned_exec
from scripts.swarm.naming import pane_label, repo_name
from scripts.swarm.pane import ESCAPE, typed_input

PLACEMENTS = ("tab", "split", "workspace")
ANSWER_POLL_S = 1.0


class HerdrError(RuntimeError):
    pass


@dataclass(frozen=True)
class Placement:
    workspace_id: str
    tab_id: str
    pane_id: str
    terminal_id: str = ""


def binary() -> str | None:
    return shutil.which("herdr") or shutil.which("herdr", path=str(Path.home() / ".local" / "bin"))


def read_reply(args: list[str], code: int, out: str, err: str) -> dict[str, Any]:
    if code == 0 and not out.strip():
        return {}
    command = f"herdr {' '.join(args[:2])}"
    try:
        reply = json.loads(out or err)
    except ValueError as exc:
        raise HerdrError(f"{command}: {(err or out).strip()}") from exc
    if not isinstance(reply, dict):
        raise HerdrError(f"{command}: the answer is not an object")
    if code != 0 or "error" in reply:
        message = reply.get("error", {}).get("message", "") if isinstance(reply.get("error"), dict) else ""
        raise HerdrError(f"{command}: {message or err.strip()}")
    return reply.get("result", {})


def _cli(args: list[str], environ: dict[str, str]) -> dict[str, Any]:
    exe = binary()
    if exe is None:
        raise HerdrError("herdr is not installed")
    done = subprocess.run([exe, *args], capture_output=True, text=True, env=environ, timeout=30)
    return read_reply(args, done.returncode, done.stdout, done.stderr)


def server_running(environ: dict[str, str]) -> bool:
    try:
        _cli(["workspace", "list"], environ)
    except (HerdrError, subprocess.TimeoutExpired):
        return False
    return True


def server_socket(environ: dict[str, str]) -> str:
    return environ.get("HERDR_SOCKET_PATH") or str(Path.home() / ".config" / "herdr" / "herdr.sock")


KEPT_PREFIX = "LC_"
KEPT_BASE = "HOME USER LOGNAME PATH SHELL LANG LANGUAGE TZ TERM COLORTERM TMPDIR"
KEPT_DESKTOP = (
    "XDG_RUNTIME_DIR XDG_CONFIG_HOME XDG_STATE_HOME XDG_DATA_HOME XDG_CACHE_HOME XDG_DATA_DIRS XDG_CONFIG_DIRS "
    "XDG_SESSION_TYPE XDG_CURRENT_DESKTOP DBUS_SESSION_BUS_ADDRESS SSH_AUTH_SOCK DISPLAY WAYLAND_DISPLAY XAUTHORITY "
    "PULSE_SERVER WSL_DISTRO_NAME WSL2_GUI_APPS_ENABLED"
)
KEPT_NETWORK = (
    "HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy "
    "SSL_CERT_FILE SSL_CERT_DIR NODE_EXTRA_CA_CERTS REQUESTS_CA_BUNDLE CURL_CA_BUNDLE"
)
KEPT_TOOLS = (
    "HERDR_SOCKET_PATH HERDR_CONFIG_PATH AGENTIHOOKS_HOME NPM_CONFIG_PREFIX GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND "
    "KUBECONFIG GH_CONFIG_DIR WT_MIN_FREE_GB WT_MAX_PER_REPO WT_STALE_DAYS "
    "AGENTIHOOKS_EXPERT_AGENT_CAP AGENTIHOOKS_EXPERT_EFFORT_MAX"
)
KEPT_HIVE = (
    "KUBERNETES_SERVICE_HOST KUBERNETES_SERVICE_PORT HIVE_GITHUB_AUTH_MODE GITHUB_APP_ID GITHUB_APP_INSTALLATION_ID "
    "GITHUB_APP_PRIVATE_KEY GITHUB_PERSONAL_ACCESS_TOKEN OPENBAO_URL OPENBAO_TOKEN SMTP_SERVER SMTP_SERVER_IP "
    "SMTP_PORT SENDER_EMAIL SONAR_ADMIN_TOKEN LITELLM_URL LITELLM_MASTER_KEY LITELLM_MCP_GATEWAY_KEY "
    "CF_ACCESS_CLIENT_ID CF_ACCESS_CLIENT_SECRET CI_LAB_CONTROL_TOKEN MCP_ATLASSIAN_PROXY_API_KEY "
    "MCP_CONNECTOR_FACTORY_PROXY_API_KEY MCP_SONAR_PROXY_API_KEY MCP_OAUTH_VIRTUAL_KEY"
)
KEPT = frozenset(f"{KEPT_BASE} {KEPT_DESKTOP} {KEPT_NETWORK} {KEPT_TOOLS} {KEPT_HIVE}".split())
GITHUB_TOKENS = frozenset({"GITHUB_TOKEN", "GH_TOKEN"})


def kept_environ(environ: Mapping[str, str], also: frozenset[str] = frozenset()) -> dict[str, str]:
    """The listed variables, and the ones a caller lists for itself, of a process that outlives the agent whose launch
    starts it. A GitHub token stays out where the hive's App renews it, since the copy of a launch expires within the
    hour."""
    listed = KEPT | also if environ.get("HIVE_GITHUB_AUTH_MODE") == "app" else KEPT | also | GITHUB_TOKENS
    from hooks.environment import clean

    return clean({key: value for key, value in environ.items() if key in listed or key.startswith(KEPT_PREFIX)})


def server_environ(environ: dict[str, str]) -> dict[str, str]:
    """Every pane inherits the server's environment, so it holds only what no env file and no launch script gives a
    pane, and nothing of the agent whose launch starts it. A hive pod names no shell, and a pane in sh reads no env
    file."""
    return {"SHELL": "/bin/bash", **kept_environ(environ)}


def ensure_server(environ: dict[str, str], timeout: float = 10.0) -> bool:
    """Start a detached herdr server when none answers; True when one was started."""
    if server_running(environ):
        return False
    exe = binary()
    if exe is None:
        raise HerdrError("herdr is not installed")
    argv, child_env = owned_exec.command(
        [exe, "server"],
        kind="operator-session",
        owner_directory=Path(environ.get("HOME") or str(Path.home())),
        env=server_environ(environ),
        stdio=False,
    )
    subprocess.Popen(
        list(argv),
        env=child_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + timeout
    while not server_running(environ):
        if time.monotonic() >= deadline:
            raise HerdrError(f"herdr server did not start within {timeout:g}s")
        time.sleep(0.25)
    return True


def repo_label(directory: Path) -> str:
    return repo_name(directory)


def find_workspace(label: str, environ: dict[str, str]) -> str | None:
    for workspace in _cli(["workspace", "list"], environ).get("workspaces", []):
        if workspace.get("label") == label:
            return workspace["workspace_id"]
    return None


def _env_args(env: dict[str, str]) -> list[str]:
    return [arg for key, value in env.items() for arg in ("--env", f"{key}={value}")]


def _placed(pane: dict[str, Any]) -> Placement:
    return Placement(
        workspace_id=pane["workspace_id"],
        tab_id=pane["tab_id"],
        pane_id=pane["pane_id"],
        terminal_id=pane.get("terminal_id", ""),
    )


def target_workspace(workspace: str, directory: Path, environ: dict[str, str]) -> tuple[str | None, str]:
    """(existing workspace id or None, label) for a new tab: the named crew workspace,
    else the caller's herdr workspace, else the repository's."""
    if workspace:
        label = pane_label(workspace)
        existing = find_workspace(workspace, environ)
        if existing is None and label != workspace:
            existing = find_workspace(label, environ)
        return existing, label
    if environ.get("HERDR_WORKSPACE_ID"):
        return environ["HERDR_WORKSPACE_ID"], ""
    label = repo_label(directory)
    return find_workspace(label, environ), label


def open_pane(
    directory: Path,
    title: str,
    env: dict[str, str],
    placement: str,
    workspace: str,
    environ: dict[str, str],
) -> Placement:
    title = pane_label(title)
    common = ["--cwd", str(directory), *_env_args(env), "--no-focus"]
    if placement == "split":
        caller = environ.get("HERDR_PANE_ID")
        if not caller:
            raise HerdrError("--placement split needs a caller inside a herdr pane (HERDR_PANE_ID)")
        return _placed(_cli(["pane", "split", caller, "--direction", "right", *common], environ)["pane"])
    workspace_id, label = target_workspace(workspace, directory, environ)
    if placement == "workspace" or workspace_id is None:
        created = _cli(["workspace", "create", "--label", pane_label(label or title), *common], environ)
        return _placed(created["root_pane"])
    created = _cli(["tab", "create", "--workspace", workspace_id, "--label", title, *common], environ)
    return _placed(created["root_pane"])


def run(pane_id: str, launcher: Path, environ: dict[str, str], env: dict[str, str] | None = None) -> None:
    """Run the launcher in the pane, with ``env`` set for it when the pane was not created for it."""
    assignments = "".join(f"{key}={shlex.quote(value)} " for key, value in (env or {}).items())
    _cli(["pane", "run", pane_id, f"{assignments}exec {shlex.quote(str(launcher))}"], environ)


def show(pane_id: str, text_file: Path, environ: dict[str, str]) -> None:
    """Print a file in a pane that sits at a bare shell, and leave the shell running."""
    _cli(["pane", "run", pane_id, shlex.join(["cat", str(text_file)])], environ)


def existing_pane(pane_id: str, environ: dict[str, str]) -> Placement:
    """Where an existing pane sits."""
    return _placed(_cli(["pane", "get", pane_id], environ)["pane"])


def gone(pane_id: str, environ: dict[str, str]) -> bool:
    """Whether herdr answers that it has no such pane; False when it holds the pane or does not answer."""
    try:
        existing_pane(pane_id, environ)
    except HerdrError as exc:
        return "not found" in str(exc)
    except subprocess.TimeoutExpired:
        return False
    return False


def split_right(pane_id: str, directory: Path, environ: dict[str, str], ratio: float) -> Placement:
    """Split the pane to the right, keeping ``ratio`` of its width; the new pane opens in ``directory`` unfocused."""
    args = ["pane", "split", pane_id, "--direction", "right", "--ratio", str(ratio), "--cwd", str(directory)]
    return _placed(_cli([*args, "--no-focus"], environ)["pane"])


def columns(pane_id: str, environ: dict[str, str]) -> dict[str, tuple[int, int]]:
    """Every pane in the pane's tab with its column start and width."""
    found = _cli(["pane", "layout", "--pane", pane_id], environ).get("layout", {}).get("panes", [])
    return {pane["pane_id"]: (int(pane["rect"]["x"]), int(pane["rect"]["width"])) for pane in found}


def process_info(pane_id: str, environ: dict[str, str]) -> dict[str, Any]:
    """The processes herdr sees in the pane."""
    return _cli(["pane", "process-info", "--pane", pane_id], environ).get("process_info", {})


def open_command(directory: Path, title: str, argv: list[str], workspace: str, environ: dict[str, str]) -> Placement:
    placed = open_pane(directory, title, {}, "tab", workspace, environ)
    _cli(["pane", "run", placed.pane_id, shlex.join(argv)], environ)
    return placed


def agent_name(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]", "-", name.lower()).strip("-_")
    cleaned = cleaned if cleaned[:1].isalpha() else f"a-{cleaned}"
    if len(cleaned) <= 32:
        return cleaned
    tail = "-".join(cleaned.split("-")[-2:])[-16:]
    digest = hashlib.sha1(cleaned.encode()).hexdigest()[:6]
    head = cleaned[: 32 - len(tail) - len(digest) - 2].rstrip("-_")
    return f"{head}-{digest}-{tail}"


def rename_agent(pane_id: str, name: str, environ: dict[str, str], timeout: float = 15.0) -> bool:
    """Name the agent once herdr has detected it in the pane; False when it never is."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            _cli(["agent", "rename", pane_id, agent_name(name)], environ)
            return True
        except (HerdrError, subprocess.TimeoutExpired):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)


def answer(pane_id: str, text: str, environ: dict[str, str], timeout_ms: int) -> bool:
    """Press Enter on a startup prompt once the pane shows its text, even wrapped over rows; False when it never shows."""
    target = " ".join(text.split())
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        try:
            shown = " ".join(screen(pane_id, environ).split())
        except (HerdrError, subprocess.TimeoutExpired):
            shown = ""
        if target in shown:
            try:
                _cli(["pane", "send-keys", pane_id, "Enter"], environ)
            except (HerdrError, subprocess.TimeoutExpired):
                return False
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(ANSWER_POLL_S)


READY = ("idle", "done")
READY_SETTLE_S = 1.5
RENAME_CONFIRM_S = 15.0
RENAME_POLL_S = 0.5
CLEAR_INPUT = "ctrl+u"


def agent_status(pane_id: str, environ: dict[str, str]) -> str:
    try:
        found = _cli(["agent", "get", pane_id], environ).get("agent", {})
    except (HerdrError, subprocess.TimeoutExpired):
        return "unknown"
    return found.get("agent_status") or "unknown"


def typed(pane_id: str, environ: dict[str, str]) -> str:
    return typed_input(_read(pane_id, environ))


def screen(pane_id: str, environ: dict[str, str]) -> str:
    """The pane's visible text without its styles."""
    return ESCAPE.sub("", _read(pane_id, environ))


def _read(pane_id: str, environ: dict[str, str]) -> str:
    return styled(pane_id, environ)


def styled(pane_id: str, environ: dict[str, str], timeout: float = 30) -> str:
    """The pane's visible screen with its styles; herdr prints it raw, not as a JSON reply."""
    exe = binary()
    if exe is None:
        raise HerdrError("herdr is not installed")
    args = [exe, "pane", "read", pane_id, "--source", "visible", "--format", "ansi"]
    done = subprocess.run(args, capture_output=True, text=True, env=environ, timeout=timeout)
    if done.returncode != 0:
        raise HerdrError(f"herdr pane read: {done.stderr.strip()}")
    return done.stdout


def wait_ready(pane_id: str, environ: dict[str, str], timeout: float) -> bool:
    """True once the agent reads ready twice in a row: Codex reads idle for a moment before its startup turns busy."""
    deadline = time.monotonic() + timeout
    streak = 0
    while True:
        streak = streak + 1 if agent_status(pane_id, environ) in READY else 0
        if streak == 2:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(READY_SETTLE_S)


def name_session(
    pane_id: str, name: str, environ: dict[str, str], confirmed: Callable[[], bool], timeout: float = RENAME_CONFIRM_S
) -> str:
    """Codex has no launch option for a session name, so its own rename command is typed at its ready prompt."""
    try:
        why = busy(pane_id, environ)
    except (HerdrError, subprocess.TimeoutExpired):
        return "error"
    if why:
        return f"refused-{why}"
    try:
        _cli(["pane", "run", pane_id, f"/rename {name}"], environ)
        deadline = time.monotonic() + timeout
        while not confirmed():
            if time.monotonic() >= deadline:
                _clear(pane_id, environ)
                return "unconfirmed"
            time.sleep(RENAME_POLL_S)
    except (HerdrError, subprocess.TimeoutExpired):
        _clear(pane_id, environ)
        return "error"
    return "named"


def busy(pane_id: str, environ: dict[str, str]) -> str:
    status = agent_status(pane_id, environ)
    if status not in READY:
        return status
    return "typed" if typed(pane_id, environ) else ""


def _clear(pane_id: str, environ: dict[str, str]) -> None:
    with contextlib.suppress(HerdrError, subprocess.TimeoutExpired):
        _cli(["pane", "send-keys", pane_id, CLEAR_INPUT], environ)


def prompt(pane_id: str, text: str, environ: dict[str, str]) -> bool:
    from hooks.context import pane_texts

    pane_texts.keep(pane_id, text)
    try:
        _cli(["agent", "prompt", pane_id, text], environ)
    except (HerdrError, subprocess.TimeoutExpired):
        return False
    return True
