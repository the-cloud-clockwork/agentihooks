import argparse
import fcntl
import functools
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import tty
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from hooks.context.account_sessions import TOKEN_PREFIX
from scripts import (
    aicode_tokens,
    master_login_history,
    master_login_provenance,
    openbao_kv,
    openbao_step,
    pane_restore,
    term_colors,
)
from scripts.openbao_step import Console, StoreRefused

PROG = "agentihooks claude login"
SET_RAW: Callable[..., Any] = tty.setraw
TOKEN = re.compile(r"sk-ant-oat01-[A-Za-z0-9_\-]{20,}")
ESCAPES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
COLUMNS = 1000
PIXELS = (0, 0)
WINSIZE = "HHHH"
CHUNK = 65536
WAIT_S = 10
SIGNALS = (signal.SIGTERM, signal.SIGHUP)
ASK_SLUG = "Slug (the email of the target account): "
STEP_SIGN_IN = "Step 1/3: sign in to the account in the browser"
PRIVATE_WINDOW = "use a private window for the account you want"
STEP_BLOCK = "Step 2/3: writing the token block"
STEP_STORE = "Step 3/3: storing it in OpenBao"
NO_TOKEN = "no token found (claude setup-token exited {code}); nothing written"
NO_SLUG = "a slug is required off a terminal"
CANNOT_RUN = "cannot run {binary}: {reason}"
SUMMARY = "{name} written to {rc} ({length} chars). run: source {rc}"
STEP_MASTER = "Sign in to the master claude ai account in the browser; the login stays in {home}"
MASTER_FAILED = "claude auth login exited {code}; the master login is unchanged"
STEP_RECOVERY = "Storing the master login recovery copy in OpenBao"
MASTER_SLUG = "--master takes no slug: the master login is one home per slot for every swarm"
SLOT_NEEDS_MASTER = "--slot picks a master login slot and needs --master"
LISTED = "slot {number}: {account}, {state}, 5h {five:.0f}% used, 7d {week:.0f}% used"
SHOWN = 5
HELD_BACK = ", sessions read it, so its renewal waits until {until}"
NONE_STORED = "no master claude ai login is stored: run agentihooks claude login --master"
REMOVED = "master login slot {number} ({account}) removed"
SYNCED = "master login slot {number} ({account}): {way}{mode}; here {here}; stored {stored}"
READ_ONLY = ", read only"
RENEW_NEEDS_MASTER = "--renew signs in a master login slot again and needs --master"
RENEW_STORES = "--renew stores the new login in OpenBao and takes no --no-openbao"
RENEW_ALONE = "--renew stands alone and takes no --sync, --list or --remove"
UNCHANGED = "master login slot {number} is unchanged: {reason}"
SYNC_NEEDS_MASTER = "--sync brings a master login slot and its record to one login and needs --master"
READ_NEEDS_SYNC = "--read only names the way of a sync and needs --sync"
NO_STORE = "OPENBAO_URL and OPENBAO_TOKEN are not set: the master login has no record to sync with"
KEPT = "the OpenBao record {record} would restore this login at the next master launch: rerun with --openbao"
_write = os.write


@dataclass(frozen=True)
class Terminal:
    stdin: int
    stdout: int
    tty: bool
    rows: int
    get_mode: Callable[..., Any] = termios.tcgetattr
    set_mode: Callable[..., Any] = termios.tcsetattr
    raw: Callable[..., Any] = SET_RAW

    @classmethod
    def current(cls) -> "Terminal":
        return cls(sys.stdin.fileno(), sys.stdout.fileno(), sys.stdin.isatty(), shutil.get_terminal_size().lines)


def extract(captured: bytes) -> str:
    return max(TOKEN.findall(ESCAPES.sub("", captured.decode(errors="replace"))), key=len, default="")


def _write_all(fd: int, data: bytes) -> bool:
    try:
        while data:
            data = data[_write(fd, data) :]
    except OSError:
        return False
    return True


def _pump(master: int, terminal: Terminal, forward: bool) -> bytes:
    captured = bytearray()
    sources = [master, terminal.stdin] if forward else [master]
    while True:
        ready = select.select(sources, [], [])[0]
        if terminal.stdin in ready:
            data = os.read(terminal.stdin, CHUNK)
            if not (data and _write_all(master, data)):
                sources = [master]
        if master in ready:
            try:
                data = os.read(master, CHUNK)
            except OSError:
                return bytes(captured)
            if not data:
                return bytes(captured)
            captured += data
            _write_all(terminal.stdout, data)


