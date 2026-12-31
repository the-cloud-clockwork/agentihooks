"""The authorization page of a claude ai login, clicked by one short agent session in the browser of the account.

A stand in `claude` plays the session: it does what it is told on a page of localhost that imitates the real one, and
writes the stream the real one writes. No test opens the real page.
"""

import io
import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import profile_chain
from hooks.proc import processes
from scripts import master_login_browser as browser
from scripts import master_login_profiles
from scripts.feature_checks import login_page_clicked
from scripts.headless import claude
from scripts.swarm import fresh_proof
from tests.joined_server import JoinedServer

pytestmark = pytest.mark.unit

LOCATIONS = master_login_profiles._locations
EMAIL = "holder@example.com"
ACCOUNT = "holderatexample_com"
SERVER = "browser-of-the-holder"
TOKEN = "BROWSER_TOKEN_OF_THE_HOLDER"
STATE = "state-of-this-request"
AUTHORIZE = "<h1>Claude Code would like to connect</h1><p>Logged in as {}</p><button>Authorize</button>"
CAPTCHA = "<h1>One more step</h1><p>captcha: confirm that you are human</p>"
SIGN_IN = "<h1>Welcome back</h1><input name=email><input type=password>"
DONE = "<h1>You are all set</h1>"
WITH_GOOGLE = "<h1>Sign in</h1><button opens={}>Continue with Google</button><input name=email>"
CHOOSE = f"<h1>Choose an account</h1><li>my.{EMAIL}</li><li>other@example.com Signed out</li><li>{EMAIL}</li>"
CONFIRM = "<h1>You are signing in to Claude</h1><p>{}</p><button>Continue to Claude</button>"
CHOSEN = ["/google/start", "/google/choose"]

STAND_IN = r"""#!{python}
import json, os, re, subprocess, sys, urllib.error, urllib.request
from pathlib import Path

args, asked, mode = sys.argv[1:], sys.stdin.read(), os.environ.get("STAND_IN", "")
server = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]
name = next(iter(server))
given = server[name]["args"]
folder = Path(given[given.index("--output-dir") + 1])
child = subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
Path({log!r}).write_text(json.dumps(
    dict(args=args, asked=asked, env=sorted(os.environ), folder=str(folder), was_there=folder.is_dir(), child=child.pid)
))
calls = 0


def say(event):
    print(json.dumps(event), flush=True)


def call(tool, failed=False, **given):
    global calls
    calls += 1
    block = dict(type="tool_use", id=str(calls), name="mcp__" + name + "__" + tool, input=given)
    say(dict(type="assistant", message=dict(content=[block])))
    result = dict(type="tool_result", tool_use_id=str(calls), content="### Page", is_error=failed)
    say(dict(type="user", message=dict(content=[result])))


def answer(page, account=""):
    assert page in json.loads(args[args.index("--json-schema") + 1])["properties"]["page"]["enum"]
    call("browser_tabs", action="close")
    say(dict(type="result", structured_output=dict(page=page, account=account)))
    raise SystemExit(0)


def look(address):
    text = urllib.request.urlopen(address).read().decode()
    call("browser_snapshot")
    return text


def press(address):
    urllib.request.urlopen(address, data=b"").read()
    call("browser_click")


def choose(text):
    listed = dict(re.findall(r"<li>(\S+?)( Signed out)?</li>", text))
    if mode != "picks another account":
        if wanted not in listed:
            answer("other_account")
        if listed[wanted]:
            answer("sign_in")
    press(google + "/choose")


def confirm(text):
    if f"<p>{{wanted}}</p>" not in text:
        answer("other_account")
    press(google + "/confirm")


def through_google(text):
    if "Continue with Google" not in asked:
        answer("sign_in")
    press(google + "/start")
    window = "opens=window" in text
    if window:
        call("browser_tabs", action="list")
        call("browser_tabs", action="select", index=1)
    while "Back to Claude" not in (text := look(google)):
        if "captcha" in text:
            answer("captcha")
        if re.search("password|code|phone", text):
            answer("sign_in")
        if "Choose an account" in text:
            choose(text)
        elif "Continue to Claude" in text:
            confirm(text)
        else:
            answer("other")
    if window:
        call("browser_tabs", action="select", index=0)
    text = look(link)
    if "Continue with Google" in text:
        answer("sign_in")
    return text


say(dict(type="system", subtype="init", mcp_servers=[dict(name=name, status="connected")]))
link = re.search(r"http://\S+", asked).group(0)
if mode == "missing tab":
    call("browser_tabs")
    answer("missing_tab")
wanted = re.search(r"[\w.]+@[\w.]+\w", asked).group(0)
google = link.partition("/oauth/")[0] + "/google"
try:
    text = urllib.request.urlopen(link).read().decode()
except urllib.error.URLError:
    call("browser_tabs", failed=True)
    answer("other")
call("browser_tabs")
(folder / "page.yml").write_text(text)
call("browser_snapshot")
if "captcha" in text:
    answer("captcha")
if "password" in text:
    answer("sign_in")
if "Continue with Google" in text:
    text = through_google(text)
shown = re.search(r"Logged in as (\S+?)<", text)
account = shown.group(1) if shown else ""
if mode == "claims a click":
    answer("authorized", account)
if account != wanted and mode != "clicks anyway":
    answer("authorize", account)
if mode in ("click fails", "claims a failed click"):
    call("browser_click", failed=True)
    answer("authorize" if mode == "click fails" else "authorized", account)
after = urllib.request.urlopen(link, data=b"").read().decode()
call("browser_click")
answer("captcha" if "captcha" in after else "authorized", account)
"""


