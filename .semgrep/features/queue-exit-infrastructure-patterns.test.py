import re

INFRASTRUCTURE = re.compile(
    # ok: feature-queue-exit-infrastructure-patterns-in-one-place
    r"The runner has lost communication with the server\."
)
STALE_GROUP = re.compile(
    # ok: feature-queue-exit-infrastructure-patterns-in-one-place
    r"queue group is no longer current"
)


def _stale(text: str) -> bool:
    # ruleid: feature-queue-exit-infrastructure-patterns-in-one-place
    return "queue group is no longer current" in text


def _canceled(text: str) -> bool:
    # ruleid: feature-queue-exit-infrastructure-patterns-in-one-place
    return bool(re.fullmatch(r"The operation was canceled\.", text))


def _exited(text: str) -> bool:
    # ok: feature-queue-exit-infrastructure-patterns-in-one-place
    return "Process completed with exit code 1." in text