def _interrupt(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


def _relay(master: int, terminal: Terminal) -> bytes:
    saved = terminal.get_mode(terminal.stdin) if terminal.tty else None
    previous = {number: signal.signal(number, _interrupt) for number in SIGNALS}
    try:
        if saved is not None:
            terminal.raw(terminal.stdin)
        return _pump(master, terminal, saved is not None)
    finally:
        if saved is not None:
            terminal.set_mode(terminal.stdin, termios.TCSADRAIN, saved)
        for number, handler in previous.items():
            signal.signal(number, handler)


def _reap(child: subprocess.Popen[bytes]) -> int:
    try:
        return child.wait(timeout=WAIT_S)
    except subprocess.TimeoutExpired:
        child.kill()
        return child.wait()


def run(argv: list[str], terminal: Terminal) -> tuple[int, bytes]:
    """The child's window is COLUMNS wide so the token prints on one line instead of being hard-wrapped."""
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack(WINSIZE, terminal.rows, COLUMNS, *PIXELS))
        child = subprocess.Popen(argv, preexec_fn=functools.partial(os.login_tty, slave))
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    try:
        captured = _relay(master, terminal)
    except BaseException:
        child.kill()
        raise
    finally:
        os.close(master)
        code = _reap(child)
    return code, captured


def setup_token(argv: list[str]) -> tuple[int, bytes]:
    return run(argv, Terminal.current())


def _fail(message: str) -> None:
    print(term_colors.red(f"{PROG}: {message}"), file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG)
    parser.add_argument("slug", nargs="?")
    parser.add_argument("--master", action="store_true")
    parser.add_argument("--slot", type=int)
    parser.add_argument("--provenance", type=int, metavar="SLOT")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--remove", type=int, metavar="SLOT")
    parser.add_argument("--sync", action="store_true")
    parser.add_argument("--read", action="store_true")
    parser.add_argument("--renew", action="store_true")
    parser.add_argument("--chrome-profile", metavar="DIRECTORY")
    parser.add_argument("--browser-server", metavar="NAME")
    parser.add_argument("--browser-map", action="store_true")
    parser.add_argument("--set-browser", action="store_true")
    store = parser.add_mutually_exclusive_group()
    store.add_argument("--openbao", action="store_true", default=None)
    store.add_argument("--no-openbao", dest="openbao", action="store_false")
    return parser


