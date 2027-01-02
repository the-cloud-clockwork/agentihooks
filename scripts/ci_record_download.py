from __future__ import annotations

import os
import selectors
import subprocess
import sys
import time


class Transfer:
    def __init__(self) -> None:
        self.queued = self.started = time.monotonic()
        self.pool_wait = 0.0

    def admitted(self) -> None:
        self.started = time.monotonic()
        self.pool_wait = self.started - self.queued

    def run(
        self,
        command: list[str],
        *,
        capture_output: bool,
        check: bool,
        timeout: float,
        text: bool,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if not capture_output or text:
            raise ValueError("record downloads require captured binary output")
        chunks: dict[str, list[bytes]] = {"stdout": [], "stderr": []}
        first = last = None
        began = time.monotonic()
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as process:
            assert process.stdout is not None and process.stderr is not None
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
                    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
                    while selector.get_map():
                        left = timeout - (time.monotonic() - began)
                        if left <= 0:
                            raise subprocess.TimeoutExpired(command, timeout)
                        for key, _ in selector.select(left):
                            data = os.read(key.fd, 65536)
                            if not data:
                                selector.unregister(key.fileobj)
                                continue
                            chunks[key.data].append(data)
                            if key.data == "stdout":
                                last = time.monotonic() - self.started
                                if first is None:
                                    first = last
                process.wait(timeout=max(0.001, timeout - (time.monotonic() - began)))
            except BaseException as error:
                process.kill()
                stdout, stderr = process.communicate()
                chunks["stdout"].append(stdout)
                chunks["stderr"].append(stderr)
                if isinstance(error, subprocess.TimeoutExpired):
                    error.output = b"".join(chunks["stdout"])
                    error.stderr = b"".join(chunks["stderr"])
                raise
            finally:
                first_s = "none" if first is None else f"{first:.3f}s"
                last_s = "none" if last is None else f"{last:.3f}s"
                size = sum(map(len, chunks["stdout"]))
                print(
                    f"Record download: pool_wait={self.pool_wait:.3f}s first_byte={first_s} "
                    f"last_byte={last_s} bytes={size}",
                    file=sys.stderr,
                )
            result = subprocess.CompletedProcess(
                command, process.returncode, b"".join(chunks["stdout"]), b"".join(chunks["stderr"])
            )
            if check:
                result.check_returncode()
            return result
