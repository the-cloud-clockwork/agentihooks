from typing import Any


# ruleid: hive-settle-without-release
def settle(store: Any, hive: str, host: Any) -> Any:
    _recover(store, hive, 0, [], host)
    return "recovered"


# ok: hive-settle-without-release
def settle(store: Any, hive: str, host: Any) -> Any:
    _recover(store, hive, 0, [], host)

    def finish() -> None:
        release(store, hive, host, settled=[])

    finish()


def _remote_gone_reason(runtime: Any, agent: Any) -> str:
    # ruleid: dead-hosted-pane-kept
    if runtime.observe(agent).state == "exited":
        return "gone"
    return ""


def _remote_gone_reason(runtime: Any, agent: Any) -> str:
    # ok: dead-hosted-pane-kept
    if runtime.observe(agent).state in {"dead", "exited"}:
        return "gone"
    return ""


def verdict(pane: str, heartbeat: Any, wait: Any, now: int) -> str:
    # ruleid: dead-pane-verdict-working
    if pane not in READY:
        return WORKING
    return IDLE


def verdict(pane: str, heartbeat: Any, wait: Any, now: int) -> str:
    if pane == "dead":
        return "dead"
    # ok: dead-pane-verdict-working
    if pane not in READY:
        return WORKING
    return IDLE
