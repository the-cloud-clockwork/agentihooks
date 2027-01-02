"""Live check that the running install carries the doctrine canary cases: they lie in the package beside the runner,
each one loads, and the stand ins they start are there. No session starts and no model is asked."""

from pathlib import Path


def carried() -> bool:
    """Whether the folder the command reads is inside its own package and holds every file a play needs."""
    from scripts.doctrine import canary
    from scripts.doctrine.canary_case import CanaryError, load_all

    if not canary.CASES.is_relative_to(Path(canary.__file__).resolve().parent):
        return False
    try:
        load_all(canary.CASES)
    except CanaryError:
        return False
    return all((canary.CASES / stub).is_file() for stub in (canary.BROWSER, canary.HANDOFF))
