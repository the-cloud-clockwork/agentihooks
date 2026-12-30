"""Master fallback tick: a small loop on the master hive, waiting a minute on the agentihooks scheduler between passes,
that starts a new master for a swarm that has had no live master for AGENTIHOOKS_MASTER_FALLBACK_MINUTES (default 20),
whether or not the main tick runs. Each pass first runs the critical no master watch of master_critical over every
watched swarm, each in its own try, which forces master up for a running swarm whose front door seat has had no bound
master for thirty minutes; the twenty minute start leaves a critical swarm to it. It reads the swarm's master records,
the local live agent names plus names in live hive reports and, for a swarm whose master retired, its ledger tasks, and acts only through agentihooks
swarm master up, run through this interpreter with the user's bin folder on PATH so the systemd service finds every
command a launch runs."""

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeGuard

from scripts.hive import registry
from scripts.hive.reports import key
from scripts.inbox.seats import seat_address
from scripts.storage.errors import StoreError
from scripts.swarm import master_critical, master_move, master_start
from scripts.swarm.store import MASTER

MINUTES = "AGENTIHOOKS_MASTER_FALLBACK_MINUTES"
SWARMS = "AGENTIHOOKS_MASTER_FALLBACK_SWARMS"
DEFAULT_MINUTES = 20.0
INTERVAL_S = 60
PASS_TIMEOUT_S = 50
SYSTEMCTL_TIMEOUT_S = 60
MODULE = "scripts.swarm.master_fallback"
UNIT = "agentihooks-master-fallback"
STATE = Path.home() / ".agentihooks" / "master-fallback.json"
QUIET = ("stopped", "stopping")


def minutes(environ: Mapping[str, str]) -> float:
    """The minutes a swarm may go without a live master before the fallback starts one."""
    return float(environ.get(MINUTES) or DEFAULT_MINUTES)


def swarms(environ: Mapping[str, str]) -> list[str]:
    """The swarm slugs this fallback watches."""
    return [slug.strip() for slug in environ.get(SWARMS, "").split(",") if slug.strip()]


def master_live(store: Any, slug: str, live: set[str]) -> bool:
    """Whether any master of the swarm is live locally or named in a live hive report."""
    return any(agent.lane == "master" and agent.name in live for agent in store.agents(slug))


def step(slug: str, live: bool, now_ms: int, down_since: dict[str, int], limit_ms: int) -> bool:
    """Record the outage start and say whether the fallback must start a master now; a start restarts the wait."""
    if live:
        down_since.pop(slug, None)
        return False
    since = down_since.setdefault(slug, now_ms)
    if now_ms - since < limit_ms:
        return False
    down_since[slug] = now_ms
    return True


def start(slug: str) -> int:
    """Start a new master the same way the operator does from a terminal, in its own session so a timed out pass
    never cuts the launch short; returns the launch process id."""
    return subprocess.Popen(master_up(slug, "--new"), start_new_session=True, env=launch_env(os.environ)).pid


def master_up(slug: str, choice: str) -> list[str]:
    """agentihooks swarm SLUG master up CHOICE through this interpreter, so no service PATH can miss the command."""
    return [sys.executable, "-P", "-m", "scripts.install", "swarm", slug, "master", "up", choice]


