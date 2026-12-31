"""Fleet reinstall sweep — fetch, fast-forward and reinstall clean fleet clones on dev once an hour.

A clone that is dirty, diverged from origin/dev, or not on dev is left
untouched; the first sweep that finds a clone in a given bad state sends one
notice and records that state so later sweeps in the same state stay quiet. The
third failed fetch or fast-forward in a row sends one as well, now three hours
of sweeps apart instead of a quarter of an hour. A sweep whose repo set moved
since the sweep before it, by anyone and not only its own fast-forward,
reinstalls too. A notice goes to the front door master seat of the swarm that
works on the checkout.
"""

import json
import os
import subprocess
from collections.abc import Callable
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts import owned_launches
from scripts.swarm import install_wait

if TYPE_CHECKING:
    from scripts.events.bus import StateStore
    from scripts.scheduler import Scheduler

UNIT = "agentihooks-reinstall"
CRON = "0 * * * *"
LIVE = ("ready", "active", "pending")
BLANKED_ENV = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_PROFILE")
STRIPPED_ENV = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")
ERROR_LIMIT = 300
NOTIFY_ENV = "AGENTIHOOKS_REINSTALL_NOTIFY"
TARGET_BRANCH = "dev"
NON_RUNTIME = ("tests/", "docs/", "feature-map.d/", "changelog.d/", ".github/")
SWEEP_IDENTITY = "agentihooks-reinstall"
INSTALL_SECONDS = 7200
STUCK_AFTER = 3
INIT_KEY = "agentihooks init"
INIT_FAILED = "Fleet reinstall sweep: agentihooks init failed after a fast-forward; the next sweep retries it."
_measurement: ContextVar[install_wait.Measurement | None] = ContextVar("install_measurement", default=None)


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
    if not _succeeded(f"{cwd}: git rev-list", result) or len(result.stdout.split()) != 2:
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
    return _install(python, cwd, "init", "--defer-profile-render") and _install(
        python, cwd, "swarm-terminal", "install", "--if-configured"
    )


def _install(python: str, cwd: Path, command: str, *args: str) -> bool:
    """An env file of the machine fills in a removed variable again, so the two session variables go in empty."""
    env = {key: value for key, value in os.environ.items() if key not in STRIPPED_ENV} | dict.fromkeys(BLANKED_ENV, "")
    argv = [python, "-m", "scripts.install", command, *args]
    measured = _measurement.get()
    name = {"init": "init", "swarm-terminal": "swarm_terminal", "refresh-rules": "rules_refresh"}[command]
    with measured.step(name) if measured is not None else nullcontext():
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


def stuck_text(repo: Path) -> str:
    said = next((error for error in reversed(_errors) if error.startswith(f"{repo}: ")), "git gave no reason")
    return f"Fleet reinstall sweep could not bring {repo} to origin/dev {STUCK_AFTER} times in a row: {said}"


def _given(address: str) -> str:
    """An address the install was given; the operator, which an older install stored, counts as none."""
    from scripts.inbox.store import OPERATOR

    return "" if address == OPERATOR else address


def master_seat(root: Path) -> str:
    """The front door master seat of the running or paused swarm that works on the checkout; empty without one, or
    while the store does not answer."""
    from scripts.swarm import promotion_owner, store
    from scripts.swarm_v2 import front_door

    try:
        slug = promotion_owner.owner(str(root), store.connect(), ("running", "paused"))
    except (store.SwarmError, *store.store_errors()):
        return ""
    return front_door.seat(slug) if slug else ""


def _tell(notify: str, root: Path, text: str) -> bool:
    address = _given(notify) or master_seat(root)
    return bool(address) and send_notice(address, text)


def send_notice(notify: str, text: str) -> bool:
    """Whether the inbox took the notice."""
    import sys

    env = {**os.environ, "AGENTIHOOKS_AGENT_NAME": SWEEP_IDENTITY}
    argv = [sys.executable, "-m", "scripts.inbox.cli", "send", notify, text]
    try:
        result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        _errors.append(f"notice to {notify}: timed out")
        return False
    return _succeeded(f"notice to {notify}", result)


def _log_path() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "reinstall-sweep.log"


