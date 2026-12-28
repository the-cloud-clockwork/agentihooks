# ruleid: hive-settle-without-release
def settle(store, hive, host):
    _recover(store, hive, 0, [], host)
    return "recovered"


# ok: hive-settle-without-release
def settle(store, hive, host):
    _recover(store, hive, 0, [], host)

    def finish():
        release(store, hive, host, settled=[])

    finish()


def _remote_gone_reason(runtime, agent):
    # ruleid: dead-hosted-pane-kept
    if runtime.observe(agent).state == "exited":
        return "gone"
    return ""


def _remote_gone_reason(runtime, agent):
    # ok: dead-hosted-pane-kept
    if runtime.observe(agent).state in {"dead", "exited"}:
        return "gone"
    return ""


def verdict(pane, heartbeat, wait, now):
    # ruleid: dead-pane-verdict-working
    if pane not in READY:
        return WORKING
    return IDLE


def verdict(pane, heartbeat, wait, now):
    if pane == "dead":
        return "dead"
    # ok: dead-pane-verdict-working
    if pane not in READY:
        return WORKING
    return IDLE
