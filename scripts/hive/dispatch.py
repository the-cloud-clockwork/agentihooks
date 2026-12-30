import subprocess
from collections.abc import Iterator
from contextlib import contextmanager

_resumes: list[subprocess.Popen[bytes]] = []
_launches: list[object] = []


def busy() -> bool:
    """Whether a lane launch in this process or a resume order process this hive started is still running."""
    return bool(_launches) or any(process.poll() is None for process in _resumes)


@contextmanager
def launching() -> Iterator[None]:
    """Mark a lane launch as running in this process, so busy holds the restart until it ends."""
    mark = object()
    _launches.append(mark)
    try:
        yield
    finally:
        _launches.remove(mark)


def track(process: subprocess.Popen[bytes]) -> None:
    """Keep a resume order process this hive started, dropping the ones that ended, so busy holds the restart."""
    _resumes[:] = [*(running for running in _resumes if running.poll() is None), process]
