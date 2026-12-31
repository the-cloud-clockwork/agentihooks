"""A machine whose Chrome already runs signs a login in from a signed out Claude page, through Google, to the authorize
button: real Chromium with a debugging address, the browser server that joins it and a local page that imitates both
sites. No login slot is read and no page of the internet is opened."""

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.request import urlopen

import pytest

from hooks.context import profile_chain
from scripts import master_login_browser as browser
from scripts import master_login_profiles as profiles
from scripts.headless import claude
from tests import login_browser_session
from tests.joined_server import JoinedServer

EMAIL, SERVER = "holder@example.com", "playwright-headed"
POST = "fetch('{path}', {{method: 'POST'}}).then(() => {then})"
OPENER = "{ window.opener.location.reload(); window.close() }"
CAPTCHA = "<h1>One more step</h1><p>captcha: confirm that you are human</p>"
PASSWORD = "<h1>Welcome</h1><input type=password aria-label=Password>"


def _button(label: str, path: str, then: str) -> str:
    return f'<button onclick="{POST.format(path=path, then=then)}">{label}</button>'


@dataclass
class Sites:
    """The Claude page, signed out until Google was confirmed, and the window of Google."""

    asks: str = ""
    clicks: list[str] = field(default_factory=lambda: list[str]())

    def page(self, path: str) -> str:
        if path.startswith("/google"):
            return self.asks or self._google()
        if "/oauth/authorize" in self.clicks:
            return "<h1>You are all set</h1>"
        if "/google/confirm" in self.clicks:
            shown = f"<h1>Claude Code would like to connect</h1><p>Logged in as {EMAIL} today</p>"
            return shown + _button("Authorize", "/oauth/authorize", "location.reload()")
        window = "window.open('/google', 'google', 'popup,width=400,height=500')"
        return f'<h1>Sign in</h1><button onclick="{window}">Continue with Google</button><input aria-label=Email>'

    def _google(self) -> str:
        if "/google/choose" not in self.clicks:
            other = _button("other@example.com", "/google/other", "location.reload()")
            return "<h1>Choose an account</h1>" + other + _button(EMAIL, "/google/choose", "location.reload()")
        return f"<h1>You are signing in to Claude</h1><p>{EMAIL}</p>" + _button("Continue", "/google/confirm", OPENER)


@pytest.fixture
def sites() -> Iterator[tuple[Sites, str]]:
    found = Sites()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(found.page(self.path).encode())

        def do_POST(self) -> None:
            found.clicks.append(self.path)
            self.do_GET()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = JoinedServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield found, f"http://localhost:{server.server_port}/oauth/authorize?state=made-up"
    server.shutdown()
    server.server_close()


@pytest.fixture
def running_chrome(tmp_path: Path) -> Iterator[int]:
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        program = playwright.chromium.executable_path
    if not Path(program).is_file():
        pytest.skip("no chromium")
    data = tmp_path / "running"
    options = ["--headless", "--no-sandbox", "--no-first-run", "--disable-dev-shm-usage"]
    debugging = ["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0"]
    with subprocess.Popen(
        [program, *options, *debugging, f"--user-data-dir={data}", "about:blank"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as chrome:
        port = data / "DevToolsActivePort"
        until = time.monotonic() + 30
        while not (port.is_file() and port.read_text()) and time.monotonic() < until:
            time.sleep(0.1)
        yield int(port.read_text().split()[0])
        chrome.terminate()


def _program(path: Path, *words: str) -> None:
    path.write_text(f'#!/bin/sh\nexec {shlex.join(words)} "$@"\n')
    path.chmod(0o755)


@pytest.fixture
def machine(tmp_path: Path, running_chrome: int, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The machine names its Chrome folder and has a row for the account with the server that joins the running Chrome.
    Its Chrome program opens a link in the running one over the debugging address, since a second Chromium hands its
    link over only on a desktop."""
    import playwright

    programs, chrome = tmp_path / "bin", tmp_path / "google-chrome-hive"
    programs.mkdir()
    driver = Path(playwright.__file__).parent / "driver"
    _program(programs / "playwright-mcp", str(driver / "node"), str(driver / "package" / "cli.js"), "mcp")
    _program(programs / "claude", sys.executable, login_browser_session.__file__)
    address = f"http://127.0.0.1:{running_chrome}"
    opens = f"import sys, urllib.request as u; u.urlopen(u.Request('{address}/json/new?' + sys.argv[-1], method='PUT'))"
    _program(programs / "google-chrome", sys.executable, "-c", opens)
    (chrome / "Default").mkdir(parents=True)
    cache = {"Default": {"user_name": EMAIL, "name": "Holder"}}
    (chrome / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    headed = tmp_path / "bundle" / "profiles" / "headed" / ".claude"
    headed.mkdir(parents=True)
    entry = {"command": "playwright-mcp", "args": ["--cdp-endpoint", address, "--cdp-timeout", "30000"]}
    (headed / ".mcp.json").write_text(json.dumps({"mcpServers": {SERVER: entry}}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(tmp_path / "bundle")}})
    path = f"{programs}{os.pathsep}{os.environ['PATH']}"
    monkeypatch.setenv("PATH", path)
    monkeypatch.setattr(claude, "route", lambda given: {"PATH": given["PATH"], "HOME": given["HOME"]})
    environ = {"PATH": path, "HOME": str(tmp_path), "AGENTIHOOKS_LOGIN_CHROME_FOLDER": str(chrome)}
    chosen = profiles.select(1, EMAIL, environ, "Default")
    profiles.completed(1, chosen, EMAIL, {**environ, profiles.BROWSER_SERVER: SERVER})
    return environ


def _open_pages(port: int) -> list[str]:
    with urlopen(f"http://127.0.0.1:{port}/json", timeout=10) as answer:
        return [row["url"] for row in json.load(answer) if row["type"] == "page"]


@pytest.mark.browser
@pytest.mark.feature("login-machine-chosen")
def test_a_signed_out_claude_page_is_authorized_through_google_in_the_running_chrome(
    machine: dict[str, str], sites: tuple[Sites, str], running_chrome: int
) -> None:
    shown, link = sites
    assert browser.authorize(link, EMAIL, machine, timeout=90) == "success"
    assert shown.clicks == ["/google/choose", "/google/confirm", "/oauth/authorize"]
    assert _open_pages(running_chrome) == ["about:blank"]


@pytest.mark.browser
@pytest.mark.feature("login-machine-chosen")
@pytest.mark.parametrize(("asks", "outcome"), [(CAPTCHA, "captcha"), (PASSWORD, "signed_out")])
def test_a_captcha_or_a_password_in_the_google_window_ends_the_try_untouched(
    machine: dict[str, str], sites: tuple[Sites, str], running_chrome: int, asks: str, outcome: str
) -> None:
    shown, link = sites
    shown.asks = asks
    assert browser.authorize(link, EMAIL, machine, timeout=90) == outcome
    assert shown.clicks == []
    assert _open_pages(running_chrome) == ["about:blank"]
