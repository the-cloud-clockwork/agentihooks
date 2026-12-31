import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def authorization_url(text: str) -> str | None:
    match = re.search(r"https://(?:claude\.ai|claude\.com)/(?:cai/)?oauth/authorize\?[^\s\x1b]+", text)
    return match.group(0) if match else None


class AuthorizationOutput:
    def __init__(self, stream):
        self.stream = stream
        self.url = ""

    def drain(self) -> None:
        for line in iter(lambda: self.stream.readline(16384), ""):
            if not self.url:
                self.url = authorization_url(line) or ""

    def read_text(self) -> str:
        return self.url


class NativeAttempt:
    def __init__(self, process: "subprocess.Popen[str]") -> None:
        self.process = process
        self.output = AuthorizationOutput(process.stdout)
        self.reader = threading.Thread(target=self.output.drain, daemon=True)
        self.completed = None

    def complete(self, code: str | None = None) -> bool:
        if self.completed is not None:
            return self.completed
        self.completed = False
        state = parse_qs(urlsplit(self.output.read_text()).query).get("state", [])
        if len(state) != 1:
            return False
        try:
            if code is None:
                command = next(
                    (
                        [found, *args]
                        for name, args in (
                            ("wl-paste", ["--no-newline"]),
                            ("xclip", ["-selection", "clipboard", "-o"]),
                        )
                        if (found := shutil.which(name))
                    ),
                    None,
                )
                if command is None:
                    return False
                captured = subprocess.run(command, capture_output=True, text=True, timeout=15)
                if captured.returncode:
                    return False
                code = captured.stdout
            value = code.strip()
            if len(value) > 4096 or not re.fullmatch(r"[A-Za-z0-9_-]+#[A-Za-z0-9_-]+", value):
                return False
            if value.split("#")[1] != state[0]:
                return False
            self.process.stdin.write(value + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False
        self.completed = True
        return True


@contextmanager
def start(
    environ: Mapping[str, str],
    target: Path,
    stop: Callable[["subprocess.Popen[str]"], object],
    browser: str = "true",
) -> Iterator[NativeAttempt]:
    from hooks.environment import clean
    from scripts import master_claude_login as login

    process = subprocess.Popen(
        [shutil.which("claude") or "claude", *login.SETTINGS, *login.LOGIN],
        env={**clean(login.child(environ, target)), "BROWSER": browser},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    attempt = NativeAttempt(process)
    attempt.reader.start()
    try:
        yield attempt
    finally:
        stop(process)
        attempt.reader.join(timeout=5)
        process.stdin.close()
        process.stdout.close()
