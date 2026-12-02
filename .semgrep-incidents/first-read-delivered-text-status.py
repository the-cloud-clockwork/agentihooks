def _failed_bad(part: str) -> bool:
    # ruleid: first-read-delivered-text-status
    return _status(part) not in (None, 0)


def _failed_good(part: dict[str, int]) -> bool:
    # ok: first-read-delivered-text-status
    return part.get("exit_code") not in (None, 0)


def _status(part: str) -> int | None:
    return None
