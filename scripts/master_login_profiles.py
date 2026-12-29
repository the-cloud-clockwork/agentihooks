from __future__ import annotations

import fcntl
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from hooks import config as hooks_config
from hooks.context import profile_chain
from scripts import aicode_tokens

WINDOWS_USERS = Path("/mnt/c/Users")
WINDOWS_CHROME = (
    Path("/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"),
    Path("/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
)
MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
SLOT = "AGENTIHOOKS_BROWSER_SLOT"
BROWSER_SERVER = "AGENTIHOOKS_LOGIN_BROWSER_SERVER"
MAP = "login-slot-browsers.json"


class ProfileRefused(ValueError):
    pass


def account_name(account: str) -> str:
    return aicode_tokens.slug(account) if account else ""


def same_email(left: str, right: str) -> bool:
    return left.strip().casefold() == right.strip().casefold()


def matches_account(email: str, account: str) -> bool:
    return same_email(email, account) if "@" in account else account_name(email) == account_name(account)


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _windows(path: Path) -> str:
    parts = path.parts
    if len(parts) > 3 and parts[1] == "mnt" and len(parts[2]) == 1:
        return parts[2].upper() + ":\\" + "\\".join(parts[3:])
    return str(path)


@dataclass(frozen=True)
class Profile:
    email: str
    directory: str
    name: str
    user_data: Path
    executable: str

    def command(self) -> list[str]:
        folder = _windows(self.user_data) if self.executable.endswith(".exe") else str(self.user_data)
        return [self.executable, f"--user-data-dir={folder}", f"--profile-directory={self.directory}"]


def _locations(environ: Mapping[str, str]) -> list[tuple[Path, str]]:
    home = Path(environ.get("HOME", str(Path.home())))
    if (
        environ.get("WSL_DISTRO_NAME")
        or environ.get("WSL_INTEROP")
        or (sys.platform == "linux" and "microsoft" in platform.release().lower())
    ):
        locations: list[tuple[Path, str]] = []
        for folder in sorted(WINDOWS_USERS.glob("*/AppData/Local/Google/Chrome/User Data")):
            candidates = (*WINDOWS_CHROME, folder.parent / "Application" / "chrome.exe")
            executable = next((str(path) for path in candidates if path.is_file()), "")
            if executable:
                locations.append((folder, executable))
        return locations
    if sys.platform == "darwin":
        return [(home / "Library/Application Support/Google/Chrome", str(MAC_CHROME))] if MAC_CHROME.is_file() else []
    executable = next(
        (
            found
            for name in ("google-chrome", "google-chrome-stable", "chrome")
            if (found := shutil.which(name, path=environ.get("PATH", "")))
        ),
        "",
    )
    folder = Path(environ.get("XDG_CONFIG_HOME", str(home / ".config"))) / "google-chrome"
    return [(folder, executable)] if executable else []


def discover(environ: Mapping[str, str]) -> tuple[Profile, ...]:
    found: list[Profile] = []
    for folder, executable in _locations(environ):
        metadata = _read(folder / "Local State").get("profile", {})
        if not isinstance(metadata, dict):
            continue
        cache = cast("dict[str, Any]", metadata).get("info_cache", {})
        if not isinstance(cache, dict):
            continue
        for directory, value in sorted(cast("dict[str, Any]", cache).items()):
            if (
                not isinstance(value, dict)
                or Path(directory).name != directory
                or "\\" in directory
                or directory in (".", "..")
            ):
                continue
            row = cast("dict[str, Any]", value)
            email = row.get("user_name", "")
            if isinstance(email, str) and "@" in email and (folder / directory).is_dir():
                found.append(Profile(email, directory, str(row.get("name") or directory), folder, executable))
    return tuple(found)


def rows() -> dict[str, dict[str, str]]:
    data = _read(hooks_config.AGENTIHOOKS_HOME / MAP)
    return {
        key: value
        for key, value in data.items()
        if isinstance(value, dict) and all(isinstance(item, str) for item in cast("dict[str, object]", value).values())
    }


def _refused(number: int, account: str) -> ProfileRefused:
    return ProfileRefused(
        f"{account}: slot {number} needs a signed-in Chrome profile; sign in to that account in Chrome, then run agentihooks claude login --master --slot {number} --chrome-profile DIRECTORY"
    )


def bound(number: int, account: str, environ: Mapping[str, str]) -> Profile:
    row = rows().get(str(number), {})
    if matches_account(row.get("email", ""), account):
        for profile in discover(environ):
            if (
                profile.directory == row.get("directory")
                and str(profile.user_data) == row.get("user_data")
                and same_email(profile.email, row.get("email", ""))
            ):
                return profile
    raise _refused(number, account if "@" in account else row.get("email") or account)


def select(number: int, account: str, environ: Mapping[str, str], directory: str | None = None) -> Profile | None:
    if directory is None and not _locations(environ):
        return None
    if directory is None and str(number) in rows():
        return bound(number, account or rows()[str(number)]["email"], environ)
    found = discover(environ)
    if not found and directory is None:
        if _locations(environ):
            raise _refused(number, account or "new account")
        return None
    matches = [
        profile
        for profile in found
        if profile.directory == directory and (not account or matches_account(profile.email, account))
    ]
    if len(matches) == 1:
        return matches[0]
    raise _refused(number, account or "new account")


def _server(email: str, environ: Mapping[str, str]) -> dict[str, str]:
    state = cast("dict[str, Any]", cast("Any", profile_chain).read_state())
    wanted = environ.get(BROWSER_SERVER)
    for _, root in profile_chain.bundle_roots(state):
        if wanted:
            for path in sorted(root.glob("profiles/*/.claude/.mcp.json")):
                entries = _read(path).get("mcpServers", {})
                if isinstance(entries, dict) and wanted in cast("dict[str, Any]", entries):
                    return {"server_profile": str(path.parent.parent), "server": wanted}
        else:
            for path in sorted(root.glob("profiles/*/login-browsers.json")):
                for account, server in _read(path).items():
                    if isinstance(server, str) and same_email(account, email):
                        return {"server_profile": str(path.parent), "server": server}
    if wanted:
        raise ProfileRefused(
            f"{email}: browser server {wanted} is not registered here; choose an installed browser server"
        )
    return {}


def completed(number: int, profile: Profile | None, account: str, environ: Mapping[str, str]) -> None:
    if profile is not None and not same_email(profile.email, account):
        raise ProfileRefused(f"slot {number}: the returned account does not match {profile.email}; nothing was stored")
    if profile is None:
        matches = [item for item in discover(environ) if same_email(item.email, account)]
        profile = matches[0] if len(matches) == 1 else None
    if profile is None:
        return
    current = [item for item in discover(environ) if item == profile]
    if not current:
        raise _refused(number, profile.email)
    folder = hooks_config.AGENTIHOOKS_HOME
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{MAP}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stored = rows()
        previous = stored.get(str(number), {})
        server = (
            {key: previous[key] for key in ("server_profile", "server") if key in previous}
            if previous.get("email") == profile.email
            else {}
        )
        stored[str(number)] = {
            "email": profile.email,
            "directory": profile.directory,
            "name": profile.name,
            "user_data": str(profile.user_data),
            **(
                _server(profile.email, environ)
                if environ.get(BROWSER_SERVER)
                else (server or _server(profile.email, environ))
            ),
        }
        descriptor, name = tempfile.mkstemp(prefix=f".{MAP}.", dir=folder)
        try:
            with os.fdopen(descriptor, "w") as stream:
                json.dump(stored, stream, indent=2)
                stream.write("\n")
            os.replace(name, folder / MAP)
        finally:
            Path(name).unlink(missing_ok=True)


def for_account(account: str, environ: Mapping[str, str]) -> tuple[int, Profile] | None:
    selected = environ.get(SLOT)
    matches: list[tuple[int, Profile]] = []
    for number, row in rows().items():
        if (
            not number.isdigit()
            or (selected and selected != number)
            or not matches_account(row.get("email", ""), account)
        ):
            continue
        try:
            matches.append((int(number), bound(int(number), account, environ)))
        except ProfileRefused:
            continue
    return matches[0] if len(matches) == 1 else None


def open_url(profile: Profile, url: str, environ: Mapping[str, str]) -> None:
    process = subprocess.Popen(
        [*profile.command(), url],
        env=dict(environ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    threading.Thread(target=process.wait, daemon=True).start()


def opener(profile: Profile | None, folder: Path) -> str:
    if profile is None:
        return "true"
    path = folder / "open-chrome"
    path.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        + shlex.join(profile.command())
        + ' "$@" </dev/null >/dev/null 2>&1 &\n'
    )
    path.chmod(0o700)
    return str(path)
