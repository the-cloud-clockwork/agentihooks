import subprocess

_resumes: list[subprocess.Popen[bytes]] = []


def busy() -> bool:
    """Whether a resume order process this hive started is still running."""
    return any(process.poll() is None for process in _resumes)


def track(process: subprocess.Popen[bytes]) -> None:
    """Keep a resume order process this hive started, dropping the ones that ended, so busy holds the restart."""
    _resumes[:] = [*(running for running in _resumes if running.poll() is None), process]
