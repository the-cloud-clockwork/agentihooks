import asyncio
import io
import os
import signal
import subprocess
import tarfile
import tempfile
import zipfile


async def blocks_the_loop(path: str) -> None:
    # ruleid: sonar-blocking-file-call-in-async
    with tempfile.TemporaryFile() as file:
        file.write(b"")
    # ruleid: sonar-blocking-file-call-in-async
    with open(path) as text:
        text.read()
    # ok: sonar-blocking-file-call-in-async
    with open(path) as text:  # NOSONAR
        text.read()


async def leaves_the_loop_free() -> None:
    # ok: sonar-blocking-file-call-in-async
    with await asyncio.to_thread(tempfile.TemporaryFile) as file:
        file.write(b"")

    def write() -> None:
        # ok: sonar-blocking-file-call-in-async
        with tempfile.TemporaryFile() as inner:
            inner.write(b"")

    await asyncio.to_thread(write)


def opens_outside_a_loop(path: str) -> str:
    # ok: sonar-blocking-file-call-in-async
    with open(path) as text:
        return text.read()


def signals(process: "subprocess.Popen[bytes]") -> None:
    # ruleid: sonar-signal-sent
    os.kill(process.pid, signal.SIGKILL)
    # ruleid: sonar-signal-sent
    os.killpg(process.pid, signal.SIGTERM)
    # ok: sonar-signal-sent
    os.killpg(process.pid, signal.SIGCONT)  # NOSONAR
    # ok: sonar-signal-sent
    process.send_signal(signal.SIGTERM)


def addresses(host: str, port: int) -> list[str]:
    return [
        # ruleid: sonar-plain-http-address
        "http://lab",
        # ruleid: sonar-plain-http-address
        f"http://{host}:{port}/state",
        # ok: sonar-plain-http-address
        "http://lab",  # NOSONAR
        # ok: sonar-plain-http-address
        f"http://127.0.0.1:{port}/state",
        # ok: sonar-plain-http-address
        "http://localhost:8800",
        # ok: sonar-plain-http-address
        "https://lab",
        # ruleid: sonar-fixed-address
        "10.10.30.130",
        # ruleid: sonar-fixed-address
        "10.0.0.0/24",
        # ruleid: sonar-fixed-address
        "2606:4700:4700::1111",
        # ok: sonar-fixed-address
        "10.10.30.130",  # NOSONAR
        # ok: sonar-fixed-address
        "127.0.0.1",
        # ok: sonar-fixed-address
        "192.0.2.0/24",
        # ok: sonar-fixed-address
        "10:20:30",
    ]


def folders() -> list[str]:
    return [
        # ruleid: sonar-shared-temporary-folder
        "/tmp",
        # ruleid: sonar-shared-temporary-folder
        "/tmp/report",
        # ruleid: sonar-shared-temporary-folder
        os.environ.get("TMPDIR", ""),
        # ok: sonar-shared-temporary-folder
        "/tmp",  # NOSONAR: a private folder of the pod
        # ok: sonar-shared-temporary-folder
        "/tmpfs",
        # ok: sonar-shared-temporary-folder
        tempfile.mkdtemp(dir="/tmp"),
    ]


def archives(data: bytes) -> None:
    # ruleid: sonar-archive-expanded
    with tarfile.open(fileobj=io.BytesIO(data)) as packed:
        packed.getnames()
    # ruleid: sonar-archive-expanded
    zipfile.ZipFile(io.BytesIO(data)).extractall()
    # ok: sonar-archive-expanded
    with tarfile.open(fileobj=io.BytesIO(data)) as packed:  # NOSONAR: bounded below
        packed.getnames()


# ruleid: sonar-database-without-password
DATABASE = "postgresql://probe@db/probe"
# ok: sonar-database-without-password
WITHOUT_USER = "postgresql://db/probe"
# ruleid: sonar-password-word
OWNERS = {"PASSWORD": "job"}
# ok: sonar-password-word
NAMES = ("PASSWORD", "USER")
