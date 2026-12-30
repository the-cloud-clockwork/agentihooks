from typing import Any

REQUEST_TIMEOUT = 10
WRITE_TIMEOUT = 40
EXPORT_TIMEOUT = 30


def plain_limit() -> Any:
    def request(slug: str, ops: list[dict[str, Any]] | None = None, timeout: float | None = None) -> float:
        if timeout is None:
            # ruleid: feature-ledger-whole-read-export-limit
            timeout = REQUEST_TIMEOUT if ops is None else WRITE_TIMEOUT
        return timeout

    return request


def export_limit() -> Any:
    def request(slug: str, ops: list[dict[str, Any]] | None = None, timeout: float | None = None) -> float:
        if timeout is None:
            # ok: feature-ledger-whole-read-export-limit
            timeout = EXPORT_TIMEOUT if ops is None else WRITE_TIMEOUT
        return timeout

    return request
