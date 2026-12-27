from scripts.routing import reservation

# ruleid: feature-quota-hook-slot-gate
held = reservation.current("claude", environ)

# ruleid: feature-quota-hook-slot-gate
logins = reservation.other_logins_for_worker("claude", environ)

# ruleid: feature-quota-hook-slot-gate
floor = reservation.LOWEST

# ruleid: feature-quota-hook-slot-gate
from scripts.routing.reservation import Reservation

# ruleid: feature-quota-hook-slot-gate
open_ = reservation.reached(70.0, 1)

# ruleid: feature-quota-hook-slot-gate
from scripts.routing.reservation import current

# ruleid: feature-quota-hook-slot-gate
from scripts.routing.reservation import ceiling

# ok: feature-quota-hook-slot-gate
gate = reservation.slot_gate("claude", environ)

# ok: feature-quota-hook-slot-gate
line = 100 - reservation.WORKER_WEEK_LEFT


# ruleid: feature-quota-live-slot-gate
def main(argv: list[str] | None = None) -> int:
    rows = _claude(False, 60) + _codex(100)
    print(rows)
    return 0


# ok: feature-quota-live-slot-gate
def main(argv: list[str] | None = None) -> int:
    rows = _claude(False, 60) + _codex(100)
    gates = {harness: reservation.slot_gate(harness, environ) for harness in HARNESSES}
    rows = with_slot_gate(rows, gates, 100)
    print(rows)
    return 0
