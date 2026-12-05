import threading
import time
from collections.abc import Mapping

from scripts import master_claude_login
from scripts.openbao_kv import from_env

RETRY_SECONDS = 60.0
CACHE_SECONDS = 300.0
_snapshot: tuple[float, dict[int, str]] = (0.0, {})


def refresh(environ: Mapping[str, str]) -> None:
    global _snapshot

    offered = dict[int, str]()
    bao = from_env(environ)
    if bao is not None and not master_claude_login.unusable():
        for number in master_claude_login.numbers():
            copy = master_claude_login.stored(bao, number)
            if copy.get("grant") and (account := master_claude_login.login_account(number, copy)):
                offered[number] = account
    _snapshot = (time.monotonic(), offered)


def logins(now: float | None = None) -> dict[int, str]:
    now = time.monotonic() if now is None else now
    refreshed_at, offered = _snapshot
    return dict(offered) if now - refreshed_at < CACHE_SECONDS else {}


def start(
    environ: Mapping[str, str], worker: threading.Thread | None, attempted_at: float, now: float | None = None
) -> tuple[threading.Thread | None, float]:
    now = time.monotonic() if now is None else now
    if worker is not None and worker.is_alive():
        return worker, attempted_at
    if now - attempted_at < RETRY_SECONDS or master_claude_login.unusable() or from_env(environ) is None:
        return worker, attempted_at
    worker = threading.Thread(target=refresh, args=(environ,), daemon=True)
    worker.start()
    return worker, now
