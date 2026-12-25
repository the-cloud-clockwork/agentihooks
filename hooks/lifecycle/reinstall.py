"""Fleet reinstall sweep — fetch, fast-forward and reinstall clean fleet clones on dev every 5 minutes.

A clone that is dirty, diverged from origin/dev, or not on dev is left
untouched; the first sweep that finds a clone in a given bad state sends one
notice and records that state so later sweeps in the same state stay quiet.
"""

import json
import os
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.events.bus import StateStore
    from scripts.scheduler import Scheduler

UNIT = "agentihooks-reinstall"
CRON = "*/5 * * * *"
LIVE = ("ready", "active", "pending")
BLANKED_ENV = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_PROFILE")
STRIPPED_ENV = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")
ERROR_LIMIT = 300
NOTIFY_ENV = "AGENTIHOOKS_REINSTALL_NOTIFY"
TARGET_BRANCH = "dev"
SWEEP_IDENTITY = "agentihooks-reinstall"
INIT_KEY = "agentihooks init"
INIT_FAILED = "Fleet reinstall sweep: agentihooks init failed after a fast-forward; the next sweep retries it."


class Decision(Enum):
    UP_TO_DATE = "up_to_date"
    REINSTALL = "reinstall"
    SKIP_DIRTY = "skip_dirty"
    SKIP_DIVERGED = "skip_diverged"
    SKIP_OFF_DEV = "skip_off_dev"
    FETCH_FAILED = "fetch_failed"


NOTIFY_ON = frozenset({Decision.SKIP_DIRTY, Decision.SKIP_DIVERGED, Decision.SKIP_OFF_DEV})
REASON = {
    Decision.SKIP_DIRTY: "has uncommitted changes to tracked files",
    Decision.SKIP_DIVERGED: "has local commits origin/dev does not have",
    Decision.SKIP_OFF_DEV: "is not on dev",
}


_errors: list[str] = []


def _succeeded(step: str, result: subprocess.CompletedProcess[str]) -> bool:
    if result.returncode == 0:
        return True
    from hooks.secrets import redact

    said = " ".join(redact(result.stderr or result.stdout or "", mode="strict").split())
    _errors.append(f"{step}: {said[-ERROR_LIMIT:] or f'exit code {result.returncode}'}")
    return False


@dataclass(frozen=True)
class Outcome:
    repo: Path
    decision: Decision
    forwarded: bool = False


