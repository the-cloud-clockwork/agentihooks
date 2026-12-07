from scripts.routing import reservation

# ruleid: feature-quota-hook-slot-gate
held = reservation.current("claude", environ)

# ruleid: feature-quota-hook-slot-gate
logins = reservation.other_logins_for_worker("claude", environ)

# ruleid: feature-quota-hook-slot-gate
floor = reservation.LOWEST

# ruleid: feature-quota-hook-slot-gate
from scripts.routing.reservation import Reservation

# ok: feature-quota-hook-slot-gate
gate = reservation.slot_gate("claude", environ)

# ok: feature-quota-hook-slot-gate
line = 100 - reservation.WORKER_WEEK_LEFT
