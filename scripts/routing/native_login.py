import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

from scripts.claude_config import claude_home
from scripts.routing import envs

COMMAND = ["auth", "status", "--text"]
STATUS = "Login method: Claude account"
STATUS_LINE = re.compile(r"Login method: Claude(?: \w+)? account")
API_TOKEN_LINE = re.compile(r"(Auth token|Anthropic base URL):")
PROOF = {"command": "claude auth status --text", "status": STATUS}
EXPIRED = "native Claude login is expired or missing; renew the native Claude login"
API_TOKEN = "this session authenticates through an API token, not a native Claude login; start it with --auth api"
UNAVAILABLE = "native Claude login could not be checked"
PROBE_TIMEOUT_S = 45
REFRESH_S = 30
LOCK_CHECK_S = 0.02
HUNG_S = 300
REFRESH_LOCK = ".oauth_refresh.lock"
LIMITED = 429
PROOF_NAME = "interactive-claude-status.json"


class LoginError(RuntimeError):
    pass


def check(
    environ: Mapping[str, str], account: str, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
) -> dict[str, object]:
    try:
        status = run(
            [shutil.which("claude") or "claude", *COMMAND],
            env=envs.claude_interactive_child(environ, account),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LoginError(UNAVAILABLE) from exc
    if status.returncode or not any(STATUS_LINE.fullmatch(line.strip()) for line in status.stdout.splitlines()):
        if any(API_TOKEN_LINE.match(line.strip()) for line in status.stdout.splitlines()):
            raise LoginError(API_TOKEN)
        from scripts.routing import login_expiry

        login_expiry.notify(environ)
        raise LoginError(EXPIRED)
    return dict(PROOF)


def _run(
    command: list[str], *, env: Mapping[str, str], capture_output: bool, text: bool, timeout: float
) -> subprocess.CompletedProcess[str]:
    """``subprocess.run`` for Claude Code, which goes on past ``timeout`` while Claude Code renews the login of its
    login folder: ended then, it loses the answer to a key that works once. Claude Code gives one renewal request
    ``REFRESH_S`` at most and repeats a failed one by itself, at times under the same lock. One that holds it
    ``HUNG_S`` longer runs no request any more and is ended, so the keeper goes on with the other slots."""
    lock = Path(env.get("CLAUDE_SECURESTORAGE_CONFIG_DIR") or claude_home(env)) / REFRESH_LOCK
    pipe = subprocess.PIPE if capture_output else None
    ends = time.monotonic() + timeout + HUNG_S
    with subprocess.Popen(command, env=env, stdout=pipe, stderr=pipe, text=text) as child:
        while True:
            try:
                out, err = child.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                if lock.exists() and time.monotonic() < ends:
                    timeout = LOCK_CHECK_S
                    continue
                child.kill()
                raise
            return subprocess.CompletedProcess(command, child.returncode, out, err)


def _probe(environ: Mapping[str, str], account: str, run: Callable[..., Any]) -> str:
    from scripts.claude_quota_balancer import _probe_command  # pyright: ignore[reportPrivateUsage]

    try:
        probe = run(
            _probe_command("haiku", shutil.which("claude") or "claude"),
            env=envs.claude_interactive_child(environ, account),
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return cast("str", probe.stdout)


def rejected(environ: Mapping[str, str], account: str, run: Callable[..., Any] = _run) -> bool:
    from scripts.claude_quota_balancer import auth_rejected

    return auth_rejected(_probe(environ, account, run))


def _served(line: str) -> bool:
    try:
        event: object = json.loads(line)
    except ValueError:
        return False
    if not isinstance(event, dict):
        return False
    found = cast("dict[str, object]", event)
    return found.get("type") == "result" and (not found.get("is_error") or found.get("api_error_status") == LIMITED)


def answered(environ: Mapping[str, str], account: str, run: Callable[..., Any] = _run) -> bool:
    """Whether the service took this login for a turn: it answered, or named the usage limit of the account. A probe
    that never ran or got no result is no answer, where ``rejected`` reads it as not refused."""
    return any(_served(line) for line in _probe(environ, account, run).splitlines())


def record(home: Path, slug: str, proof: dict) -> None:
    folder = home / slug
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with (folder / PROOF_NAME).open("x") as output:
            output.write(json.dumps(proof) + "\n")
    except FileExistsError:
        pass
