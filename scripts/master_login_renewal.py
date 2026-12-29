"""A stored claude ai login signed in again while sessions run on its slot.

Native Claude signs in within a private folder beside the slot. The new login is stored through
master_claude_login.publish only after every check here, and the slot takes it through master_claude_login.sync. Every
other end removes the folder, and the slot, its holders and the record stay as they were.
"""

import fcntl
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from scripts import aicode_tokens, master_login_browser, openbao_kv
from scripts import master_claude_login as login
from scripts import master_login_native as native
from scripts.master_login_browser import Outcome
from scripts.master_login_chain import _stop_login  # pyright: ignore[reportPrivateUsage]
from scripts.routing import native_login

FOLDER = "renew"
LOCK = "login-renewal.lock"
TRIES = "login-tries.json"
STARTED = "started, no result yet"
LINK_S = 30.0
FINISH_S = 30.0
OPENER = '#!/bin/sh\numask 077\nprintf %s "$1" > {link}.part && mv {link}.part {link}\n'
NO_STORE = f"a renewal stores the new login in OpenBao and needs {openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV}"
BUSY = "another renewal runs on this machine"
NO_LINK = "claude auth login opened no authorization link"
CLICK = "the browser authorization ended in {outcome}"
UNFINISHED = "claude auth login did not end after the click"
EXITED = "claude auth login exited {code}"
NO_LOGIN = "claude auth login left no login"
OTHER = "claude auth login signed in to {found} and not to {account}"
NO_ANSWER = "the service gave no answer on the new login"
NOT_LATER = "the new login ends no later than the login it replaces"
NOT_STORED = "OpenBao did not take the new login"
NOT_SAVED = "the new login is not saved in OpenBao: its record does not hold it after the write"
NOT_READ = "OpenBao took the new login, but its record could not be read back: {error}"
RENEWED = (
    "master login slot {number} ({account}) signed in again, it ends {ends}; saved in OpenBao, read back from its "
    "record; {taken}"
)
TAKEN = "this slot runs on it"
WAITING = "this slot takes it at its next sync"
DATE = "%Y-%m-%d %H:%M UTC"
SIGNED_IN = "signed in again"
BROKE = "the renewal broke off with {error}"
PERSON = tuple(
    CLICK.format(outcome=outcome) for outcome in (Outcome.CAPTCHA, Outcome.SIGNED_OUT, Outcome.WRONG_ACCOUNT)
)

SignIn = Callable[[Mapping[str, str], Path, str], str]


class Try(TypedDict):
    """``hand`` stands only in a try by the person at a terminal."""

    at: float
    account: str
    result: str
    hand: NotRequired[bool]


def by_hand(environ: Mapping[str, str], target: Path, account: str) -> str:
    from scripts import master_login_profile_cli as profile_cli
    from scripts import master_login_profiles as profiles

    number = int(environ.get(profiles.SLOT) or login.slot())
    expected = profile_cli.returned(login.home(number)) or account
    try:
        selected = profiles.select(number, expected, environ, environ.get("AGENTIHOOKS_CHROME_PROFILE"))
    except profiles.ProfileRefused as exc:
        return str(exc)
    argv = [shutil.which("claude") or "claude", *login.SETTINGS, *login.LOGIN]
    child = {**login.child(environ, target), "BROWSER": profiles.opener(selected, target.parent)}
    code = subprocess.run(argv, env=child, stderr=subprocess.STDOUT).returncode
    return EXITED.format(code=code) if code else ""


def _link(path: Path, process: "subprocess.Popen[str]") -> str | None:
    until = time.monotonic() + LINK_S
    while not path.is_file() and process.poll() is None and time.monotonic() < until:
        time.sleep(0.1)
    return native.authorization_url(path.read_text()) if path.is_file() else None


def by_browser(environ: Mapping[str, str], target: Path, account: str) -> str:
    """Sign in through the browser that holds the account, with nobody at the keyboard; why it failed, if it did.
    The link native Claude opens stands only in the private folder that is removed with the try."""
    from scripts import master_login_profile_cli as profile_cli
    from scripts import master_login_profiles as profiles

    number = int(environ.get(profiles.SLOT) or login.slot())
    expected = profile_cli.returned(login.home(number)) or account
    if profiles.for_account(expected, environ) is None:
        return f"{account}: no valid Chrome profile map; run agentihooks claude login --master --slot N --set-browser --chrome-profile DIRECTORY"
    path, opener = target.parent / "link", target.parent / "open"
    opener.write_text(OPENER.format(link=shlex.quote(str(path))))
    opener.chmod(login.PRIVATE_DIR)
    with native.start(environ, target, _stop_login, str(opener)) as attempt:
        link = _link(path, attempt.process)
        if link is None:
            return NO_LINK
        outcome = master_login_browser.authorize(link, account, environ)
        if outcome is not Outcome.SUCCESS:
            return CLICK.format(outcome=outcome)
        try:
            code = attempt.process.wait(FINISH_S)
        except subprocess.TimeoutExpired:
            return UNFINISHED
    return EXITED.format(code=code) if code else ""


@contextmanager
def _alone() -> Generator[None]:
    with (Path(login.hooks_config.AGENTIHOOKS_HOME) / LOCK).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise login.LoginRefused(BUSY) from None
        yield


@contextmanager
def _private(number: int) -> Generator[Path]:
    """A new folder for one sign in beside slot ``number``, without what a killed try left there."""
    folder = login.root(number) / FOLDER
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(mode=login.PRIVATE_DIR)
    try:
        target = folder / "claude"
        target.mkdir(mode=login.PRIVATE_DIR)
        yield target
    finally:
        shutil.rmtree(folder)


