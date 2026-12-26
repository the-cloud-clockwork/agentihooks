"""Live check that the hourly login check starts the renewal of a stored login, asked of the installed code over two made
up logins in a folder of their own, a made up store and a fake time. It starts no process, signs nobody in and opens no
page."""

import io
import json
from collections.abc import Mapping
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request

NOW = 1_798_200_000
HOUR_S = 3600
DAY_S = 24 * HOUR_S
NEAR, FAR = 1, 2


def started() -> bool:
    """Whether the check starts nothing until a login is seven days from its end, then its renewal once and not again an
    hour later, and at once the renewal of a login refused with weeks left."""
    from scripts import master_claude_login as login
    from scripts import master_login_browser, master_login_renewal, openbao_kv, operator_env
    from scripts.routing import login_clock, login_schedule

    clock, signed = [NOW - 60], list[int]()
    ends = {NEAR: NOW + 7 * DAY_S, FAR: NOW + 25 * DAY_S}

    def answer(request: Request, timeout: float) -> io.BytesIO:
        return io.BytesIO(json.dumps({"data": {"data": {}, "metadata": {"version": 0}}}).encode())

    def sign_in(environ: Mapping[str, str], target: Path, account: str) -> str:
        signed.append(next(number for number in ends if login.root(number) in target.parents))
        return "a probe signs nobody in"

    def run(*args: object, **options: object) -> None:
        login_clock.main()

    def hour(at: int) -> list[int]:
        clock[0] = at
        signed.clear()
        login_schedule.main()
        return list(signed)

    store = openbao_kv.OpenBao("https://probe.invalid", "probe", answer)
    time = SimpleNamespace(time=lambda: clock[0])
    with (
        TemporaryDirectory() as folder,
        redirect_stderr(io.StringIO()),
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(login_schedule.store, "connect", return_value=SimpleNamespace(slugs=list)),
        patch.object(openbao_kv, "from_env", return_value=store),
        patch.object(operator_env, "fill"),
        patch.object(master_login_browser, "held", return_value=True),
        patch.object(master_login_renewal, "by_browser", sign_in),
        patch.object(master_login_renewal, "time", time),
        patch.object(login_clock, "time", time),
        patch.object(login_clock, "subprocess", SimpleNamespace(Popen=run, DEVNULL=None)),
    ):
        for number, end in ends.items():
            login.home(number).mkdir(parents=True)
            grant = {"accessToken": "probe", "refreshTokenExpiresAt": end * 1000}
            (login.home(number) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
            account = {"emailAddress": f"probe{number}@example.com"}
            (login.home(number) / login.CONFIG).write_text(json.dumps({login.ACCOUNT: account}))
        early, due, again = hour(NOW - 60), hour(NOW), hour(NOW + HOUR_S)
        login.mark_failed(FAR)
        refused = hour(NOW + 2 * HOUR_S)
    return (early, due, again, refused) == ([], [NEAR], [], [FAR])
