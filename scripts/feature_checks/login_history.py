"""Live check that the list of the logins shows what happened to a login, asked of the installed code over one made up
login in a folder of its own, with a record store held in memory. It signs nobody in and asks no service."""

import io
import json
import time
from collections.abc import Callable, Mapping
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SLOT, MACHINE = 1, "probe-machine"
KEY = "probe-key"
HOUR_MS, DAY_MS = 3600 * 1000, 24 * 3600 * 1000
EVENTS = ["login", "restored", "refresh", "restored", "refused"]


def shown() -> bool:
    """Whether a sign in, the copy the slot takes of it, a refresh in the keeper's own folder, the copy the slot takes
    of that and a refused launch check are each one line of the list, read from the shared record alone, and no line
    or stored row holds a key or an address."""
    from scripts import claude_login, master_login_history, master_logins, openbao_kv
    from scripts import master_claude_login as login
    from scripts import master_login_renewal as renewal
    from scripts.routing import claude_ai, native_login

    records = dict[str, dict[str, str]]()
    store = openbao_kv.OpenBao("", "")
    start = int(time.time() * 1000)

    def read(bao: object, path: str) -> tuple[dict[str, str], int]:
        return dict(records.get(path, {})), 1

    def update(bao: object, path: str, change: Callable[[dict[str, str]], Mapping[str, str]]) -> int:
        records[path] = {**records.get(path, {}), **change(dict(records.get(path, {})))}
        return len(records[path])

    def held(target: Path, turn: int, days: int) -> None:
        grant = {
            "accessToken": f"{KEY}-access-{turn}",
            "refreshToken": f"{KEY}-renewal-{turn}",
            "refreshTokenExpiresAt": start + days * DAY_MS,
            "expiresAt": start + (turn + 1) * HOUR_MS,
        }
        target.mkdir(parents=True, exist_ok=True)
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "probe@example.com"}}))

    def signs_in(environ: Mapping[str, str], target: Path, account: str) -> str:
        held(target, 1, 28)
        return ""

    printed = io.StringIO()
    with (
        TemporaryDirectory() as folder,
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(login, "machine", return_value=MACHINE),
        patch.object(login, "renews", return_value=True),
        patch.object(openbao_kv, "from_env", return_value=store),
        patch.object(openbao_kv, "read", read),
        patch.object(openbao_kv, "update", update),
        patch.object(renewal, "_refusal", return_value=""),
        patch.object(claude_ai, "session", return_value={}),
        patch.object(native_login, "check", side_effect=native_login.LoginError(native_login.EXPIRED)),
        patch.object(master_logins, "usage", return_value=(0.0, 0.0, 0.0)),
        redirect_stdout(printed),
    ):
        held(login.home(SLOT), 0, 5)
        renewal.renew(SLOT, {}, signs_in)
        held(login.keeper_folder(SLOT), 2, 28)
        login.publish(store, login.keeper_folder(SLOT), 1, SLOT)
        login.sync({}, SLOT)
        login.checked(login.home(SLOT), {}, login.login_account(SLOT))
        login.share_history(store)
        kept = login.root(SLOT) / master_login_history.FILENAME
        rows = kept.read_text()
        kept.unlink()
        claude_login.listing({}, SLOT)
    lines = printed.getvalue().splitlines()[1:]
    found = [event for line in lines for event in set(EVENTS) if f" {event} on {MACHINE}" in line]
    told = "\n".join([rows, *lines])
    return found == EVENTS and len(lines) == len(EVENTS) and KEY not in told and "@" not in told
