"""Runs the installed checkout action against a local git server that stalls or crawls, with no limit in the step, so
only the runner's own git settings can cut the download. It needs an Actions runner: run it through Proofs."""

import gzip
import os
import random
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

BYTES = 160_000
SLOW_BYTES_PER_SECOND = 2_000
Send = Callable[[BaseHTTPRequestHandler, bytes], None]


def git(*args: str) -> str:
    done = subprocess.run(["/usr/bin/git", *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def remote(tmp_path: Path) -> tuple[Path, str]:
    source, bare = tmp_path / "source", tmp_path / "server/owner/repo"
    git("init", "-q", str(source))
    (source / "data.bin").write_bytes(random.Random(1).randbytes(BYTES))
    git("-C", str(source), "add", "data.bin")
    identity = ("-c", "user.name=Proof", "-c", "user.email=proof@example.invalid")
    git("-C", str(source), *identity, "commit", "-q", "-m", "One file")
    git("clone", "-q", "--bare", str(source), str(bare))
    for key in ("uploadpack.allowFilter", "uploadpack.allowAnySHA1InWant", "http.receivepack"):
        git("-C", str(bare), "config", key, "true")
    return bare.parents[1], git("-C", str(source), "rev-parse", "HEAD")


@contextmanager
def serving(root: Path, send: Send) -> Generator[int]:
    """Serve the repositories below root over HTTP; send writes each pack large enough to hold the file."""

    class Handler(BaseHTTPRequestHandler):
        def answer(self) -> None:
            path, _, query = self.path.partition("?")
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            done = subprocess.run(
                ["/usr/bin/git", "http-backend"],
                input=body,
                capture_output=True,
                env={
                    "PATH": os.environ["PATH"],
                    "GIT_PROJECT_ROOT": str(root),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "REQUEST_METHOD": self.command,
                    "PATH_INFO": path,
                    "QUERY_STRING": query,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "CONTENT_LENGTH": str(len(body)),
                    "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
                },
            )
            head, _, content = done.stdout.partition(b"\r\n\r\n")
            fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
            self.send_response(int(fields.pop("Status", "200 OK").split()[0]))
            for name, value in fields.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            (send if len(content) > BYTES else whole)(self, content)

        do_GET = do_POST = answer

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def whole(handler: BaseHTTPRequestHandler, content: bytes) -> None:
    handler.wfile.write(content)


def check_out(tmp_path: Path, port: int, sha: str, content_filter: str) -> tuple[float, str]:
    action = Path(os.environ["RUNNER_WORKSPACE"]).parent / "_actions/actions/checkout/v4/dist/index.js"
    for folder in ("home", "workspace"):
        (tmp_path / folder).mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "GITHUB_WORKSPACE": str(tmp_path / "workspace"),
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": sha,
        "RUNNER_TEMP": str(tmp_path),
        "INPUT_REPOSITORY": "owner/repo",
        "INPUT_REF": sha,
        "INPUT_PATH": ".",
        "INPUT_FETCH-DEPTH": "0",
        "INPUT_FILTER": content_filter,
        "INPUT_PERSIST-CREDENTIALS": "true",
        "INPUT_GITHUB-SERVER-URL": f"http://127.0.0.1:{port}",
        "INPUT_TOKEN": "local-fixture",
    }
    started = time.monotonic()
    done = subprocess.run(
        ["timeout", "--kill-after=5s", "130s", "node", str(action)],
        cwd=tmp_path / "workspace",
        env=env,
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - started
    output = done.stdout + done.stderr
    assert done.returncode == 0, f"exit {done.returncode} after {elapsed:.0f} seconds\n{output}"
    assert git("-C", str(tmp_path / "workspace"), "rev-parse", "HEAD") == sha
    assert (tmp_path / "workspace/data.bin").stat().st_size == BYTES
    return elapsed, output


@pytest.mark.wall_clock
@pytest.mark.parametrize("content_filter", ["", "blob:none"], ids=["fetch", "late-file-download"])
def test_a_stalled_download_is_cut_and_succeeds_on_the_next_try(
    tmp_path: Path, remote: tuple[Path, str], content_filter: str
) -> None:
    release = threading.Event()
    sent: list[float] = []

    def stall_once(handler: BaseHTTPRequestHandler, content: bytes) -> None:
        sent.append(time.monotonic())
        stalled = len(sent) == 1
        handler.wfile.write(content[: BYTES // 2] if stalled else content)
        handler.wfile.flush()
        if stalled:
            release.wait(140)

    with serving(remote[0], stall_once) as port:
        try:
            elapsed, output = check_out(tmp_path, port, remote[1], content_filter)
        finally:
            release.set()
    assert len(sent) == 2
    assert 55 <= sent[1] - sent[0] <= 90
    assert "Operation too slow" in output
    print(f"stalled download cut and repeated after {sent[1] - sent[0]:.0f} of {elapsed:.0f} seconds")


@pytest.mark.wall_clock
def test_a_slow_download_that_keeps_moving_is_not_cut(tmp_path: Path, remote: tuple[Path, str]) -> None:
    sent: list[float] = []

    def crawl(handler: BaseHTTPRequestHandler, content: bytes) -> None:
        sent.append(time.monotonic())
        for start in range(0, len(content), SLOW_BYTES_PER_SECOND):
            handler.wfile.write(content[start : start + SLOW_BYTES_PER_SECOND])
            handler.wfile.flush()
            time.sleep(1)

    with serving(remote[0], crawl) as port:
        elapsed, _ = check_out(tmp_path, port, remote[1], "")
    assert len(sent) == 1
    assert elapsed > 75
    print(f"slow download finished in one try after {elapsed:.0f} seconds")
