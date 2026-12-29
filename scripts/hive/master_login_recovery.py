import signal
import threading
from collections.abc import Mapping
from time import monotonic
from types import FrameType

from scripts import master_claude_login, master_login_history, openbao_kv
from scripts.hive import refused_logins, scope

RETRY_SECONDS = 60.0
CACHE_SECONDS = 300.0
HOLD_SECONDS = 600.0
STOP_SECONDS = 80.0
_passes: list[threading.Thread] = []
_snapshot: tuple[float, dict[int, str]] = (0.0, {})
_told: set[str] = set()
due = threading.Event()


_recorder = master_login_history.Recorder()


def refresh(environ: Mapping[str, str]) -> None:
    global _snapshot

    offered = dict[int, str]()
    refused = dict[int, tuple[str, str]]()
    bao = openbao_kv.from_env(environ)
    if bao is not None:
        for number in master_claude_login.numbers():
            copy = master_claude_login.stored(bao, number)
            if copy.get("grant") and (account := master_claude_login.login_account(number, copy)):
                offered[number] = account
                if master_claude_login.marked(copy):
                    refused[number] = (account, copy[master_claude_login.REFUSED])
    _snapshot = (monotonic(), offered)
    master_claude_login.tend_all(environ)
    if bao is not None:
        master_claude_login.share_history(bao)
    _tell(refused)
    _tell_unplaced(offered)
    refused_logins.probe(environ, offered)


def _tell(refused: Mapping[int, tuple[str, str]]) -> None:
    """Tell the front door seat of every running swarm, once, of each stored login whose renewal key the service
    refused; a login counts as told once every running swarm, at least one, got its item. The mark stands in the
    record every machine reads, so a hive member, whose items the inbox relay refuses, leaves the telling to the
    hive that is none."""
    from scripts.routing import login_expiry, login_schedule

    waiting = {number: found for number, found in refused.items() if found[1] not in _told}
    if not waiting or scope.member():
        return
    slugs = login_schedule.running()
    for number, (account, marked) in waiting.items():
        if slugs and all([login_expiry.warn_refused(slug, number, account, marked) for slug in slugs]):
            _told.add(marked)


def _tell_unplaced(offered: Mapping[int, str]) -> None:
    """Tell the front door seat of every running swarm, once, of each login the keeper of this machine kept beside a
    slot because it had no place in the record. A hive member names it on its error output alone."""
    from scripts.routing import login_expiry, login_schedule

    found = [
        (number, path) for number in master_claude_login.numbers() for path in master_claude_login.unplaced(number)
    ]
    waiting = [(number, path) for number, path in found if str(path) not in _told]
    if not waiting or scope.member():
        return
    slugs = login_schedule.running()
    for number, path in waiting:
        account = offered.get(number, "")
        if slugs and all([login_expiry.warn_unplaced(slug, number, account, path) for slug in slugs]):
            _told.add(str(path))


def logins(now: float | None = None) -> dict[int, str]:
    now = monotonic() if now is None else now
    refreshed_at, offered = _snapshot
    return dict(offered) if now - refreshed_at < CACHE_SECONDS else {}


def start(
    environ: Mapping[str, str], worker: threading.Thread | None, attempted_at: float, now: float | None = None
) -> tuple[threading.Thread | None, float]:
    for number in master_claude_login.numbers():
        _recorder.beat(master_claude_login.root(number))
    now = monotonic() if now is None else now
    if worker is not None and worker.is_alive():
        return worker, attempted_at
    waits = now - attempted_at < RETRY_SECONDS and not due.is_set()
    if waits or openbao_kv.from_env(environ) is None:
        return worker, attempted_at
    due.clear()
    worker = threading.Thread(target=refresh, args=(environ,), daemon=True)
    _passes[:] = [worker]
    worker.start()
    return worker, now


def running(worker: threading.Thread | None, attempted_at: float) -> bool:
    """Whether a keeper pass runs that a restart must wait for: it may have sent a renewal key, which works once, so
    ending it loses the login. A pass older than ``HOLD_SECONDS`` hangs and holds nothing."""
    return worker is not None and worker.is_alive() and monotonic() - attempted_at < HOLD_SECONDS


def outlive_stop() -> None:
    """Let a stop of the service end this process only after a running keeper pass, ``STOP_SECONDS`` at most."""

    def stop(number: int, frame: FrameType | None) -> None:
        # Important operator order. Do not change. Nothing of ours may stop a login renewal while it runs: a key sent
        # twice makes Claude revoke the whole login.
        for worker in _passes:
            worker.join(STOP_SECONDS)
        raise SystemExit(128 + number)

    signal.signal(signal.SIGTERM, stop)