def launch_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The environment for a master launch: the user's bin folder and this interpreter's ahead of the service PATH,
    so the herdr and agent commands a launch runs resolve under systemd."""
    folders = (str(Path.home() / ".local" / "bin"), str(Path(sys.executable).parent), environ.get("PATH", ""))
    return {**environ, "PATH": os.pathsep.join(folders)}


def force(slug: str, at: int) -> int:
    """Start the forced master up of a critical swarm in its own session, whose runner records its own outcome;
    returns the runner process id."""
    return subprocess.Popen([sys.executable, "-P", "-m", MODULE, "force", slug, str(at)], start_new_session=True).pid


def forced(slug: str, at: int, environ: Mapping[str, str]) -> None:
    """Run master up --replace for a critical swarm, bounded above the launch ceiling, and record its exit status and
    last output against the forced start made at `at`; a launch error that carries output logs what the launch
    printed first, and a record that Redis or the record lock refuses is printed instead, and the pass fails that
    start at its next retry."""
    from scripts.swarm.store import connect  # pyright: ignore[reportUnknownVariableType]

    try:
        done = subprocess.run(
            master_up(slug, "--replace"),
            capture_output=True,
            text=True,
            timeout=master_critical.RUNNER_BOUND_S,
            env=launch_env(environ),
            check=False,
        )
        code, output = done.returncode, f"{done.stdout}\n{done.stderr}"
    except (OSError, subprocess.SubprocessError) as error:
        printed = carried(error)
        if printed:
            print(json.dumps({"swarm": slug, "forced_at": at, "printed": printed}), flush=True)
        code, output = -1, f"{type(error).__name__}: {error}"
    try:
        store: Any = connect()
        line = master_critical.ended(store, slug, at, code, output, int(time.time() * 1000))
    except StoreError as error:
        line = json.dumps({"swarm": slug, "forced_at": at, "error": f"{type(error).__name__}: {error}"})
    print(line)


def carried(error: BaseException) -> str:
    """The output a launch error carries from what the launch printed before it ended, decoded, or empty; a timeout
    carries bytes even when the launch ran in text mode."""
    parts = (getattr(error, "stdout", None), getattr(error, "stderr", None))
    printed = [part.decode(errors="replace") if isinstance(part, bytes) else part for part in parts if part]
    return "\n".join(printed).strip()


def critical(store: Any, ledger: Any, environ: Mapping[str, str], live: set[str], now_ms: int) -> list[str]:
    """The critical no master watch over every watched swarm, each in its own try so one swarm's error never stops
    another's watch; stamps each swarm's watch beat, drops the beat of every swarm it no longer watches, and returns
    one line per state change, forced start and error."""
    lines: list[str] = []
    watched = swarms(environ)
    for slug in watched:
        error = ""
        try:
            lines += master_critical.watch(store, ledger, slug, live, now_ms, environ, force)
        except Exception as failure:
            error = f"{type(failure).__name__}: {failure}"
            lines.append(json.dumps({"swarm": slug, "error": error}))
        master_critical.beat(store, slug, now_ms, error)
    master_critical.unwatch(store, watched)
    return lines


def halted(store: Any, environ: Mapping[str, str], now_ms: int, error: str) -> list[str]:
    """Stamp the watch beat of every watched swarm with a hive report error, so status names it as a master watch
    finding, and return one line per swarm."""
    lines: list[str] = []
    watched = swarms(environ)
    for slug in watched:
        master_critical.beat(store, slug, now_ms, error)
        lines.append(json.dumps({"swarm": slug, "error": error}))
    master_critical.unwatch(store, watched)
    return lines


class HiveReportError(ValueError):
    """A stored hive report the master fallback cannot read as an object listing its names as strings."""


def report_names(hive: str, raw: bytes | str) -> list[str]:
    """The names one stored hive report lists, raising HiveReportError for invalid JSON, a report that is not an
    object, or names that are not a list of strings."""
    try:
        report: object = json.loads(raw)
    except ValueError as failure:
        raise HiveReportError(f"hive {hive} report is not JSON: {type(failure).__name__}: {failure}") from failure
    if not is_object(report):
        raise HiveReportError(f"hive {hive} report is not an object listing names: {report!r}")
    listed = report.get("names")
    if not is_strings(listed):
        raise HiveReportError(f"hive {hive} reported names that are not a list of strings: {listed!r}")
    return listed


def is_object(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded JSON value is an object."""
    return isinstance(value, dict)


def is_strings(value: object) -> TypeGuard[list[str]]:
    """Whether a decoded JSON value is a list of strings."""
    return is_list(value) and all(isinstance(item, str) for item in value)


def is_list(value: object) -> TypeGuard[list[object]]:
    """Whether a decoded JSON value is a list."""
    return isinstance(value, list)


class CheckedReports:
    """Live hive reports whose names read every stored report in the hive index and refuse a malformed one, naming
    the hive."""

    def __init__(self, redis: Any) -> None:
        self.redis = redis

    def names(self) -> set[str]:
        found: set[str] = set()
        hives: list[str] = registry.hive_state.index(self.redis)  # pyright: ignore[reportUnknownMemberType]
        for hive in hives:
            raw = self.redis.get(key(hive))
            if raw:
                found.update(report_names(hive, raw))
        return found


def check(
    store: Any,
    environ: Mapping[str, str],
    live_names: Callable[[], set[str]],
    now_ms: int,
    down_since: dict[str, int],
    launch: Callable[[str], int] = start,
) -> list[str]:
    """One fallback pass over every watched swarm; returns one line per master it started. The window runs from the later
    of the last live sighting and the last beat of the front door master's own hooks, so a slow master that still
    reports keeps its seat, and the start itself takes the seat from the silent master before it places another."""
    from scripts.swarm_v2 import stand_in

    limit_ms, live = int(minutes(environ) * 60 * 1000), live_names()
    lines: list[str] = []
    for slug in swarms(environ):
        if store.config(slug).state in QUIET or master_critical.active(store, slug):
            down_since.pop(slug, None)
            continue
        if slug in down_since:
            down_since[slug] = max(down_since[slug], min(master_move.reported_at(store, slug), now_ms))
        config = store.config(slug)
        home = stand_in.home(store, config)
        hive = registry.show(store.redis, home) if home else None
        beating = hive is not None and registry.live(hive, now_ms) and not stand_in.current(store.redis, slug).state
        wait_ms = config.master_move_grace * 1000 if beating else limit_ms
        empty = stand_in.front_empty(store, config, live, now_ms) if beating else None
        has_master = master_live(store, slug, live)
        if empty is not None and stand_in.candidate(store, config, now_ms) is None:
            has_master = any(
                agent.lane == MASTER
                and agent.seat in ("", seat_address(slug, MASTER))
                and agent.state != "finished"
                and now_ms - (agent.launched_at or agent.started_at) < master_start.deadline_ms(agent)
                for agent in store.agents(slug)
            )
            if not has_master:
                down_since.setdefault(slug, empty.since)
        if step(slug, has_master, now_ms, down_since, wait_ms):
            code = launch(slug)
            lines.append(json.dumps({"swarm": slug, "master_up": code, "at": now_ms}))
    return lines