def repo_set(own_root: Path, profiles_root: Path) -> list[Path]:
    """This repo's own root plus every repo the current rendered homes compiled, as the profile binding reports them."""
    from scripts.profiles.homes import CURRENT, HOMES

    found = [own_root.resolve()]
    for manifest in sorted(profiles_root.glob(f"{HOMES}/*/{CURRENT}/*.sources.json")):
        try:
            rows = json.loads(manifest.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        for row in rows:
            repo = row.get("locator", {}).get("repo")
            if repo and Path(repo).resolve() not in found:
                found.append(Path(repo).resolve())
    return found


def _git(cwd: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(["git", *args], 124, "", "timed out")


def is_clean(cwd: Path) -> bool:
    """No modified, staged or unmerged paths; untracked files are fine."""
    result = _git(cwd, "status", "--porcelain")
    return result.returncode == 0 and all(line.startswith("?? ") for line in result.stdout.splitlines())


def current_branch(cwd: Path) -> str:
    result = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    return result.stdout.strip() if result.returncode == 0 else ""


def fetch_dev(cwd: Path) -> bool:
    refspec = f"+refs/heads/{TARGET_BRANCH}:refs/remotes/origin/{TARGET_BRANCH}"
    return _succeeded(f"{cwd}: git fetch", _git(cwd, "fetch", "origin", refspec))


def ahead_behind(cwd: Path) -> tuple[int, int] | None:
    """(commits only on HEAD, commits only on origin/dev); None when it cannot be computed."""
    result = _git(cwd, "rev-list", "--left-right", "--count", f"HEAD...origin/{TARGET_BRANCH}")
    if result.returncode != 0 or len(result.stdout.split()) != 2:
        return None
    ahead, behind = result.stdout.split()
    return int(ahead), int(behind)


def decide(cwd: Path) -> Decision:
    """The sweep's action for one clone; never mutates its branch or files."""
    if current_branch(cwd) != TARGET_BRANCH:
        return Decision.SKIP_OFF_DEV
    if not is_clean(cwd):
        return Decision.SKIP_DIRTY
    counts = ahead_behind(cwd) if fetch_dev(cwd) else None
    if counts is None:
        return Decision.FETCH_FAILED
    ahead, behind = counts
    if ahead > 0:
        return Decision.SKIP_DIVERGED
    return Decision.REINSTALL if behind > 0 else Decision.UP_TO_DATE


def fast_forward(cwd: Path) -> bool:
    return _succeeded(f"{cwd}: git merge", _git(cwd, "merge", "--ff-only", f"origin/{TARGET_BRANCH}"))


def run_init(python: str, cwd: Path) -> bool:
    """`agentihooks init`, with none of the five session-override variables set in its own environment."""
    return _install(python, cwd, "init")


def _install(python: str, cwd: Path, command: str) -> bool:
    """An env file of the machine fills in a removed variable again, so the two session variables go in empty."""
    env = {key: value for key, value in os.environ.items() if key not in STRIPPED_ENV} | dict.fromkeys(BLANKED_ENV, "")
    argv = [python, "-m", "scripts.install", command]
    try:
        result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        result = subprocess.CompletedProcess(argv, 124, "", "timed out")
    return _succeeded(f"agentihooks {command}", result)


def refresh_rules(python: str, cwd: Path) -> bool:
    """`agentihooks refresh-rules`: re-render every home and mark its live sessions for the one-shot rules refresh."""
    return _install(python, cwd, "refresh-rules")


def _state_path() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "reinstall-state.json"


def load_notified() -> dict[str, str]:
    try:
        return json.loads(_state_path().read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_notified(notified: dict[str, str]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(notified, indent=2))


def notice_text(repo: Path, decision: Decision) -> str:
    return f"Fleet reinstall sweep left {repo} untouched: it {REASON[decision]}."


def send_notice(notify: str, text: str) -> None:
    import sys

    env = {**os.environ, "AGENTIHOOKS_AGENT_NAME": SWEEP_IDENTITY}
    try:
        subprocess.run(
            [sys.executable, "-m", "scripts.inbox.cli", "send", notify, text],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return


def _log_path() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "reinstall-sweep.log"


def log_run(outcomes: list[Outcome], init: bool | None) -> None:
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    entry: dict[str, object] = {
        "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "outcomes": [
            {"repo": str(outcome.repo), "decision": outcome.decision.value, "forwarded": outcome.forwarded}
            for outcome in outcomes
        ],
        "init": init,
    }
    if _errors:
        entry["errors"] = list(_errors)
    with path.open("a") as handle:
        handle.write(json.dumps(entry) + "\n")


def run_sweep(python: str, root: Path, repos: list[Path], notify: str) -> list[Outcome]:
    _errors.clear()
    notified = load_notified()
    outcomes: list[Outcome] = []
    for repo in repos:
        decision = decide(repo)
        if decision in NOTIFY_ON:
            _notify_once(notified, notify, str(repo), decision.value, notice_text(repo, decision))
        elif decision is not Decision.FETCH_FAILED:
            notified.pop(str(repo), None)
        outcomes.append(Outcome(repo, decision, decision is Decision.REINSTALL and fast_forward(repo)))
    init = reinstall_once(python, root, any(outcome.forwarded for outcome in outcomes))
    if init is False:
        _notify_once(notified, notify, INIT_KEY, "failed", INIT_FAILED)
    elif init:
        notified.pop(INIT_KEY, None)
    save_notified(notified)
    log_run(outcomes, init)
    return outcomes


def _notify_once(notified: dict[str, str], notify: str, key: str, state: str, text: str) -> None:
    if notified.get(key) == state:
        return
    if notify:
        send_notice(notify, text)
    notified[key] = state


def _pending_path() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "reinstall-pending"


def reinstall_once(python: str, root: Path, forwarded: bool) -> bool | None:
    """One init and one rules refresh after any fast-forward; a failed init stays pending for the next sweep."""
    pending = _pending_path()
    if not forwarded and not pending.exists():
        return None
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.touch()
    if not run_init(python, root):
        return False
    pending.unlink()
    refresh_rules(python, root)
    return True


def _scheduler() -> "Scheduler":
    from scripts.scheduler import Scheduler

    return Scheduler()


def scheduled(scheduler: "Scheduler") -> list[str]:
    records = scheduler.records()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return [str(entry["id"]) for entry in records if entry["owner"] == UNIT and entry["state"] in LIVE]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def install_timer(python: str, root: str) -> str:
    return _schedule(python, root)


def _schedule(python: str, root: str) -> str:
    from scripts.events import state
    from scripts.scheduler.service import ensure_running
    from scripts.swarm.store import child_environ

    try:
        scheduler = _scheduler()
        for entry_id in scheduled(scheduler):
            scheduler.get(entry_id).cancel()
        notify = os.environ.get(NOTIFY_ENV) or (
            f"master@{os.environ['AGENTIHOOKS_SWARM']}" if os.environ.get("AGENTIHOOKS_SWARM") else "operator"
        )
        from hooks.config import AGENTIHOOKS_HOME

        payload = json.dumps({"python": python, "root": root, "notify": notify, "home": str(AGENTIHOOKS_HOME)})
        cron = scheduler.cron(owner=UNIT, payload=payload, expression=CRON)
        cron.timeout.connect(sweep)  # pyright: ignore[reportUnknownMemberType]
        cron.start()
    except state.unavailable():
        return "[--] Redis unreachable: fleet reinstall sweep not scheduled"
    ensure_running(child_environ())
    return f"[OK] Fleet reinstall sweep scheduled on the agentihooks scheduler ({CRON})"


def remove_timer() -> str:
    from scripts.events import state

    try:
        scheduler = _scheduler()
        entries = scheduled(scheduler)
        for entry_id in entries:
            scheduler.get(entry_id).cancel()
    except state.unavailable():
        return "[--] Redis unreachable: fleet reinstall sweep schedule not checked"
    return (
        "[OK] Fleet reinstall sweep removed from the agentihooks scheduler" if entries else f"[--] {UNIT} not scheduled"
    )


def reconcile_units(python: str, root: str, enabled: bool) -> str:
    return install_timer(python, root) if enabled else remove_timer()


def sweep(event: dict[str, str], delivery_id: str, state: "StateStore") -> None:
    from scripts.scheduler.slots import first_delivery

    if not first_delivery(state, UNIT, delivery_id):
        return
    target = json.loads(event["payload"])
    try:
        subprocess.Popen(
            ["nice", "-n", "10", target["python"], "-m", "scripts.reinstall_cli"],
            cwd=target["root"],
            env={
                **os.environ,
                NOTIFY_ENV: target.get("notify", ""),
                "AGENTIHOOKS_HOME": target["home"],
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as error:
        from hooks.common import log  # pyright: ignore[reportUnknownVariableType]

        log("fleet reinstall sweep failed to start", {"error": str(error)})  # pyright: ignore[reportUnknownVariableType]