def _ends(target: Path) -> int:
    return login.order(login._grant(target))[0]  # pyright: ignore[reportPrivateUsage]


def _account(target: Path) -> str:
    read = cast("Callable[[Path], dict[str, dict[str, str]]]", login._read)  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    email = read(target / login.CONFIG).get(login.ACCOUNT, {}).get("emailAddress")
    return aicode_tokens.slug(email) if email else "no account"


def _refusal(environ: Mapping[str, str], target: Path, account: str, replaced: int) -> str:
    """Why the login in ``target`` may not replace the login of ``account`` whose sign in ends at ``replaced``."""
    if not (target / login.CREDENTIALS).is_file():
        return NO_LOGIN
    found = _account(target)
    if found != account:
        return OTHER.format(found=found, account=account)
    child = login.child(environ, target, account)
    try:
        native_login.check(child, account)
    except native_login.LoginError as exc:
        return str(exc)
    if not native_login.answered(child, account):
        return NO_ANSWER
    return "" if _ends(target) > replaced else NOT_LATER


def _signed_in(environ: Mapping[str, str], target: Path, account: str, sign_in: SignIn) -> str:
    try:
        return sign_in(environ, target, account)
    except OSError as exc:
        return exc.strerror or str(exc)


def _tries() -> dict[str, Try]:
    read = cast("Callable[[Path], dict[str, Try]]", login._read)  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    return read(Path(login.hooks_config.AGENTIHOOKS_HOME) / TRIES)


@contextmanager
def _recorded(number: int, account: str, hand: bool) -> Generator[None]:
    """Keep this try of slot ``number`` as its last one, from before the sign in, so a killed one counts as well."""
    write = cast("Callable[[Path, dict[str, Try]], None]", login._write)  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    at, path = time.time(), Path(login.hooks_config.AGENTIHOOKS_HOME) / TRIES

    def keep(result: str) -> None:
        found = Try(at=at, account=account, result=result)
        if hand:
            found["hand"] = True
        write(path, {**_tries(), str(number): found})

    keep(STARTED)
    try:
        yield
    except (login.LoginRefused, openbao_kv.OpenBaoError) as exc:
        keep(str(exc))
        raise
    except Exception as exc:
        keep(BROKE.format(error=type(exc).__name__))
        raise
    keep(SIGNED_IN)


def last_try(number: int) -> Try | None:
    """The last try on the login slot ``number`` holds, by the clock or by hand; None for a login never tried here."""
    found = _tries().get(str(number))
    return found if found and found["account"] == login.login_account(number) else None


def proven() -> bool:
    """Whether the last try of some slot on this machine signed it in again."""
    return any(found["result"] == SIGNED_IN for found in _tries().values())


def tried(number: int) -> str:
    """The last try of slot ``number`` in words."""
    found = last_try(number)
    if found is None:
        return "no renewal tried"
    return f"last try {time.strftime(DATE, time.gmtime(found['at']))}: {found['result']}"


def needs_person(number: int) -> bool:
    """Whether the last try of slot ``number`` met a page only a person can pass."""
    found = last_try(number)
    return found is not None and found["result"] in PERSON


def _unsaved(bao: openbao_kv.OpenBao, number: int, target: Path) -> str:
    """Why the record of slot ``number``, read after the write, does not show the login in ``target`` as saved. A
    refresh keeps the end of a sign in, so a login another machine refreshed meanwhile is still the saved one."""
    try:
        found = login.stored_grant(openbao_kv.read(bao, login.creds(number))[0])
    except openbao_kv.OpenBaoError as exc:
        return NOT_READ.format(error=exc)
    return "" if found.get(login.RENEWAL) and login.order(found)[0] == _ends(target) else NOT_SAVED


def renew(number: int, environ: Mapping[str, str], sign_in: SignIn) -> str:
    from scripts import master_login_profile_cli as profile_cli
    from scripts import master_login_profiles as profiles

    account = login.logins().get(number)
    if not account:
        raise login.LoginRefused(login.EMPTY.format(number=number))
    bao = openbao_kv.from_env(environ)
    if bao is None:
        raise login.LoginRefused(NO_STORE)
    native_sign_in = sign_in in (by_hand, by_browser)
    selected = profile_cli.renewal_profile(number, account, environ, sign_in is by_hand) if native_sign_in else None
    with _alone(), _recorded(number, account, sign_in is by_hand), _private(number) as target:
        record = openbao_kv.read(bao, login.creds(number))[0]
        refused = _signed_in({**environ, profiles.SLOT: str(number)}, target, account, sign_in)
        stored = login.stored_grant(record)
        local = login.slot_grant(number)
        dead = login.stored_dead(record)
        previous = max(
            0 if dead else login.order(stored)[0],
            0 if dead and login.digest(local) == login.digest(stored) else _ends(login.home(number)),
        )
        hand = sign_in is by_hand
        refused = refused or _refusal(environ, target, account, 0 if hand else previous)
        if refused:
            raise login.LoginRefused(refused)
        try:
            profile_cli.verify(target, profile_cli.returned(login.home(number)), selected)
        except profiles.ProfileRefused as exc:
            raise login.LoginRefused(str(exc)) from exc
        if not login.publish(bao, target, 0, number=number, replaces=stored if hand else None):
            raise login.LoginRefused(NOT_STORED)
        if unsaved := _unsaved(bao, number, target):
            raise login.LoginRefused(unsaved)
        if native_sign_in:
            profile_cli.remembered(number, selected, target, environ)
        login.note(login.root(number), target, "login")
        ends = time.strftime(DATE, time.gmtime(_ends(target) / 1000))
    taken = TAKEN if login.sync(environ, number) == login.TAKE else WAITING
    return RENEWED.format(number=number, account=account, ends=ends, taken=taken)
