"""Live check of the Login expired screen step, played in a new process on a throwaway folder: a session on a made up
login shows the screen, the step tells the front door once, asks for the keeper pass at once and tells the session to
go on once its slot holds a login again. It touches no real login, no inbox and no OpenBao record."""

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


def _slot(ends_ms: int) -> None:
    from scripts import master_claude_login as login

    target = login.home(1)
    target.mkdir(parents=True, exist_ok=True)
    grant = {"accessToken": "play-access", "refreshToken": "play-renewal", "expiresAt": ends_ms}
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    (login.root(1) / login.OWNER).write_text(json.dumps({"epoch": 1, "holders": {NAME: os.getpid()}}))


def play(now: float) -> list[str]:
    """The lines of the play, one a step; the last one is OK when every step held."""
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
    ]
    return [*lines, FAIL if any(line.startswith("FAIL") for line in lines) else OK]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if PLAY in argv:
        lines = play(time.time())
        print("\n".join(lines))
        return int(lines[-1] != OK)
    command = [sys.executable, "-m", "scripts.feature_checks.login_expired_screen", PLAY]
    with TemporaryDirectory() as home:
        environ = {**os.environ, "AGENTIHOOKS_HOME": home}
        done = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True, timeout=SECONDS)
    print(done.stdout, end="")
    print(done.stderr, end="", file=sys.stderr)
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