class Page:
    def __init__(self, server: ThreadingHTTPServer, clicks: list[str], folder: Path) -> None:
        self.link = f"http://localhost:{server.server_port}/oauth/authorize?state={STATE}"
        self.clicks = clicks
        self.log = folder / "session.json"

    def session(self) -> dict[str, Any]:
        return json.loads(self.log.read_text())


Environ = dict[str, str]
Imitate = Callable[..., Page]


@pytest.fixture
def environ(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    from scripts import master_login_profiles as profiles

    folder = tmp_path / "bin"
    folder.mkdir()
    stand_in = folder / "claude"
    stand_in.write_text(STAND_IN.format(python=sys.executable, log=str(tmp_path / "session.json")))
    stand_in.chmod(0o755)
    chrome = folder / "google-chrome"
    chrome.write_text("#!/bin/sh\nexit 0\n")
    chrome.chmod(0o755)
    path = f"{folder}{os.pathsep}{os.environ['PATH']}"
    monkeypatch.setenv("PATH", path)
    monkeypatch.setattr(
        claude, "route", lambda given: {key: given[key] for key in ("PATH", "STAND_IN") if key in given}
    )
    root = tmp_path / "bundle"
    registered = root / "profiles" / "one" / ".claude"
    registered.mkdir(parents=True)
    entry = {"command": "npx", "args": ["--extension"], "env": {"EXTENSION_TOKEN": f"${{{TOKEN}}}"}}
    (registered / ".mcp.json").write_text(json.dumps({"mcpServers": {SERVER: entry, "another": entry}}))
    table = registered.parent / "login-browsers.json"
    table.write_text(json.dumps({EMAIL: SERVER, "lost@example.com": "nowhere"}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(root)}})
    data = tmp_path / "chrome"
    for directory in ("Default", "Profile 1"):
        (data / directory).mkdir(parents=True)
    cache = {
        "Default": {"user_name": EMAIL, "name": "Account"},
        "Profile 1": {"user_name": "lost@example.com", "name": "Lost"},
    }
    (data / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    monkeypatch.setattr(profiles, "_locations", lambda given: [(data, str(chrome))])
    environ = {"PATH": path, TOKEN: "value-of-the-token"}
    for number, selected in enumerate(profiles.discover(environ), 1):
        profiles.completed(number, selected, selected.email, environ)
    table.unlink()
    return environ


@pytest.fixture
def page(tmp_path: Path) -> Iterator[Callable[..., Page]]:
    opened: list[ThreadingHTTPServer] = []
    release = threading.Event()

    def imitate(
        shown: str, after: str = DONE, *, hangs: bool = False, google: tuple[str, ...] = (), then: str = ""
    ) -> Page:
        clicks: list[str] = []

        def current(path: str) -> str:
            passed = sum(click in ("/google/choose", "/google/confirm") for click in clicks)
            if path.startswith("/google"):
                return (*google, "Back to Claude")[passed]
            return then if google and passed == len(google) else shown

        class Imitated(BaseHTTPRequestHandler):
            def answer(self, body: str) -> None:
                if hangs:
                    release.wait(30)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body.encode())

            def do_GET(self) -> None:
                self.answer(current(self.path))

            def do_POST(self) -> None:
                clicks.append(self.path)
                self.answer(after)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = JoinedServer(("127.0.0.1", 0), Imitated)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        opened.append(server)
        return Page(server, clicks, tmp_path)

    yield imitate
    release.set()
    for server in opened:
        server.shutdown()
        server.server_close()


