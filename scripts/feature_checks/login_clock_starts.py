"""Live check that the hourly login check starts the renewal of a stored login, asked of the installed code in the bare
environment of the scheduler service, over two made up logins, a made up bundle, login shell and store, and a fake time.
Only that shell runs. It signs nobody in and opens no page."""

import io
import json
import os
from collections.abc import Callable, Mapping
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from time import gmtime, strftime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request

NOW = 1_798_200_000
HOUR_S = 3600
DAY_S = 24 * HOUR_S
NEAR, FAR = 1, 2
SERVICE_PATH = "/usr/local/bin:/usr/bin:/bin"
SERVER, COMMAND = "probe-browser", "probe-browser.exe"
NEEDED, VALUE = "PROBE_BROWSER_TOKEN", "value-of-the-probe"


def _bundle(folder: Path) -> Path:
    from scripts import master_login_profiles as profiles

    profile = folder / "profiles" / "probe"
    (profile / ".claude").mkdir(parents=True)
    chrome = folder.parent / "chrome"
    rows: dict[str, dict[str, str]] = {}
    cache: dict[str, dict[str, str]] = {}
    for number in (NEAR, FAR):
        directory, email = f"Profile {number}", f"probe{number}@example.com"
        (chrome / directory).mkdir(parents=True)
        cache[directory] = {"user_name": email, "name": directory}
        rows[str(number)] = {
            "email": email,
            "directory": directory,
            "name": directory,
            "user_data": str(chrome),
            "server_profile": str(profile),
            "server": SERVER,
        }
    (chrome / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    (folder.parent / profiles.MAP).write_text(json.dumps(rows))
    entry: dict[str, object] = {"command": COMMAND, "args": [], "env": {"EXTENSION_TOKEN": f"${{{NEEDED}}}"}}
    (profile / ".claude" / ".mcp.json").write_text(json.dumps({"mcpServers": {SERVER: entry}}))
    return chrome


def _logins(home: Callable[[int], Path], ends: Mapping[int, int]) -> None:
    from scripts import master_claude_login as login

    for number, end in ends.items():
        home(number).mkdir(parents=True)
        grant = {"accessToken": "probe", "refreshTokenExpiresAt": end * 1000}
        (home(number) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        account = {"emailAddress": f"probe{number}@example.com"}
        (home(number) / login.CONFIG).write_text(json.dumps({login.ACCOUNT: account}))


def started() -> bool:
    """Whether the check, in the bare environment of the scheduler service, starts nothing until a login is seven days
    from its end, then its renewal once and not again an hour later, and at once the renewal of a login refused with
    weeks left; and whether it names what is missing, without a value, once the browser is gone."""
    from hooks.context import profile_chain
    from scripts import master_claude_login as login
    from scripts import master_login_browser, master_login_profiles, master_login_renewal, openbao_kv
    from scripts.events import memory
    from scripts.events.config import BusConfig
    from scripts.routing import login_clock, login_clock_holders, login_schedule

    clock, signed = [NOW - 60], list[int]()
    ends = {NEAR: NOW + 7 * DAY_S, FAR: NOW + 25 * DAY_S}

    def answer(request: Request, timeout: float) -> io.BytesIO:
        return io.BytesIO(json.dumps({"data": {"data": {}, "metadata": {"version": 0}}}).encode())

    def sign_in(environ: Mapping[str, str], target: Path, account: str) -> str:
        signed.append(next(number for number in ends if login.root(number) in target.parents))
        return "a probe signs nobody in"

    def run(command: list[str], env: dict[str, str], **options: object) -> None:
        with patch.dict(os.environ, env, clear=True):
            login_clock.main()

    def hour(at: int) -> list[int]:
        clock[0] = at
        signed.clear()
        login_schedule.main()
        return list(signed)

    store = openbao_kv.OpenBao("https://probe.invalid", "probe", answer)
    time = SimpleNamespace(time=lambda: clock[0], strftime=strftime, gmtime=gmtime)
    with TemporaryDirectory() as folder, redirect_stderr(io.StringIO()) as log:
        home, windows = Path(folder), Path(folder) / "windows"
        windows.mkdir()
        (windows / COMMAND).write_text("#!/bin/sh\n")
        (windows / COMMAND).chmod(0o755)
        (home / ".profile").write_text(f"export {NEEDED}={VALUE}\n")
        chrome = _bundle(home / "bundle")
        with (
            patch.dict(os.environ, {"HOME": folder, "PATH": SERVICE_PATH}, clear=True),
            patch.object(login.hooks_config, "AGENTIHOOKS_HOME", home),
            patch.object(login_schedule.store, "connect", return_value=SimpleNamespace(slugs=list, redis=None)),
            patch.object(openbao_kv, "from_env", return_value=store),
            patch.object(profile_chain, "read_state", return_value={"bundle": {"path": str(home / "bundle")}}),
            patch.object(master_login_browser, "WINDOWS", str(windows)),
            patch.object(master_login_profiles, "_locations", return_value=[(chrome, str(windows / COMMAND))]),
            patch.object(master_login_renewal, "by_browser", sign_in),
            patch.object(master_login_renewal, "time", time),
            patch.object(login_clock, "time", time),
            patch.object(
                login_clock.state.hive_state,
                "records",
                return_value=memory.open_bus(BusConfig(backend="memory")).state("clock"),
            ),
            patch.object(login_clock_holders, "snapshot", return_value=login_clock_holders.Snapshot({}, {}, ())),
            patch.object(login_clock, "subprocess", SimpleNamespace(Popen=run, DEVNULL=None)),
        ):
            _logins(login.home, ends)
            early, due, again = hour(NOW - 60), hour(NOW), hour(NOW + HOUR_S)
            login.mark_failed(FAR)
            refused = hour(NOW + 2 * HOUR_S)
            quiet = COMMAND not in log.getvalue()
            (windows / COMMAND).unlink()
            (home / ".profile").unlink()
            gone = hour(NOW + DAY_S)
        said = log.getvalue()
    lacking = [line for line in said.splitlines() if line.endswith(f"{NEEDED}, {COMMAND}")]
    named = [number for number in ends if any(f"slot {number} " in line for line in lacking)]
    started = (early, due, again, refused, gone) == ([], [NEAR], [], [FAR], [])
    print(f"clock probe stages: {(early, due, again, refused, gone)}, quiet: {quiet}, missing: {named}")
    return started and quiet and named == [NEAR, FAR] and len(lacking) == len(ends) and VALUE not in said
