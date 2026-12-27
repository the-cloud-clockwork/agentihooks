"""Live check of the Login expired screen step, played in a new process on a throwaway folder: a session on a made up
login shows the screen, the step tells the front door once, asks for the keeper pass at once and tells the session to
go on once its slot holds a login again. A session that shows OAuth token revoked is told once, when its slot holds
another login than the refused one. It touches no real login, no inbox and no OpenBao record."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 120
PLAY = "--play"
RULE = "─" * 40
SCREEN = "● Login expired · Please run /login\n\n" + RULE + "\n❯ \n" + RULE + "\n"
REVOKED = SCREEN.replace("Login expired", "OAuth token revoked")
WORKING = "● Back at work\n\n" + RULE + "\n❯ \n" + RULE + "\n"
NAME, SLUG = "master@play-1", "play"
OK = "ok: the screen was seen, told once, the keeper asked at once and the session told to go on"
FAIL = "FAIL: the play did not hold"


class _Pane:
    def __init__(self) -> None:
        self.text, self.told = SCREEN, 0

    def pane_tail(self, pane_id: str, lines: int) -> str:
        return self.text

    def nudge(self, agent: object, text: str) -> None:
        self.told += 1


def _slot(ends_ms: int, access: str = "play-access") -> None:
    from scripts import master_claude_login as login

    target = login.home(1)
    target.mkdir(parents=True, exist_ok=True)
    grant = {"accessToken": access, "refreshToken": "play-renewal", "expiresAt": ends_ms}
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    (login.root(1) / login.OWNER).write_text(json.dumps({"epoch": 1, "holders": {NAME: os.getpid()}}))


def play(now: float) -> list[str]:
    """The lines of both plays, one a step; the last one is OK when every step held."""
    from scripts.hive import login_screens, master_login_recovery
    from scripts.routing import login_expiry
    from scripts.swarm.store import MASTER, AgentRecord

    hosted = [(SLUG, AgentRecord(name=NAME, lane=MASTER, task="", pane_id="play", harness="claude"))]
    pane, items = _Pane(), list[str]()

    def tell(slug: str, name: str, since: float, text: str) -> bool:
        items.append(login_expiry.screen_item(slug, name, since))
        return True

    master_login_recovery.due.clear()
    _slot(int((now - 60) * 1000))
    for beat in range(3):
        login_screens.step(hosted, pane, now + 15 * beat, tell)
    seen, asked, early = NAME in login_screens.episodes(), master_login_recovery.due.is_set(), pane.told
    _slot(int((now + 3600) * 1000))
    login_screens.step(hosted, pane, now + 45, tell)
    login_screens.step(hosted, pane, now + 60, tell)
    told = pane.told
    pane.text = WORKING
    login_screens.step(hosted, pane, now + 75, tell)
    healed = (early, told) == (0, 1) and not login_screens.episodes()
    lines = [
        f"{'seen' if seen else 'FAIL'}: {NAME} shows Login expired on slot 1",
        f"{'told' if len(items) == 1 else 'FAIL'}: {len(items)} item for the front door seat over three beats",
        f"{'keeper' if asked else 'FAIL'}: asked for at once",
        f"{'go on' if healed else 'FAIL'}: told {told} time after the slot held a login again",
        *revoked(now + 3600),
    ]
    return [*lines, FAIL if any(line.startswith("FAIL") for line in lines) else OK]


def revoked(now: float) -> list[str]:
    """The lines of the play of a login refused before its end, one a step."""
    from scripts.hive import login_screens
    from scripts.swarm.store import MASTER, AgentRecord

    hosted = [(SLUG, AgentRecord(name=NAME, lane=MASTER, task="", pane_id="play", harness="claude"))]
    pane, ends = _Pane(), int((now + 3600) * 1000)

    def told(text: str, *seconds: float) -> int:
        pane.text, before = text, pane.told
        for second in seconds:
            login_screens.step(hosted, pane, now + second, lambda slug, name, since, text: True)
        return pane.told - before

    _slot(ends, "refused-access")
    told(WORKING, 0, 120)
    waits = told(REVOKED, 135, 150, 210)
    _slot(ends, "other-access")
    after = told(REVOKED, 225, 240, 300, 360)
    told(WORKING, 375)
    _slot(ends, "late-access")
    late = told(REVOKED, 390, 405, 465)
    return [
        f"{'waits' if waits == 0 else 'FAIL'}: told {waits} times while slot 1 held the revoked login",
        f"{'go on' if after == 1 else 'FAIL'}: told {after} time over two minutes after slot 1 took another login",
        f"{'go on' if late == 1 else 'FAIL'}: told {late} time where the other login came in before the line was seen",
    ]


def _played() -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "scripts.feature_checks.login_expired_screen", PLAY]
    with TemporaryDirectory() as home:
        environ = {**os.environ, "AGENTIHOOKS_HOME": home}
        return subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True, timeout=SECONDS)


def healed() -> bool:
    """Whether both plays held on the installed package."""
    return _played().returncode == 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if PLAY in argv:
        lines = play(time.time())
        print("\n".join(lines))
        return int(lines[-1] != OK)
    done = _played()
    print(done.stdout, end="")
    print(done.stderr, end="", file=sys.stderr)
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
