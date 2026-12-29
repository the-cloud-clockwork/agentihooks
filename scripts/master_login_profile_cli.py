from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from scripts import master_claude_login as login
from scripts import master_login_profiles as profiles

if TYPE_CHECKING:
    from scripts import claude_login as cli
    from scripts.openbao_step import Console


def choose(
    number: int, environ: Mapping[str, str], console: Console, directory: str | None = None
) -> profiles.Profile | None:
    expected = returned(login.home(number))
    if directory is not None:
        return profiles.select(number, expected, environ, directory)
    try:
        if str(number) in profiles.rows():
            return profiles.bound(number, expected or profiles.rows()[str(number)]["email"], environ)
    except profiles.ProfileRefused as exc:
        print(str(exc))
    found = sorted(profiles.discover(environ), key=lambda row: not profiles.same_email(row.email, expected))
    if not found:
        return profiles.select(number, expected, environ)
    for row in found:
        print(f"{row.directory}: {row.name}, {row.email}")
    if not console.tty():
        raise profiles.ProfileRefused("choose a listed Chrome profile with --chrome-profile DIRECTORY")
    directory = console.ask("Chrome profile directory: ").strip()
    return profiles.select(number, expected, environ, directory)


def returned(target: Path) -> str:
    try:
        value = json.loads((target / login.CONFIG).read_text()).get(login.ACCOUNT, {})
    except (OSError, ValueError):
        return ""
    return str(cast("dict[str, Any]", value).get("emailAddress") or "") if isinstance(value, dict) else ""


def verify(target: Path, expected: str, selected: profiles.Profile | None) -> str:
    account = returned(target)
    wanted = expected or (selected.email if selected else "")
    if wanted and not profiles.same_email(account, wanted):
        raise profiles.ProfileRefused(f"the returned account does not match {wanted}; nothing was stored")
    return account


def renewal_profile(number: int, account: str, environ: Mapping[str, str], attended: bool) -> profiles.Profile | None:
    account = returned(login.home(number)) or account
    try:
        if attended and environ.get("AGENTIHOOKS_CHROME_PROFILE"):
            return profiles.select(number, account, environ, environ["AGENTIHOOKS_CHROME_PROFILE"])
        found = profiles.for_account(account, {**environ, profiles.SLOT: str(number)})
        return found[1] if found else None
    except profiles.ProfileRefused as exc:
        raise login.LoginRefused(str(exc)) from exc


def remembered(number: int, selected: profiles.Profile | None, target: Path, environ: Mapping[str, str]) -> None:
    try:
        profiles.completed(number, selected, returned(target), environ)
    except profiles.ProfileRefused as exc:
        raise login.LoginRefused(str(exc)) from exc


@contextmanager
def attempt(
    target: Path, environ: Mapping[str, str], selected: profiles.Profile | None, rendered: Path
) -> Generator[tuple[Path, dict[str, str]]]:
    with tempfile.TemporaryDirectory(prefix="sign-in-", dir=target.parent) as folder:
        private = Path(folder)
        staged = private / "claude"
        staged.mkdir(mode=0o700)
        value = cast(
            "dict[str, Any]",
            json.loads((rendered / login.CONFIG).read_text()) if (rendered / login.CONFIG).is_file() else {},
        )
        value.pop(login.ACCOUNT, None)
        (staged / login.CONFIG).write_text(json.dumps(value))
        child = login.child(environ, staged)
        child["BROWSER"] = profiles.opener(selected, private)
        yield staged, child


def install(source: Path, target: Path) -> None:
    for name in (login.CONFIG, login.CREDENTIALS):
        if (source / name).is_file():
            temporary = target / f".{name}.new"
            shutil.copyfile(source / name, temporary)
            temporary.chmod(0o600)
            os.replace(temporary, target / name)


def mapping(number: int | None, directory: str | None, environ: Mapping[str, str], change: bool) -> int:
    try:
        if change:
            if number is None or directory is None:
                raise profiles.ProfileRefused("--set-browser needs --slot N and --chrome-profile DIRECTORY")
            if number not in login.numbers():
                raise profiles.ProfileRefused(login.SLOT_RANGE.format(number=number, cap=login.MAX_SLOTS))
            account = returned(login.home(number))
            if not account:
                raise profiles.ProfileRefused(login.EMPTY.format(number=number))
            selected = profiles.select(number, account, environ, directory)
            profiles.completed(number, selected, account, environ)
        for slot, row in sorted(profiles.rows().items(), key=lambda item: int(item[0])):
            if number is None or slot == str(number):
                print(f"slot {slot}: {row['email']}, Chrome {row['name']} ({row['directory']})")
    except profiles.ProfileRefused as exc:
        print(str(exc))
        return 1
    return 0


def label(number: int) -> str:
    row = profiles.rows().get(str(number), {})
    return f"Chrome {row['name']} ({row['directory']})" if row else "Chrome profile not set"


def command(options: argparse.Namespace, environ: Mapping[str, str], deps: cli.Deps) -> int | None:
    from scripts import claude_login as cli

    if options.browser_server:
        environ = {**environ, profiles.BROWSER_SERVER: options.browser_server}
    if options.browser_map or options.set_browser:
        return mapping(options.slot, options.chrome_profile, environ, options.set_browser)
    if options.list:
        return cli.listing(environ, options.slot)
    if options.remove is not None:
        return cli.removal(options.remove, options.openbao, environ, deps)
    if options.master and options.sync:
        return cli.syncing(options.slot, options.read, environ)
    if options.renew:
        if options.chrome_profile:
            return cli.renewing(options.slot, environ, deps.console, options.chrome_profile)
        return cli.renewing(options.slot, environ, deps.console)
    if options.master:
        if options.chrome_profile:
            return cli.master(options.openbao, environ, deps, options.slot, options.chrome_profile)
        return cli.master(options.openbao, environ, deps, options.slot)
    return None
