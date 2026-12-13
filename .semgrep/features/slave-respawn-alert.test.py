from typing import Any

RAISED, TOLD = "raised", "told"


def _raise(seat: str) -> str:
    return ""


def _close(seat: str) -> str:
    return ""


class Bad:
    # ruleid: feature-slave-respawn-alert
    def _alert(self, record: dict[str, Any], seat: str) -> None:
        errors = {RAISED: _raise(seat)}
        record.update({flag: True for flag in errors})

    # ruleid: feature-slave-respawn-alert
    def _settle(self, records: dict[str, dict[str, Any]]) -> None:
        for seat in sorted(records):
            errors = {RAISED: _close(seat)}
            records[seat].update({flag: False for flag in errors})


class Good:
    # ok: feature-slave-respawn-alert
    def _alert(self, record: dict[str, Any], seat: str) -> None:
        errors = {RAISED: _raise(seat)}
        record.update({flag: not error for flag, error in errors.items()})

    # ok: feature-slave-respawn-alert
    def _settle(self, records: dict[str, dict[str, Any]]) -> None:
        for seat in sorted(records):
            errors = {RAISED: _close(seat)}
            records[seat].update({flag: bool(error) for flag, error in errors.items()})