def _validate(options: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if (
        options.chrome_profile or options.browser_server or options.browser_map or options.set_browser
    ) and not options.master:
        parser.error("browser profile flags need --master")
    if (options.browser_map or options.set_browser) and (
        options.renew or options.sync or options.list or options.remove is not None
    ):
        parser.error("browser mapping flags are used alone")
    if options.master and options.slug:
        parser.error(MASTER_SLUG)
    if options.slot is not None and not options.master:
        parser.error(SLOT_NEEDS_MASTER)
    if options.renew and not options.master:
        parser.error(RENEW_NEEDS_MASTER)
    if options.renew and options.openbao is False:
        parser.error(RENEW_STORES)
    if options.renew and (options.sync or options.list or options.remove is not None):
        parser.error(RENEW_ALONE)
    if options.sync and not options.master:
        parser.error(SYNC_NEEDS_MASTER)
    if options.read and not options.sync:
        parser.error(READ_NEEDS_SYNC)


def _raw_slug(given: str | None, console: Console, parser: argparse.ArgumentParser) -> str | None:
    if given is None and not console.tty():
        parser.print_usage(sys.stderr)
        _fail(NO_SLUG)
        return None
    print(term_colors.blue(aicode_tokens.SLUG_NOTE.format(prefix=TOKEN_PREFIX)))
    return given if given is not None else console.ask(term_colors.yellow(ASK_SLUG)).strip()


def _capture(runner: Callable[[list[str]], tuple[int, bytes]]) -> tuple[int, str]:
    print(term_colors.blue(STEP_SIGN_IN))
    print(term_colors.yellow(PRIVATE_WINDOW))
    sys.stdout.flush()
    argv = [shutil.which("claude") or "claude", "setup-token"]
    try:
        code, captured = runner(argv)
    except OSError as exc:
        _fail(CANNOT_RUN.format(binary=argv[0], reason=exc.strerror or exc))
        return 1, ""
    token = extract(captured)
    failed = code or not token
    if failed:
        _fail(NO_TOKEN.format(code=code))
    return (code or 1) if failed else 0, token


@dataclass(frozen=True)
class Deps:
    console: Console
    opener: Callable[..., Any] | None = None
    run: Callable[..., Any] = subprocess.run
    render: Callable[[str], Path] | None = None


def _rendered(profile: str) -> Path:
    from scripts.profiles import render

    render.render_claude(profile, strict=False)
    return cast(Path, render.profile_dir(profile)) / "claude"


def master(
    openbao: bool | None,
    environ: Mapping[str, str],
    deps: Deps,
    slot: int | None = None,
    chrome_profile: str | None = None,
) -> int:
    from scripts import master_claude_login as login
    from scripts import master_login_profile_cli as profile_cli
    from scripts import master_login_profiles as profiles

    if slot is not None and not 1 <= slot <= login.MAX_SLOTS:
        _fail(login.SLOT_RANGE.format(number=slot, cap=login.MAX_SLOTS))
        return 2
    argv = [shutil.which("claude") or "claude", *login.SETTINGS, *login.LOGIN]
    try:
        number = login.empty() if slot is None else slot
        os.environ[login.SLOT_ENV] = str(number)
        with login.holding(PROG, os.getpid(), alone=True) as epoch:
            selected = profile_cli.choose(number, environ, deps.console, chrome_profile)
            expected = profile_cli.returned(login.home(number))
            rendered = (deps.render or _rendered)(login.LANE)
            target = login.home(number)
            print(term_colors.blue(STEP_MASTER.format(home=target)))
            with profile_cli.attempt(target, environ, selected, rendered) as (staged, child):
                try:
                    code = deps.run(argv, env=child).returncode
                except OSError as exc:
                    _fail(CANNOT_RUN.format(binary=argv[0], reason=exc.strerror or exc))
                    return 1
                if code:
                    _fail(MASTER_FAILED.format(code=code))
                    return code
                account = profile_cli.verify(staged, expected, selected)
                target = login.build(rendered)
                profile_cli.install(staged, target)
            master_login_provenance.completed(target.parent, epoch)
            login.note(target.parent, target, "login")
    except (login.LoginRefused, profiles.ProfileRefused) as exc:
        _fail(str(exc))
        return 1
    try:
        bao = cast("Callable[..., Any]", openbao_step.target)(openbao, environ, deps.console, deps.opener)
    except StoreRefused as exc:
        master_login_provenance.publication(target.parent, "store_refused", epoch)
        _fail(str(exc))
        return 1
    if bao is not None:
        print(term_colors.blue(STEP_RECOVERY))
        try:
            login.publish(bao, target, epoch, replace=True)
        except openbao_kv.OpenBaoError as exc:
            _fail(str(exc))
            return 1
    else:
        master_login_provenance.publication(target.parent, "disabled", epoch)
    try:
        profiles.completed(number, selected, account, environ)
    except profiles.ProfileRefused as exc:
        _fail(str(exc))
        return 1
    if slot is not None:
        login.use(slot)
    return 0


def _used(sessions: int) -> str:
    return f"in use by {sessions} session{'s' if sessions > 1 else ''}" if sessions else "in use"


def _history(number: int, environ: Mapping[str, str], newest: int | None = None) -> None:
    from scripts import master_claude_login as login

    rows = master_login_history.rows(login.root(number), number, openbao_kv.from_env(environ))
    for row in rows[-newest:] if newest else rows:
        print(master_login_history.words(row))


def listing(environ: Mapping[str, str] | None = None, slot: int | None = None) -> int:
    """Print each stored login with the newest events of its history, or slot ``slot`` alone with all of them, also
    once it lost its login."""
    import time

    from scripts import master_claude_login as login
    from scripts import master_login_renewal, master_logins
    from scripts.routing import login_clock, login_clock_holders, login_expiry

    environ = os.environ if environ is None else environ
    if slot is not None and slot not in login.numbers():
        _fail(login.SLOT_RANGE.format(number=slot, cap=login.MAX_SLOTS))
        return 2
    observed = login_clock_holders.snapshot()
    found, read, waits = login.logins(), login.readers(), login_clock.held_back(time.time(), observed)
    if slot is not None:
        found = {number: account for number, account in found.items() if number == slot}
    if not found:
        print(NONE_STORED if slot is None else login.EMPTY.format(number=slot))
    for number, account in found.items():
        used = [_used(read[number])] if number in read else []
        held = ", ".join([*sorted(login.holders(login.root(number))), *used]) or "free"
        if number in observed.protected:
            held += f", protected: {observed.protected[number]}"
        five, week, _ = master_logins.usage(account, time.time())
        model = master_logins.fable_usage(account, time.time())
        ends = login_expiry.date(login.refresh_expires(number))
        until = HELD_BACK.format(until=login_expiry.date(int(waits[number] * 1000))) if number in waits else ""
        from scripts.master_login_profile_cli import label

        print(
            LISTED.format(number=number, account=account or "unknown", state=held, five=five, week=week)
            + f", {label(number)}"
            + f", {model}, ends {ends}, {master_login_renewal.tried(number)}{until}"
        )
        if slot is None:
            _history(number, environ, SHOWN)
    if slot is not None:
        _history(slot, environ)
    return 0


def provenance(number: int) -> int:
    from scripts import master_claude_login as login

    if not 1 <= number <= login.MAX_SLOTS:
        _fail(login.SLOT_RANGE.format(number=number, cap=login.MAX_SLOTS))
        return 2
    print(json.dumps({"slot": number, **master_login_provenance.read(login.root(number))}, sort_keys=True))
    return 0


def syncing(number: int | None, read: bool, environ: Mapping[str, str]) -> int:
    """Bring one slot of this machine and its OpenBao record to one login and print the way taken, keys never."""
    from scripts import master_claude_login as login

    number = number or login.slot()
    if number not in login.numbers():
        _fail(login.SLOT_RANGE.format(number=number, cap=login.MAX_SLOTS))
        return 2
    if openbao_kv.from_env(environ) is None:
        _fail(NO_STORE)
        return 1
    found = login.sync(environ, number, read)
    here, kept = login.marks(openbao_kv.from_env(environ), number)
    account = login.login_account(number) or "unknown"
    mode = READ_ONLY if read else ""
    print(SYNCED.format(number=number, account=account, way=found, mode=mode, here=here, stored=kept))
    return int(found in (login.UNPUBLISHED, login.OTHER, login.UNREAD))


def renewing(
    number: int | None, environ: Mapping[str, str], console: Console, chrome_profile: str | None = None
) -> int:
    from scripts import master_claude_login as login
    from scripts import master_login_profile_cli as profile_cli
    from scripts import master_login_profiles as profiles
    from scripts import master_login_renewal as renewal
    from scripts.routing import login_clock_state

    number = login.slot() if number is None else number
    if number not in login.numbers():
        _fail(login.SLOT_RANGE.format(number=number, cap=login.MAX_SLOTS))
        return 2
    attended = bool(chrome_profile) or (console.tty() and sys.stdout.isatty())
    try:
        given = dict(environ)
        if attended:
            selected = profile_cli.choose(number, environ, console, chrome_profile)
            if selected is not None:
                given["AGENTIHOOKS_CHROME_PROFILE"] = selected.directory
        with nullcontext() if attended else login_clock_state.alone():
            print(renewal.renew(number, given, renewal.by_hand if attended else renewal.by_browser))
    except (login.LoginRefused, profiles.ProfileRefused, openbao_kv.OpenBaoError) as exc:
        _fail(UNCHANGED.format(number=number, reason=exc))
        if renewal.needs_person(number):
            from scripts.routing import login_notices

            login_notices.check()
        return 1
    return 0


def removal(number: int, openbao: bool | None, environ: Mapping[str, str], deps: Deps) -> int:
    from scripts import master_claude_login as login

    try:
        bao = cast("Callable[..., Any]", openbao_step.target)(openbao, environ, deps.console, deps.opener)
        if bao is None and cast("Callable[..., Any]", openbao_kv.from_env)(environ):
            raise login.LoginRefused(KEPT.format(record=login.creds(number)))
        account = login.remove(number, bao)
    except (StoreRefused, login.LoginRefused, openbao_kv.OpenBaoError) as exc:
        _fail(str(exc))
        return 1
    print(REMOVED.format(number=number, account=account or "unknown"))
    return 0


def main(
    args: list[str],
    environ: Mapping[str, str] | None = None,
    runner: Callable[[list[str]], tuple[int, bytes]] = setup_token,
    console: Console | None = None,
    opener: Callable[..., Any] | None = None,
) -> int:
    environ = os.environ if environ is None else environ
    console = console or Console()
    parser = _parser()
    options = parser.parse_args(args)
    if options.provenance is not None:
        return provenance(options.provenance)
    _validate(options, parser)
    from scripts.master_login_profile_cli import command

    handled = command(options, environ, Deps(console=console, opener=opener))
    if handled is not None:
        return handled
    raw = _raw_slug(options.slug, console, parser)
    if raw is None:
        return 2
    try:
        slug = aicode_tokens.slug(raw)
    except aicode_tokens.SlugError as exc:
        _fail(str(exc))
        return 2
    code, token = _capture(runner)
    if code:
        return code
    name = f"{TOKEN_PREFIX}{slug}"
    stale = () if raw == slug else (f"{TOKEN_PREFIX}{raw}",)
    rc = aicode_tokens.rc_file()
    print(term_colors.blue(STEP_BLOCK))
    aicode_tokens.write_rc(rc, {name: token}, stale)
    print(SUMMARY.format(name=name, rc=rc, length=len(token)))
    try:
        bao = cast("Callable[..., Any]", openbao_step.target)(options.openbao, environ, console, opener)
    except StoreRefused as exc:
        _fail(str(exc))
        return 1
    if bao is None:
        return 0
    print(term_colors.blue(STEP_STORE))
    return openbao_step.store(bao, openbao_kv.CLAUDE_CREDS, {name: token}, stale)


def dispatch(args: list[str], fallback: Callable[[list[str]], object]) -> None:
    if args[:1] == ["login"]:
        raise SystemExit(main(args[1:]))
    fallback(pane_restore.launching("claude", args, os.environ))
