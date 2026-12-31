from scripts.quick import member, root_cron

MASTER = "master"
REFUSAL = "refused"


def _seated(session_id: str | None, native: dict[str, object] | None = None) -> str | None:
    quick = member.find({})
    # ok: feature-session-root-cron-pass
    if quick is None:
        return None
    if quick.seat.seat != MASTER:
        return REFUSAL
    # ok: feature-session-root-cron-pass
    if native is not None and root_cron.named(native):
        return None
    return REFUSAL


class EveryMaster:
    def _seated(session_id: str | None, native: dict[str, object] | None = None) -> str | None:
        quick = member.find({})
        # ruleid: feature-session-root-cron-pass
        if quick.seat.seat == MASTER:
            return None
        return REFUSAL


class ByName:
    def _seated(session_id: str | None, native: dict[str, object] | None = None) -> str | None:
        # ruleid: feature-session-root-cron-pass
        if native is not None and str(native.get("prompt")).startswith(root_cron.NAME):
            return None
        return REFUSAL
