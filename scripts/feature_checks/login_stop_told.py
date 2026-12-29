"""Live check that a renewal only a person can finish, and a last login that runs out, are each told once, asked of the
installed code over two made up logins in a folder of its own, a store held in memory and stand ins for the mail and the
inbox. It signs nobody in and delivers nothing."""

import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

SLUG, MACHINE = "probe", "probe-machine"
USED, SPARE = 1, 2
DAY_MS = 24 * 3600 * 1000


def told() -> bool:
    """Whether a timeout stays silent, a signed out browser and a captcha give one item and no mail while the other
    login works, a new sign in ends it, a login in use without room or a spare gives one critical item and no mail, and
    one mail goes out once no login answers, with the last sign in and the one command."""
    from scripts import master_claude_login as login
    from scripts import master_login_renewal as renewal
    from scripts import master_logins, openbao_kv
    from scripts.events.bus import StateEntry
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.inbox.seats import seat_address
    from scripts.routing import login_notices, login_schedule
    from scripts.swarm import operator_email
    from scripts.swarm.store import MASTER

    memory = MemoryBus(BusConfig(backend="memory"), lambda: 0).state(SLUG)
    mail, inbox, spent = Mock(return_value=""), Mock(), dict[str, float]()
    front = seat_address(SLUG, MASTER)

    def matching(pattern: str) -> list[StateEntry | None]:
        return [memory.get(login_notices.MACHINE + MACHINE)]

    def usage(account: str, now: float) -> tuple[float, float, float]:
        return 0.0, spent.get(account, 0.0), now

    def stored(number: int, days: int) -> None:
        login.home(number).mkdir(parents=True, exist_ok=True)
        grant = {"accessToken": "probe", "refreshTokenExpiresAt": int(time.time() * 1000) + days * DAY_MS}
        (login.home(number) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        account = {"emailAddress": f"probe{number}@example.com"}
        (login.home(number) / login.CONFIG).write_text(json.dumps({login.ACCOUNT: account}))

    def passes(result: str) -> tuple[int, int]:
        entry = renewal.Try(at=time.time(), account=login.logins()[SPARE], result=result)
        (Path(login.hooks_config.AGENTIHOOKS_HOME) / renewal.TRIES).write_text(json.dumps({str(SPARE): entry}))
        for _ in range(2):
            login_notices.check()
        return mail.call_count, inbox.send.call_count

    def line() -> str:
        return login_notices.line(Mock(), None, time.time())

    with (
        TemporaryDirectory() as folder,
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(login, "machine", return_value=MACHINE),
        patch.object(master_logins, "usage", usage),
        patch.object(login_schedule, "running", return_value=[SLUG]),
        patch.object(login_notices, "AtomicStateStore", return_value=Mock(wraps=memory, matching=matching)),
        patch.object(login_notices, "_experts", return_value=[]),
        patch.object(login_notices, "_inbox", return_value=inbox),
        patch.object(login_notices.swarm_store, "connect"),
        patch.object(login_notices.operator_env, "fill"),
        patch.object(openbao_kv, "from_env", return_value=None),
        patch.object(operator_email, "send", mail),
        patch("scripts.hive.scope.member", return_value=""),
    ):
        stored(USED, 20)
        stored(SPARE, 5)
        login.keep_current({"slot": USED, "account": login.logins()[USED]})
        silent = passes(renewal.CLICK.format(outcome="timeout"))
        signed_out = passes(renewal.CLICK.format(outcome="signed_out"))
        captcha = passes(renewal.CLICK.format(outcome="captcha"))
        stopped = line()
        stored(SPARE, 28)
        renewed = passes(renewal.SIGNED_IN)
        good = line()
        wrong_account = passes(renewal.CLICK.format(outcome="wrong_account"))
        stored(SPARE, 35)
        passes(renewal.SIGNED_IN)
        spent.update(dict.fromkeys(login.logins().values(), 100.0))
        critical = passes(renewal.SIGNED_IN)
        spent.pop(login.logins()[SPARE])
        login.note(login.root(SPARE), login.home(SPARE), "login")
        login.mark_failed(SPARE)
        one_left = passes(renewal.CLICK.format(outcome="captcha"))
        login.mark_failed(USED)
        none_left = passes(renewal.CLICK.format(outcome="captcha"))
    found = [silent, signed_out, captcha, renewed, wrong_account, critical, one_left, none_left]
    if found != [(0, 0), (0, 1), (0, 1), (0, 1), (0, 2), (0, 3), (0, 4), (1, 4)]:
        return False
    first, wrong, last, _ = (call.args[2] for call in inbox.send.call_args_list)
    subject, text = mail.call_args.args[:2]
    command = login_notices.COMMAND.format(slot=SPARE)
    lines = (
        "1 stopped" in stopped
        and f"slot {SPARE} off" in stopped
        and command not in stopped
        and "2 good" in good
        and f"slot {USED} good" in good
        and "0 stopped" in good
    )
    seats = {call.args[1] for call in inbox.send.call_args_list} == {front}
    items = command in first and command in wrong and last.startswith("Critical")
    told_why = "last signed in on" in text and "had not run out" in text and command in text and "@" not in text
    return lines and seats and items and told_why and subject == login_notices.SUBJECT
