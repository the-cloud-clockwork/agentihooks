"""The authorization page of a claude ai login, clicked by one short agent session in the browser of the account.

The session holds that one browser server and five of its tools, none of which types. It says what it saw; the outcome
is decided here. The link reaches it on stdin and its stream is read from a pipe, so neither is written anywhere, and
the page snapshots its browser server saves go to a folder that is removed with the session.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from contextlib import suppress
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

from scripts import master_login_profiles as profiles
from scripts import operator_env
from scripts.headless import claude, tiers
from scripts.headless.request import SEALED, Request
from scripts.master_login_chain import BUDGET
from scripts.swarm_v2.resource_sampling import stop_group

WINDOWS = "/mnt/c/Windows/System32"
TABS, CLICK = "browser_tabs", "browser_click"
TOOLS = (TABS, "browser_snapshot", "browser_find", CLICK)
AUTHORIZED, AUTHORIZE, CAPTCHA, SIGN_IN = "authorized", "authorize", "captcha", "sign_in"
OTHER_ACCOUNT = "other_account"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "page": {
            "type": "string",
            "enum": [AUTHORIZED, AUTHORIZE, CAPTCHA, SIGN_IN, OTHER_ACCOUNT, "other", "missing_tab"],
        },
        "account": {"type": "string"},
    },
    "required": ["page", "account"],
    "additionalProperties": False,
}
ROLE = (
    "You work one browser tab for the owner of the browser, who ordered this authorization of Claude Code. You type "
    "nothing, solve no CAPTCHA, never sign out, never add or switch a Google account, open no second tab yourself and "
    "never resize the window. You sign in only through the button Continue with Google, with the one account named to "
    "you, and only while Google shows it as signed in."
)
ASK = """Chrome already opened this URL in the slot\'s mapped profile: {link}
Call browser_tabs to list tabs, then select the tab with this URL or a redirect that carries this request's exact
OAuth state. A generic login page without that request identity is not a match. If the tab is absent, click nothing
and report page missing_tab. Never navigate or open a URL yourself.

Take one browser_snapshot, then do what fits the page:
- It asks for a CAPTCHA or a proof that you are human: click nothing. page is captcha.
- It has a password field, or it asks to sign in and has no button Continue with Google: click nothing. page is sign_in.
- It asks to sign in and has the button Continue with Google: take the way through Google below, one time only.
- It asks to authorize Claude Code: put the email address of the account it shows in account, empty when it shows none.
  Click its authorize button once, and only when that address is {email}. If it is another one or none, click nothing
  and page is authorize.
- Anything else, or the link does not open: page is other.

After the click on the authorize button take no snapshot. Search the page once with browser_find and the regex
/captcha|are you human/i: with a match, page is captcha. Without one, page is authorized when the authorize page is
gone, else authorize. Only when the address of the new page is a code callback, click the target
button:has-text("Copy") once.

The way through Google:
1. Click the button Continue with Google once and never again.
2. Google opens in your tab or in a small window. Call browser_tabs with the action list: a tab that was not there
   before is that window, go to it with the action select. Touch no other tab.
3. Take one browser_snapshot before each click. While a page still loads take it again, up to three more times. Then:
   - It asks for a CAPTCHA or a proof that you are human: click nothing. page is captcha.
   - It asks to type an address, or for a password, a passkey, a code, a phone or any other proof of who you are: click
     nothing. page is sign_in.
   - It lists accounts: look for the entry whose address is exactly {email}. Without one, click nothing and page is
     other_account. When it is marked as signed out, click nothing and page is sign_in. Else click that entry once.
     Never click Use another account or Remove an account.
   - It asks whether to go on to Claude: when it shows another address than {email}, click nothing and page is
     other_account. When it asks for more than the name, the address, the language and the picture of the account, click
     nothing and page is other. Else click the one button that continues, such as Continue, once.
   - Anything else: click nothing. page is other.
4. When the window is gone or your tab is back at Claude, call browser_tabs with the action list and go to the tab that
   shows Claude with the action select. Take one browser_snapshot. If it asks to sign in once more, click nothing and
   page is sign_in. Else do what fits the page as above.

