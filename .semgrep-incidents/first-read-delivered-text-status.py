class DeliveredText:
    def _failed(self, part: str) -> bool:
        # ruleid: first-read-delivered-text-status
        return _status(part) not in (None, 0)


class TransportRecord:
    def _failed(self, part: dict[str, int]) -> bool:
        # ok: first-read-delivered-text-status
        return part.get("exit_code") not in (None, 0)


def _status(part: str) -> int | None:
    return None