def log_run(outcomes: list[Outcome], init: bool | None, receipt: dict[str, Any] | None = None) -> None:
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
    if receipt:
        entry.update(receipt)
    if _errors:
        entry["errors"] = list(_errors)
    with path.open("a") as handle:
        handle.write(json.dumps(entry) + "\n")


def _measured_receipt(
    measured: install_wait.Measurement,
    repos: list[Path],
    heads: dict[str, str],
    outcomes: list[Outcome],
    init: bool | None,
) -> dict[str, Any]:
    revisions: dict[str, str] = {}
    urls: dict[str, str] = {}
    try:
        after = _commits(repos)
        for outcome in outcomes:
            repo = outcome.repo
            name = str(repo)
            if (
                init is True
                and outcome.decision in {Decision.UP_TO_DATE, Decision.REINSTALL}
                and heads.get(name)
                and after.get(name) == heads[name]
                and is_clean(repo)
            ):
                revisions[name] = heads[name]
            urls[name] = install_wait.repository_url(repo)
    except (OSError, ValueError, RuntimeError):
        revisions.clear()
    record = measured.record()
    record.update(revisions=revisions, repository_urls=urls)
    if not revisions:
        record["missing"].append("stable_installed_revision")
    return record


def run_sweep(python: str, root: Path, repos: list[Path], notify: str) -> list[Outcome]:
    measured = install_wait.Measurement()
    _errors.clear()
    tell = partial(_tell, notify, root)
    notified = load_notified()
    outcomes: list[Outcome] = []
    with measured.step("repositories"):
        before = _commits(repos)
        for repo in repos:
            decision = decide(repo)
            if decision in NOTIFY_ON:
                _notify_once(notified, tell, str(repo), decision.value, notice_text(repo, decision))
            elif decision is not Decision.FETCH_FAILED:
                notified.pop(str(repo), None)
            outcome = Outcome(repo, decision, decision is Decision.REINSTALL and fast_forward(repo))
            _count_failures(notified, tell, outcome)
            outcomes.append(outcome)
        heads = _commits(repos)
        moved = runtime_moved(repos, before, heads)
    with measured.step("packages"):
        refreshed = refresh_packages(python, repos)
    with measured.step("install_and_rules"):
        token = _measurement.set(measured)
        try:
            init = False if refreshed is False else reinstall_once(python, root, bool(refreshed) or moved)
        finally:
            _measurement.reset(token)
    if init is False:
        _notify_once(notified, tell, INIT_KEY, "failed", INIT_FAILED)
    else:
        if init:
            notified.pop(INIT_KEY, None)
        save_seen(heads)
    save_notified(notified)
    receipt = _measured_receipt(measured, repos, heads, outcomes, init)
    log_run(outcomes, init, receipt)
    try:
        install_wait.publish({**receipt, "init": init}, repos, _log_path())
    except (OSError, ValueError, RuntimeError):
        print("hourly install receipt unavailable")
    return outcomes


def refresh_packages(python: str, repos: list[Path]) -> bool | None:
    from hooks.config import AGENTIHOOKS_HOME
    from scripts import workspace_packages

    try:
        changed = workspace_packages.refresh(python, repos, AGENTIHOOKS_HOME / "workspace-packages.json")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        _succeeded("workspace package records", subprocess.CompletedProcess([], 1, "", str(exc)))
        return False
    return True if changed else None


def _notify_once(notified: dict[str, str], tell: Callable[[str], bool], key: str, state: str, text: str) -> None:
    if notified.get(key) == state:
        return
    notified.pop(key, None)
    if tell(text):
        notified[key] = state


def _count_failures(notified: dict[str, str], tell: Callable[[str], bool], outcome: Outcome) -> None:
    """Tell once of a clone whose fetch or fast-forward failed STUCK_AFTER sweeps in a row, so a short outage of the
    network stays quiet; a notice nobody took keeps the count where the next sweep tries it again."""
    key = f"{outcome.repo} update"
    wanted = outcome.decision in (Decision.FETCH_FAILED, Decision.REINSTALL)
    if not wanted or outcome.forwarded:
        notified.pop(key, None)
        return
    count = int(notified.get(key, "0")) + 1
    if count != STUCK_AFTER or tell(stuck_text(outcome.repo)):
        notified[key] = str(count)