Last, in every case, close your tab and each window Google opened, and no other, with browser_tabs and the action close,
and answer. Never write the link, a code or a page address in your answer.
"""


class Outcome(StrEnum):
    SUCCESS = "success"
    CAPTCHA = "captcha"
    SIGNED_OUT = "signed_out"
    WRONG_ACCOUNT = "wrong_account"
    BROWSER_NOT_REACHABLE = "browser_not_reachable"
    TIMEOUT = "timeout"


STOPS = {CAPTCHA: Outcome.CAPTCHA, SIGN_IN: Outcome.SIGNED_OUT, OTHER_ACCOUNT: Outcome.WRONG_ACCOUNT}


@dataclass(frozen=True)
class Browser:
    email: str
    name: str
    command: str
    args: tuple[str, ...]
    env: tuple[tuple[str, str], ...]

    def needs(self) -> list[str]:
        return re.findall(r"\$\{(\w+)\}", " ".join((*self.args, *(value for _, value in self.env))))

    def config(self, snapshots: str) -> str:
        args = [*self.args, "--output-dir", _seen_from(self.command, snapshots)]
        return json.dumps({"mcpServers": {self.name: {"command": self.command, "args": args, "env": dict(self.env)}}})


@dataclass(frozen=True)
class Seen:
    worked: frozenset[str]
    page: str
    account: str


def _seen_from(command: str, folder: str) -> str:
    if not command.endswith(".exe"):
        return folder
    found = subprocess.run(["wslpath", "-w", folder], capture_output=True, text=True, check=True, timeout=10)
    return found.stdout.strip()


def _name(account: str) -> str:
    return account.strip().casefold()


def _registered(profile: Path, email: str, name: str) -> Browser | None:
    try:
        entry = cast("dict[str, Any]", json.loads((profile / ".claude" / ".mcp.json").read_text()))["mcpServers"].get(
            name
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    if not isinstance(entry, dict):
        return None
    row = cast("dict[str, Any]", entry)
    command, args, variables = row.get("command"), row.get("args", []), row.get("env", {})
    if not isinstance(command, str) or not command or not isinstance(args, list) or not isinstance(variables, dict):
        return None
    if not all(isinstance(value, str) for value in cast("list[object]", args)):
        return None
    if not all(isinstance(value, str) for value in cast("dict[str, object]", variables).values()):
        return None
    return Browser(
        email, name, command, tuple(cast("list[str]", args)), tuple(cast("dict[str, str]", variables).items())
    )


def _row(account: str, environ: Mapping[str, str] | None = None) -> tuple[Path, str, str] | None:
    found = profiles.for_account(account, os.environ if environ is None else environ)
    if found is None:
        return None
    row = profiles.rows().get(str(found[0]), {})
    if not row.get("server_profile") or not row.get("server"):
        return None
    return Path(row["server_profile"]), found[1].email, row["server"]


def _browser(account: str, environ: Mapping[str, str] | None = None) -> Browser | None:
    row = _row(account, environ)
    return _registered(*row) if row else None


def _found(command: str, environ: Mapping[str, str]) -> str | None:
    """Where ``command`` is: on the path, or in the Windows folder, which no service of this machine has on its path."""
    return shutil.which(command, path=environ.get("PATH", "")) or shutil.which(command, path=WINDOWS)


def _command(browser: Browser, snapshots: str, environ: Mapping[str, str]) -> list[str]:
    asked = Request(SEALED, ROLE, "", SCHEMA, tiers.model("claude", "low", environ), "low")
    *sealed, _, _ = claude.command(asked)
    allowed = ",".join(f"mcp__{browser.name}__{tool}" for tool in TOOLS)
    return [
        *(*sealed, "--mcp-config", browser.config(snapshots)),
        *("--permission-mode", "dontAsk", "--allowedTools", allowed),
    ]


def _run(command: list[str], env: Mapping[str, str], asked: str, timeout: float) -> str | None:
    with subprocess.Popen(
        command,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    ) as session:
        try:
            return session.communicate(asked, timeout=timeout)[0]
        except subprocess.TimeoutExpired:
            return None
        finally:
            stop_group(session.pid)


def _events(stream: str) -> Iterator[dict[str, Any]]:
    for line in stream.splitlines():
        with suppress(ValueError):
            event: object = json.loads(line)
            if isinstance(event, dict):
                yield cast("dict[str, Any]", event)


def _seen(stream: str) -> Seen:
    called: dict[str, str] = {}
    worked: set[str] = set()
    for event in _events(stream):
        message = cast("dict[str, Any]", event.get("message") or {})
        content: object = message.get("content")
        for block in cast("list[dict[str, Any]]", content if isinstance(content, list) else []):
            if block.get("type") == "tool_use":
                called[block["id"]] = block["name"].rpartition("__")[2]
            elif block.get("type") == "tool_result":
                tool = called.get(block["tool_use_id"], "")
                if not block.get("is_error"):
                    worked.add(tool)
                elif tool == CLICK:
                    worked.discard(CLICK)
    answer = claude.reply(stream)
    said = cast("dict[str, str]", answer) if isinstance(answer, dict) else {}
    return Seen(frozenset(worked), said.get("page", ""), said.get("account", ""))


def _decide(seen: Seen, email: str) -> Outcome:
    if TABS not in seen.worked or "browser_snapshot" not in seen.worked or seen.page == "missing_tab":
        return Outcome.BROWSER_NOT_REACHABLE
    if seen.page in STOPS:
        return STOPS[seen.page]
    if seen.page in (AUTHORIZE, AUTHORIZED) and _name(seen.account) != _name(email):
        return Outcome.WRONG_ACCOUNT
    if seen.page == AUTHORIZED and CLICK in seen.worked:
        return Outcome.SUCCESS
    return Outcome.TIMEOUT


def fill(accounts: Iterable[str], environ: MutableMapping[str, str]) -> None:
    """Bring the names the browsers of ``accounts`` need and ``environ`` lacks from the operator's login shell."""
    needed = {name for account in accounts if (browser := _browser(account, environ)) for name in browser.needs()}
    unset = sorted(name for name in needed if not environ.get(name))
    if unset:
        environ.update(operator_env.exported(environ, unset))


