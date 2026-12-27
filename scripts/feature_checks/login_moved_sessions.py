"""Live check of masters and slaves healed from the record after their slot was signed in to another account, played
in a new process on a throwaway folder with made up logins and a made up record: a session that still works stays,
sessions whose login ended with no renewal key take the stored login and are noted, the hive step writes the account
of the slot into their records and tells the front door once each, and such a session files no quota reading. It
touches no real login, no inbox, no swarm record and no OpenBao record."""

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 120
PLAY = "--play"
SLUG, MASTER_NAME, SLAVE_NAME = "play", "master@play-1", "slave@play-1"
FORMER, NOW = "former@play.invalid", "now@play.invalid"
OK = "ok: a working session stayed, the ended ones took the stored login, their records and the front door followed"
FAIL = "FAIL: the play did not hold"


def _slot(ends_ms: int) -> None:
    from scripts import master_claude_login as login

    target = login.home(1)
    target.mkdir(parents=True, exist_ok=True)
    grant = {"accessToken": "play-former-access", "refreshTokenExpiresAt": 1, "expiresAt": ends_ms}
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": FORMER}}))
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    holders = {MASTER_NAME: os.getpid(), SLAVE_NAME: os.getpid()}
    (login.root(1) / login.OWNER).write_text(json.dumps({"epoch": 1, "holders": holders}))


def play(now: float) -> list[str]:
    """The lines of the play, one a step; the last one is OK when every step held."""
    from hooks.context import quota_usage
    from scripts import aicode_tokens, openbao_kv
    from scripts import master_claude_login as login
    from scripts.hive import login_screens
    from scripts.swarm.store import MASTER, SLAVE, AgentRecord

    ends = int((now + 3600) * 1000)
    stored = {"accessToken": "play-now-access", "refreshToken": "play-now-renewal", "refreshTokenExpiresAt": 2}
    account = json.dumps({"emailAddress": NOW})
    record = {"grant": json.dumps({**stored, "expiresAt": ends}), "account": account, "renewer": "another-machine"}

    def from_env(environ: object) -> object:
        return object()

    def read(bao: object, path: str) -> tuple[dict[str, str], int]:
        return dict(record), 1

    setattr(openbao_kv, "from_env", from_env)
    setattr(openbao_kv, "read", read)
    login.keep_current({"slot": 1, "account": aicode_tokens.slug(NOW)})
    former = aicode_tokens.slug(FORMER)
    hosted = [
        (SLUG, AgentRecord(name=name, lane=lane, task="", pane_id=lane, harness="claude", account=former))
        for name, lane in ((MASTER_NAME, MASTER), (SLAVE_NAME, SLAVE))
    ]
    written, told = dict[str, str](), list[str]()

    def put(slug: str, agent: AgentRecord) -> None:
        written[agent.name] = agent.account

    def tell(slug: str, name: str, number: int, account: str, text: str) -> bool:
        told.append(name)
        return True

    _slot(ends)
    working = login.sync({}, 1)
    _slot(int((now - 60) * 1000))
    ended = login.sync({}, 1)
    taken = login.digest(login.slot_grant(1)) == login.digest(stored) and not login.slot_grant(1).get(login.RENEWAL)
    aside = len(list(login.root(1).glob(login.FORMER.format(at="*"))))
    noted = login.moved() == {1: [MASTER_NAME, SLAVE_NAME]}
    login_screens.moves(hosted, put, tell)
    login_screens.moves([(slug, replace(agent, account=written[agent.name])) for slug, agent in hosted], put, tell)
    followed = written == dict.fromkeys((MASTER_NAME, SLAVE_NAME), aicode_tokens.slug(NOW)) and len(told) == 2
    session = {f"{quota_usage.INTERACTIVE_PREFIX}{former}": "1", quota_usage.LOGIN_STORE: str(login.home(1))}
    silent = quota_usage.strayed(session) and quota_usage.reading_account(session) == ""
    lines = [
        f"{'stays' if working == login.OTHER else 'FAIL'}: a session that still works: {working}",
        f"{'taken' if ended == login.TAKE and taken else 'FAIL'}: ended with no renewal key: {ended}",
        f"{'aside' if aside == 1 and noted else 'FAIL'}: {aside} former login kept, sessions noted {noted}",
        f"{'records' if followed else 'FAIL'}: {len(written)} records name the account of the slot, {len(told)} told",
        f"{'silent' if silent else 'FAIL'}: such a session files no quota reading",
    ]
    return [*lines, FAIL if any(line.startswith("FAIL") for line in lines) else OK]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if PLAY in argv:
        lines = play(time.time())
        print("\n".join(lines))
        return int(lines[-1] != OK)
    command = [sys.executable, "-m", "scripts.feature_checks.login_moved_sessions", PLAY]
    with TemporaryDirectory() as home:
        environ = {**os.environ, "AGENTIHOOKS_HOME": home, **dict.fromkeys(("OPENBAO_URL", "OPENBAO_TOKEN"), "")}
        done = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True, timeout=SECONDS)
    print(done.stdout, end="")
    print(done.stderr, end="", file=sys.stderr)
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
