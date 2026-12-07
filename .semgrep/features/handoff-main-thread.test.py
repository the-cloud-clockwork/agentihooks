# ruleid: feature-handoff-main-thread-guard
def directive(session_id, agent_id=""):
    marker = _marker(session_id, "prepare")
    marker.touch()
    return "HANDOFF PREPARATION"


# ok: feature-handoff-main-thread-guard
def directive(session_id, agent_id=""):
    if agent_id:
        return None
    marker = _marker(session_id, "prepare")
    marker.touch()
    return "HANDOFF PREPARATION"


def pretool(payload):
    # ruleid: feature-handoff-main-thread-forward
    return _recycle_directive(payload.get("session_id", ""))


def posttool(payload):
    # ok: feature-handoff-main-thread-forward
    return _recycle_directive(payload.get("session_id", ""), payload.get("agent_id", ""))


def _recycle_directive(session_id, agent_id=""):
    # ruleid: feature-handoff-main-thread-forward
    return directive(session_id)


def _recycle_directive(session_id, agent_id=""):
    # ok: feature-handoff-main-thread-forward
    return directive(session_id, agent_id=agent_id)