def missing(account: str, environ: Mapping[str, str]) -> list[str]:
    """The names of what the browser of ``account`` lacks here; nothing for an account no table of this machine names."""
    row = _row(account, environ)
    if row is None:
        return []
    browser = _registered(*row)
    if browser is None:
        return [row[2]]
    unset = [name for name in browser.needs() if not environ.get(name)]
    return unset if _found(browser.command, environ) else [*unset, browser.command]


def held(account: str, environ: Mapping[str, str]) -> bool:
    """Whether the browser of ``account`` belongs to this machine: its row, its settings and its command are here."""
    return _browser(account, environ) is not None and not missing(account, environ)


def authorize(link: str, account: str, environ: Mapping[str, str], timeout: float = BUDGET.browser) -> Outcome:
    browser = _browser(account, environ)
    selected = profiles.for_account(account, environ)
    if browser is None or selected is None or not all(environ.get(name) for name in browser.needs()):
        return Outcome.BROWSER_NOT_REACHABLE
    try:
        profiles.open_url(selected[1], link, environ)
    except (OSError, subprocess.SubprocessError):
        return Outcome.BROWSER_NOT_REACHABLE
    browser = replace(browser, command=_found(browser.command, environ) or browser.command)
    env = {**claude.route(environ), **{name: environ[name] for name in browser.needs()}}
    with tempfile.TemporaryDirectory(prefix="login-browser-", ignore_cleanup_errors=True) as snapshots:
        command = _command(browser, snapshots, environ)
        stream = _run(command, env, ASK.format(link=link, email=browser.email), timeout)
    return Outcome.TIMEOUT if stream is None else _decide(_seen(stream), browser.email)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.master_login_browser",
        description="Click the authorization page whose link stands on stdin, and print the outcome.",
    )
    parser.add_argument("account", help="the account, as its email or as the login list prints it")
    outcome = authorize(sys.stdin.readline().strip(), parser.parse_args(argv).account, os.environ)
    print(outcome)
    return int(outcome is not Outcome.SUCCESS)


if __name__ == "__main__":
    raise SystemExit(main())