def _seen_path() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "reinstall-seen.json"


def _commits(repos: list[Path]) -> dict[str, str]:
    return {str(repo): _git(repo, "rev-parse", "HEAD").stdout.strip() for repo in repos}


def load_seen() -> dict[str, str]:
    try:
        return json.loads(_seen_path().read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_seen(commits: dict[str, str]) -> None:
    path = _seen_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(commits, indent=2))


def non_runtime(path: str) -> bool:
    """A path no install acts on and no profile home is built from."""
    return path.startswith(NON_RUNTIME) or ("/" not in path and path.endswith(".md") and path != "CLAUDE.md")


def _acts_on(repo: Path, old: str, new: str) -> bool:
    if old == new:
        return False
    listed = _git(repo, "diff", "--name-only", old, new)
    return listed.returncode != 0 or not all(map(non_runtime, listed.stdout.splitlines()))


def runtime_moved(repos: list[Path], before: dict[str, str], heads: dict[str, str]) -> bool:
    """Whether a clone holds a change an install acts on since the heads the last finished install saw, moved by
    this sweep's fast-forward or by anyone else; the first sweep ever compares with the heads it started from, and a
    change git cannot list counts as one."""
    seen = load_seen()
    if seen and seen.keys() != heads.keys():
        return True
    return any(_acts_on(repo, seen.get(str(repo)) or before[str(repo)], heads[str(repo)]) for repo in repos)


def _pending_path() -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "reinstall-pending"


def reinstall_once(python: str, root: Path, forwarded: bool) -> bool | None:
    """One init and one rules refresh, which builds the profile homes; a failed one stays pending for the next sweep."""
    pending = _pending_path()
    if not forwarded and not pending.exists():
        return None
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.touch()
    if not (run_init(python, root) and refresh_rules(python, root)):
        return False
    pending.unlink()
    return True


def _scheduler() -> "Scheduler":
    from scripts.scheduler import Scheduler

    return Scheduler()


def _live(scheduler: "Scheduler") -> list[dict[str, Any]]:
    records = scheduler.records()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return [entry for entry in records if entry["owner"] == UNIT and entry["state"] in LIVE]  # pyright: ignore[reportUnknownVariableType]


def scheduled(scheduler: "Scheduler") -> list[str]:
    return [str(entry["id"]) for entry in _live(scheduler)]


def swept(repo: Path) -> bool:
    """Whether repo is the checkout this code runs from and the hourly sweep looks after it; while the scheduler does
    not answer, a sweep that finished on this machine before counts."""
    from scripts import tool_deps
    from scripts.events import state

    if repo.resolve() != tool_deps.SOURCE:
        return False
    try:
        roots = [json.loads(entry["payload"])["root"] for entry in _live(_scheduler())]
    except state.unavailable():
        return str(tool_deps.SOURCE) in load_seen()
    return any(Path(root).resolve() == tool_deps.SOURCE for root in roots)


def install_timer(python: str, root: str) -> str:
    return _schedule(python, root)


def _schedule(python: str, root: str) -> str:
    from scripts.events import state
    from scripts.scheduler.service import ensure_running
    from scripts.swarm.store import child_environ

    try:
        swarm = os.environ.get("AGENTIHOOKS_SWARM")
        notify = _given(os.environ.get(NOTIFY_ENV) or "") or (f"master@{swarm}" if swarm else "")
        from hooks.config import AGENTIHOOKS_HOME

        payload = json.dumps({"python": python, "root": root, "notify": notify, "home": str(AGENTIHOOKS_HOME)})
        _scheduler().cron(owner=UNIT, payload=payload, expression=CRON, slot=sweep, replace=True)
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
        owned_launches.recorded(
            "hook-helper",
            lambda: subprocess.Popen(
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
            ),
            seconds=INSTALL_SECONDS,
        )
    except OSError as error:
        from hooks.common import log  # pyright: ignore[reportUnknownVariableType]

        log("fleet reinstall sweep failed to start", {"error": str(error)})  # pyright: ignore[reportUnknownVariableType]
