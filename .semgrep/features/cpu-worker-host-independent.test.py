import subprocess
from multiprocessing import get_context
from multiprocessing.process import BaseProcess

from scripts.tick.cpu_worker import serve


def replaying_main() -> BaseProcess:
    context = get_context("spawn")
    # ruleid: feature-cpu-worker-host-independent
    return context.Process(target=serve, args=())


def imported_process() -> BaseProcess:
    from multiprocessing import Process

    # ruleid: feature-cpu-worker-host-independent
    return Process(target=serve, args=())


def isolated_entrypoint() -> subprocess.Popen[bytes]:
    # ok: feature-cpu-worker-host-independent
    return subprocess.Popen(["python", "-c", "from scripts.tick.cpu_worker import serve"])