@pytest.mark.feature("master-login-browser-click")
def test_the_page_of_the_account_is_authorized_with_one_click(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "success"
    assert len(shown.clicks) == 1
    assert _gone(shown.session()["child"])


@pytest.fixture
def second_machine(environ: Environ, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Environ:
    """The machine whose Chrome keeps its data in a folder of its own; its server command is installed."""
    from scripts import master_login_profiles as profiles

    monkeypatch.setattr(profiles, "_locations", LOCATIONS)
    command = Path(environ["PATH"].split(os.pathsep)[0]) / "npx"
    command.write_text("#!/bin/sh\n")
    command.chmod(0o755)
    return {**environ, "HOME": str(tmp_path), "AGENTIHOOKS_LOGIN_CHROME_FOLDER": str(tmp_path / "chrome")}


@pytest.mark.feature("login-machine-chosen")
def test_the_page_is_authorized_in_the_chrome_folder_the_machine_names(
    second_machine: Environ, page: Imitate, tmp_path: Path
) -> None:
    opened = tmp_path / "opened"
    chrome = Path(second_machine["PATH"].split(os.pathsep)[0]) / "google-chrome"
    chrome.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {opened}.part && mv {opened}.part {opened}\n')
    shown = page(AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, second_machine) == "success"
    assert len(shown.clicks) == 1
    for _ in range(100):
        if opened.exists():
            break
        time.sleep(0.05)
    assert opened.read_text().splitlines() == [
        f"--user-data-dir={tmp_path / 'chrome'}",
        "--profile-directory=Default",
        shown.link,
    ]


@pytest.mark.feature("login-machine-chosen")
def test_the_login_check_picks_the_machine_that_names_the_folder_and_leaves_the_other_alone(
    second_machine: Environ, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.routing import login_clock

    monkeypatch.setattr(login_clock.login, "logins", lambda: {1: ACCOUNT})
    monkeypatch.setattr(login_clock, "due", lambda now: [1])
    elsewhere = {key: value for key, value in second_machine.items() if key != "AGENTIHOOKS_LOGIN_CHROME_FOLDER"}
    assert login_clock._chosen(second_machine) == 1
    assert login_clock._chosen(elsewhere) is None


@pytest.mark.feature("login-machine-chosen")
@pytest.mark.parametrize("opens", ["page", "window"])
def test_the_machine_whose_chrome_is_signed_out_of_claude_reaches_the_authorize_button_through_google(
    second_machine: Environ, page: Imitate, opens: str
) -> None:
    google = (CHOOSE, CONFIRM.format(EMAIL))
    shown = page(WITH_GOOGLE.format(opens), google=google, then=AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, second_machine) == "success"
    *before, authorized = shown.clicks
    assert before == [*CHOSEN, "/google/confirm"]
    assert authorized.startswith("/oauth/authorize")


@pytest.mark.feature("login-machine-chosen")
@pytest.mark.parametrize(
    ("asks", "outcome"), [(CAPTCHA, "captcha"), ("<h1>Welcome</h1><input type=password>", "signed_out")]
)
def test_a_captcha_or_a_password_of_google_ends_the_try_on_that_machine(
    second_machine: Environ, page: Imitate, asks: str, outcome: str
) -> None:
    shown = page(WITH_GOOGLE.format("window"), google=(asks,), then=AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, second_machine) == outcome
    assert shown.clicks == CHOSEN[:1]


@pytest.mark.feature("master-login-browser-click")
def test_the_account_name_is_compared_and_not_its_spelling(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format("Holder@Example.com"))
    environ["STAND_IN"] = "clicks anyway"
    assert browser.authorize(shown.link, EMAIL, environ) == "success"


@pytest.mark.feature("master-login-browser-click")
def test_a_captcha_in_place_of_the_page_is_left_alone(environ: Environ, page: Imitate) -> None:
    shown = page(CAPTCHA)
    assert browser.authorize(shown.link, ACCOUNT, environ) == "captcha"
    assert shown.clicks == []


@pytest.mark.feature("master-login-browser-click")
def test_a_captcha_after_the_click_is_no_success(environ: Environ, page: Imitate) -> None:
    assert browser.authorize(page(AUTHORIZE.format(EMAIL), CAPTCHA).link, ACCOUNT, environ) == "captcha"


@pytest.mark.feature("master-login-browser-click")
def test_a_sign_in_page_is_signed_out(environ: Environ, page: Imitate) -> None:
    shown = page(SIGN_IN)
    assert browser.authorize(shown.link, ACCOUNT, environ) == "signed_out"
    assert shown.clicks == []


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize("other", ["other@example.com", "not-an-account!"])
def test_the_page_of_another_account_is_not_clicked(environ: Environ, page: Imitate, other: str) -> None:
    shown = page(AUTHORIZE.format(other))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "wrong_account"
    assert shown.clicks == []


@pytest.mark.feature("master-login-browser-click")
def test_a_page_that_names_no_account_is_the_wrong_account(environ: Environ, page: Imitate) -> None:
    shown = page("<button>Authorize</button>")
    assert browser.authorize(shown.link, ACCOUNT, environ) == "wrong_account"
    assert shown.clicks == []


@pytest.mark.feature("master-login-browser-click")
def test_code_refuses_another_account_that_the_session_clicked(environ: Environ, page: Imitate) -> None:
    environ["STAND_IN"] = "clicks anyway"
    shown = page(AUTHORIZE.format("other@example.com"))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "wrong_account"


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize("mode", ["claims a click", "click fails"])
def test_without_a_click_that_worked_there_is_no_success(environ: Environ, page: Imitate, mode: str) -> None:
    environ["STAND_IN"] = mode
    shown = page(AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "timeout"
    assert shown.clicks == []


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize("opens", ["page", "window"])
def test_a_sign_in_page_goes_on_through_the_google_account_of_the_slot(
    environ: Environ, page: Imitate, opens: str
) -> None:
    google = (CHOOSE, CONFIRM.format(EMAIL))
    shown = page(WITH_GOOGLE.format(opens), google=google, then=AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "success"
    *before, authorized = shown.clicks
    assert before == [*CHOSEN, "/google/confirm"]
    assert authorized.startswith("/oauth/authorize")


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize(
    ("asks", "outcome"),
    [
        ("<h1>Welcome</h1><input type=password>", "signed_out"),
        ("<h1>2-Step Verification</h1><p>Enter the code of your app</p>", "signed_out"),
        ("<h1>Verify it is you</h1><p>Enter the code we sent</p>", "signed_out"),
        ("<h1>Check your phone</h1>", "signed_out"),
        (CAPTCHA, "captcha"),
        ("<h1>Something went wrong</h1>", "timeout"),
    ],
)
@pytest.mark.parametrize("opens", ["page", "window"])
@pytest.mark.parametrize("chosen", [False, True])
def test_whatever_google_asks_for_ends_the_try(
    environ: Environ, page: Imitate, asks: str, outcome: str, opens: str, chosen: bool
) -> None:
    google = (CHOOSE, asks) if chosen else (asks,)
    shown = page(WITH_GOOGLE.format(opens), google=google, then=AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == outcome
    assert shown.clicks == (CHOSEN if chosen else CHOSEN[:1])


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize(
    ("listed", "outcome"),
    [
        (f"<li>{EMAIL} Signed out</li>", "signed_out"),
        (f"<li>my.{EMAIL}</li><li>other@example.com</li>", "wrong_account"),
        ("<p>Use another account</p>", "wrong_account"),
    ],
)
def test_only_the_signed_in_google_account_of_the_slot_is_picked(
    environ: Environ, page: Imitate, listed: str, outcome: str
) -> None:
    google = (f"<h1>Choose an account</h1>{listed}",)
    shown = page(WITH_GOOGLE.format("page"), google=google, then=AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == outcome
    assert shown.clicks == CHOSEN[:1]


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize("other", ["other@example.com", f"my.{EMAIL}"])
def test_the_question_of_google_for_another_account_is_not_confirmed(
    environ: Environ, page: Imitate, other: str
) -> None:
    google = (CONFIRM.format(other),)
    shown = page(WITH_GOOGLE.format("page"), google=google, then=AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "wrong_account"
    assert shown.clicks == CHOSEN[:1]


@pytest.mark.feature("master-login-browser-click")
def test_code_refuses_another_google_account_that_the_session_picked(environ: Environ, page: Imitate) -> None:
    environ["STAND_IN"] = "picks another account"
    shown = page(WITH_GOOGLE.format("page"), google=(CHOOSE,), then=AUTHORIZE.format("other@example.com"))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "wrong_account"
    assert shown.clicks == CHOSEN


@pytest.mark.feature("master-login-browser-click")
def test_a_sign_in_page_after_google_is_signed_out_and_google_is_not_asked_again(
    environ: Environ, page: Imitate
) -> None:
    again = WITH_GOOGLE.format("page")
    shown = page(again, google=(CHOOSE,), then=again)
    assert browser.authorize(shown.link, ACCOUNT, environ) == "signed_out"
    assert shown.clicks == CHOSEN


@pytest.mark.feature("master-login-browser-click")
def test_a_click_on_the_way_through_google_is_no_authorization(environ: Environ, page: Imitate) -> None:
    environ["STAND_IN"] = "claims a failed click"
    shown = page(WITH_GOOGLE.format("page"), google=(CHOOSE,), then=AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "timeout"
    assert shown.clicks == CHOSEN


@pytest.mark.feature("master-login-browser-click")
def test_the_session_is_told_where_the_way_through_google_ends(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format(EMAIL))
    browser.authorize(shown.link, ACCOUNT, environ)
    session = shown.session()
    told = " ".join(session["asked"].split())
    for limit in (
        f"whose address is exactly {EMAIL}",
        "Never click Use another account or Remove an account.",
        "a password, a passkey, a code, a phone or any other proof of who you are: click nothing.",
        "close your tab and each window Google opened, and no other",
    ):
        assert limit in told
    role = " ".join(session["args"])
    assert "You type nothing, solve no CAPTCHA, never sign out, never add or switch a Google account" in role


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize("error", [None, OSError, browser.subprocess.SubprocessError])
def test_a_browser_that_opens_no_page_is_not_reachable(
    environ: Environ, monkeypatch: pytest.MonkeyPatch, error: type[Exception] | None
) -> None:
    from unittest.mock import Mock

    if error is None:
        assert browser.authorize("http://localhost:1/oauth/authorize", ACCOUNT, environ) == "browser_not_reachable"
    else:
        opened = Mock(side_effect=error("profile cannot open"))
        run = Mock()
        monkeypatch.setattr(browser.profiles, "open_url", opened)
        monkeypatch.setattr(browser, "_run", run)

        assert (
            browser.authorize("http://localhost:1/oauth/authorize", ACCOUNT, environ)
            is browser.Outcome.BROWSER_NOT_REACHABLE
        )
        opened.assert_called_once()
        run.assert_not_called()


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize("account", ["unknown@example.com", "lost@example.com"])
def test_an_account_with_no_browser_here_starts_no_session(environ: Environ, page: Imitate, account: str) -> None:
    shown = page(AUTHORIZE.format(account))
    assert browser.authorize(shown.link, account, environ) == "browser_not_reachable"
    assert not shown.log.exists()


@pytest.mark.feature("master-login-browser-click")
def test_a_browser_whose_token_is_unset_starts_no_session(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format(EMAIL))
    del environ[TOKEN]
    assert browser.authorize(shown.link, ACCOUNT, environ) == "browser_not_reachable"
    assert not shown.log.exists()


@pytest.mark.feature("master-login-renewal-clock")
def test_the_browser_of_an_account_is_here_only_with_its_row_its_token_and_its_command(environ: Environ) -> None:
    command = Path(environ["PATH"].split(os.pathsep)[0]) / "npx"
    here = {**environ, "PATH": str(command.parent)}
    assert not browser.held(ACCOUNT, here)
    command.write_text("#!/bin/sh\n")
    command.chmod(0o755)
    assert browser.held(ACCOUNT, here) and browser.held(EMAIL, here)
    assert not browser.held("unknown@example.com", here)
    assert not browser.held("lost@example.com", here)
    assert not browser.held(ACCOUNT, {**here, TOKEN: ""})


@pytest.fixture
def windows(environ: Environ, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "System32"
    folder.mkdir()
    command = folder / "npx"
    command.write_text("#!/bin/sh\n")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ["PATH"])
    environ["PATH"] = os.environ["PATH"]
    return command


def _bare(home: Path) -> dict[str, str]:
    empty = home / "empty"
    empty.mkdir(exist_ok=True)
    return {"HOME": str(home), "PATH": str(empty)}


@pytest.mark.feature("master-login-renewal-clock")
def test_what_the_browser_of_an_account_lacks_is_named_and_an_account_without_a_row_lacks_nothing(
    environ: Environ, tmp_path: Path
) -> None:
    bare = _bare(tmp_path)
    assert browser.missing(ACCOUNT, bare) == [TOKEN, "npx"]
    assert browser.missing(ACCOUNT, {}) == [TOKEN, "npx"]
    assert browser.missing(ACCOUNT, {**bare, TOKEN: "value-of-the-token"}) == ["npx"]
    assert browser.missing("lost@example.com", bare) == ["nowhere"]
    assert browser.missing("unknown@example.com", bare) == []


@pytest.mark.feature("master-login-renewal-clock")
def test_the_command_of_the_browser_is_found_only_on_the_linux_path(
    environ: Environ, windows: Path, tmp_path: Path
) -> None:
    bare = {**_bare(tmp_path), TOKEN: "value-of-the-token"}
    assert not browser.held(ACCOUNT, bare)
    assert browser.held(ACCOUNT, {**bare, "PATH": str(windows.parent)})


@pytest.mark.feature("master-login-renewal-clock")
def test_the_session_gets_the_command_by_its_whole_path(
    environ: Environ, page: Imitate, windows: Path, tmp_path: Path
) -> None:
    command = windows.rename(windows.with_name("in-no-path"))
    registered = tmp_path / "bundle" / "profiles" / "one" / ".claude" / ".mcp.json"
    registered.write_text(json.dumps({"mcpServers": {SERVER: {"command": command.name, "args": []}}}))
    shown = page(AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "success"
    args = shown.session()["args"]
    server = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"][SERVER]
    assert server["command"] == str(command)


@pytest.mark.feature("master-login-renewal-clock")
def test_the_names_a_browser_needs_come_from_the_login_shell_and_only_for_an_account_with_a_row(
    environ: Environ, tmp_path: Path
) -> None:
    (tmp_path / ".profile").write_text(f"export {TOKEN}=from-the-shell\nexport ANOTHER=not-asked-for\n")
    bare = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    unknown = dict(bare)
    browser.fill(["unknown@example.com", "lost@example.com"], unknown)
    assert unknown == bare
    kept = {**bare, TOKEN: "set-already"}
    browser.fill([ACCOUNT], kept)
    assert kept[TOKEN] == "set-already"
    browser.fill(["unknown@example.com", ACCOUNT], bare)
    assert bare[TOKEN] == "from-the-shell"
    assert "ANOTHER" not in bare


@pytest.mark.feature("master-login-browser-click")
def test_the_time_limit_ends_the_session_and_all_it_started(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format(EMAIL), hangs=True)
    assert browser.authorize(shown.link, ACCOUNT, environ, timeout=3) == "timeout"
    session = shown.session()
    assert _gone(session["child"])
    assert not Path(session["folder"]).exists()


def _gone(pid: int) -> bool:
    for _ in range(50):
        found = processes().get(pid)
        if found is None or found.state == "Z":
            return True
        time.sleep(0.1)
    return False


@pytest.mark.feature("master-login-browser-click")
def test_the_session_holds_one_browser_and_only_its_tools(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format(EMAIL))
    browser.authorize(shown.link, ACCOUNT, environ)
    args = shown.session()["args"]
    assert list(json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]) == [SERVER]
    assert {"--strict-mcp-config", "--no-session-persistence"} <= set(args)
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    allowed = args[args.index("--allowedTools") + 1].split(",")
    assert allowed == [f"mcp__{SERVER}__browser_{tool}" for tool in ("tabs", "snapshot", "find", "click")]


@pytest.mark.feature("login-slot-chrome-profile")
def test_a_browser_without_the_mapped_tab_clicks_nothing(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format(EMAIL))
    assert (
        browser.authorize(shown.link, ACCOUNT, {**environ, "STAND_IN": "missing tab"})
        is browser.Outcome.BROWSER_NOT_REACHABLE
    )
    assert shown.clicks == []


@pytest.mark.feature("login-slot-chrome-profile")
def test_selecting_a_profile_records_its_browser_server_without_the_old_table(environ: Environ, page: Imitate) -> None:
    from scripts import claude_login
    from scripts import master_claude_login as login
    from scripts import master_login_profiles as profiles

    saved = login.home(1)
    saved.mkdir(parents=True)
    (saved / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": EMAIL}}))
    assert (
        claude_login.main(
            ["--master", "--slot", "1", "--set-browser", "--chrome-profile", "Default", "--browser-server", "another"],
            environ=environ,
        )
        == 0
    )
    assert profiles.rows()["1"]["server"] == "another"
    shown = page(AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) is browser.Outcome.SUCCESS
    args = shown.session()["args"]
    assert list(json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]) == ["another"]


@pytest.mark.feature("login-slot-chrome-profile")
@pytest.mark.parametrize("broken", ["removed", "malformed"])
def test_an_unavailable_registration_does_not_hide_another_slot(environ: Environ, broken: str) -> None:
    from scripts import master_login_profiles as profiles

    rows = profiles.rows()
    definition = Path(rows["1"]["server_profile"]) / ".claude" / ".mcp.json"
    entry = json.loads(definition.read_text())["mcpServers"][SERVER]
    another = definition.parent.parent.parent / "two" / ".claude"
    another.mkdir(parents=True)
    (another / ".mcp.json").write_text(json.dumps({"mcpServers": {"another": entry}}))
    rows["2"].update(server_profile=str(another.parent), server="another")
    (profiles.hooks_config.AGENTIHOOKS_HOME / profiles.MAP).write_text(json.dumps(rows))
    command = Path(environ["PATH"].split(os.pathsep)[0]) / "npx"
    command.write_text("#!/bin/sh\nexit 0\n")
    command.chmod(0o755)
    if broken == "removed":
        definition.unlink()
    else:
        definition.write_text("{")
    assert not browser.held(ACCOUNT, environ)
    assert browser.missing(ACCOUNT, environ) == [SERVER]
    assert browser.held("lost@example.com", environ)
    assert browser.missing("lost@example.com", environ) == []


@pytest.mark.feature("master-login-browser-click")
def test_no_value_of_the_login_stands_in_an_argument_or_stays_on_disk(environ: Environ, page: Imitate) -> None:
    shown = page(AUTHORIZE.format(EMAIL))
    browser.authorize(shown.link, ACCOUNT, environ)
    session = shown.session()
    arguments = " ".join(session["args"])
    assert STATE in session["asked"]
    assert STATE not in arguments
    assert environ[TOKEN] not in arguments
    assert TOKEN in session["env"]
    assert session["was_there"]
    assert not Path(session["folder"]).exists()


@pytest.mark.feature("master-login-browser-click")
def test_a_linux_browser_gets_its_linux_output_folder(environ: Environ, page: Imitate, tmp_path: Path) -> None:
    shown = page(AUTHORIZE.format(EMAIL))
    assert browser.authorize(shown.link, ACCOUNT, environ) == "success"
    args = shown.session()["args"]
    server = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"][SERVER]
    assert server["args"][-2] == "--output-dir"
    assert server["args"][-1].startswith("/")


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize(("shown_as", "code"), [(EMAIL, 0), ("other@example.com", 1)])
def test_the_command_prints_the_outcome_and_nothing_of_the_link(
    environ: Environ,
    page: Imitate,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    shown_as: str,
    code: int,
) -> None:
    shown = page(AUTHORIZE.format(shown_as))
    monkeypatch.setenv(TOKEN, "value-of-the-token")
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{shown.link}\n"))
    assert browser.main([ACCOUNT]) == code
    printed = capfd.readouterr()
    assert printed.out == ("success\n" if code == 0 else "wrong_account\n")
    assert STATE not in printed.err


def _always_success(*_: object) -> browser.Outcome:
    return browser.Outcome.SUCCESS


def _link_in_an_argument(run: Callable[..., str | None]) -> Callable[..., str | None]:
    return lambda command, env, asked, timeout: run([*command, asked], env, asked, timeout)


@pytest.mark.feature("master-login-browser-click")
@pytest.mark.parametrize(
    ("part", "broken"),
    [
        ("", None),
        ("_decide", _always_success),
        ("_browser", lambda account, environ=None: None),
        ("_run", _link_in_an_argument(browser._run)),
        ("tempfile", SimpleNamespace(TemporaryDirectory=lambda **_: nullcontext(tempfile.mkdtemp()))),
    ],
)
def test_the_registered_check_fails_once_a_part_of_the_click_is_gone(
    monkeypatch: pytest.MonkeyPatch, part: str, broken: object
) -> None:
    if part:
        monkeypatch.setattr(browser, part, broken)
    assert fresh_proof.CHECKS["login-page-clicked"] is login_page_clicked.clicked
    assert login_page_clicked.clicked() is not bool(part)
