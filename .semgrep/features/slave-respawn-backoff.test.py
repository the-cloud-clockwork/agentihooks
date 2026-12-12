from scripts.swarm import seat_spawn


def _record_failure(seat: str, error: BaseException) -> None:
    return None


def _bad_bare_retry(seat: seat_spawn.Seat) -> str:
    # ruleid: feature-slave-respawn-backoff
    try:
        seat_spawn.place_seat("sw", None, None, None, seat, 0, dict)
    except seat_spawn.SeatFailed as failed:
        return f"slave spawn failed: {failed.error}"
    return "spawned"


def good_backoff(seat: seat_spawn.Seat) -> str:
    # ok: feature-slave-respawn-backoff
    try:
        seat_spawn.place_seat("sw", None, None, None, seat, 0, dict)
    except seat_spawn.SeatFailed as failed:
        _record_failure(seat.name, failed.error)
        return f"slave spawn failed: {failed.error}"
    return "spawned"