def run(environ: Mapping[str, str]) -> None:
    """Run one fallback pass a minute, each in its own process with a hard timeout, so a hung herdr or Redis call
    can never stop the loop; the wait between passes is bounded the same way."""
    from scripts.scheduler import process_timer

    while True:
        try:
            subprocess.run([sys.executable, "-P", "-m", MODULE, "pass"], check=False, timeout=PASS_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            print(json.dumps({"error": f"pass timed out after {PASS_TIMEOUT_S}s"}), flush=True)
        process_timer.wait(INTERVAL_S, timeout=2 * INTERVAL_S)


def pass_once(environ: Mapping[str, str], state: Path = STATE) -> None:
    """One fallback pass: run the critical no master watch first, then start a master where the window ran out and
    save the outage starts. A malformed hive report halts the pass with a watch error on every watched swarm, so no
    master is started from local names alone."""
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.store import connect  # pyright: ignore[reportUnknownVariableType]

    down_since = load(state)
    try:
        runtime: Any = HerdrRuntime()
        store: Any = connect()
        runtime.hive = CheckedReports(store.redis)
        now_ms = int(time.time() * 1000)
        try:
            live = runtime.live_names()
        except HiveReportError as failure:
            for line in halted(store, environ, now_ms, f"hive reports unreadable: {failure}"):
                print(line, flush=True)
            return
        for line in critical(store, LedgerClient(), environ, live, now_ms):
            print(line, flush=True)
        for line in check(store, environ, runtime.live_names, now_ms, down_since, start):
            print(line, flush=True)
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(down_since))
    except Exception as error:
        print(json.dumps({"error": f"{type(error).__name__}: {error}"}), flush=True)


def load(state: Path) -> dict[str, int]:
    """The outage start per swarm the last pass saw, empty when no pass has saved one."""
    return json.loads(state.read_text()) if state.exists() else {}


def unit_text(python: str, repo: str, environ: Mapping[str, str]) -> str:
    """The systemd user service that keeps the fallback loop running on the master hive."""
    return (
        "[Unit]\nDescription=agentihooks master fallback tick\n\n"
        "[Service]\n"
        f"WorkingDirectory={repo}\n"
        f"Environment={SWARMS}={environ.get(SWARMS, '')}\n"
        f"Environment={MINUTES}={minutes(environ):g}\n"
        f'ExecStart="{python}" -P -m scripts.swarm.master_fallback run\n'
        "Restart=always\nRestartSec=10\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def install(environ: Mapping[str, str]) -> Path:
    """Write and start the fallback service for the current user, retiring the timer an earlier install wrote."""
    repo = str(Path(__file__).resolve().parents[2])
    folder = Path.home() / ".config" / "systemd" / "user"
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"], check=False, timeout=SYSTEMCTL_TIMEOUT_S
    )
    (folder / f"{UNIT}.timer").unlink(missing_ok=True)
    path = folder / f"{UNIT}.service"
    path.write_text(unit_text(sys.executable, repo, environ))
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=SYSTEMCTL_TIMEOUT_S)
    subprocess.run(["systemctl", "--user", "enable", f"{UNIT}.service"], check=True, timeout=SYSTEMCTL_TIMEOUT_S)
    subprocess.run(["systemctl", "--user", "restart", f"{UNIT}.service"], check=True, timeout=SYSTEMCTL_TIMEOUT_S)
    return path


def main(argv: list[str]) -> None:
    """run keeps the loop going, pass makes one pass, force SLUG AT runs one forced master up, install writes and
    starts the service."""
    if argv == ["install"]:
        print(install(os.environ))
        return
    if argv == ["pass"]:
        pass_once(os.environ)
        return
    if argv[:1] == ["force"]:
        forced(argv[1], int(argv[2]), os.environ)
        return
    run(os.environ)


if __name__ == "__main__":
    main(sys.argv[1:])
