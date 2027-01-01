"""Live check that a session start of the installed build leaves a begun Codex renewal to save its new pair, and that the
collector ends a renewal that hangs; played with a made up login service, home and registry."""

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts.feature_checks.owned_leftover import drained, running, swept

ROOT = Path(__file__).resolve().parents[2]
WAIT_S = 60.0
SAVE_S = 4.0
HANG_S = 600.0
PLAY_ENV = "CODEX_RENEWAL_PLAY"
SLOW, HANGS = "slow", "hangs"
OLD, NEW = "made-up-old", "made-up-new"
CHILD = "from scripts.feature_checks import codex_renewal_kept as check; check.start()"
COMMAND = f"#!{sys.executable}\nfrom scripts.feature_checks import codex_renewal_kept as check\n\ncheck.renew()\n"


def _state(home: Path) -> Path:
    return home / ".agentihooks"


def _login(home: Path) -> Path:
    return _state(home) / "codex" / "probe" / "auth.json"


def _spent(home: Path) -> Path:
    return home / "spent"


def kept(home: Path) -> bool:
    """Whether the login holds the pair the made up service answered with."""
    return json.loads(_login(home).read_text())["tokens"]["refresh_token"] == NEW


def within(limit_s: float, met: Callable[[], bool]) -> bool:
    until = time.monotonic() + limit_s
    while not met():
        if time.monotonic() > until:
            return False
        time.sleep(0.02)
    return True


def renew() -> None:
    """Run the real renewal; the made up service spends the key, then the answer hangs or the save is slow."""
    from scripts import aicode_tokens, codex_refresh

    save = aicode_tokens.atomic_write

    def answer(_: str) -> dict[str, Any]:
        _spent(Path.home()).touch()
        if os.environ[PLAY_ENV] == HANGS:
            time.sleep(HANG_S)
        return {"access_token": NEW, "refresh_token": NEW}

    def slow(path: Path, data: bytes, mode: int) -> None:
        time.sleep(SAVE_S)
        save(path, data, mode)

    with (
        patch.object(aicode_tokens, "atomic_write", slow),
        patch.object(aicode_tokens, "refresh_authority", return_value=True),
    ):
        raise SystemExit(codex_refresh.main([], deps=codex_refresh.Deps(grant=answer)))


def start() -> None:
    """Play the renewal step of a session start, its clock running from the spent key on, and exit 0 when it returned
    before the save."""
    from hooks.lifecycle import codex_refresh_kick

    home = Path.home()
    wait = subprocess.Popen[bytes].wait

    def after_the_answer(process: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        within(WAIT_S, _spent(home).exists)
        return wait(process, timeout)

    with (
        patch.object(subprocess.Popen, "wait", after_the_answer),
        patch.object(codex_refresh_kick, "refresh_authority", return_value=True),
    ):
        raise SystemExit(0 if codex_refresh_kick.kick(_state(home)) and not kept(home) else 1)


def played(home: Path, play: str) -> dict[str, Any] | None:
    """The ownership record of the renewal a played session start left running, or none."""
    from scripts.owned_launches import read_records

    _login(home).parent.mkdir(parents=True)
    _login(home).write_text(json.dumps({"tokens": {"access_token": OLD, "refresh_token": OLD}}))
    command = home / "bin" / "agentihooks"
    command.parent.mkdir()
    command.write_text(COMMAND)
    command.chmod(0o755)
    env = {
        "PATH": os.pathsep.join((str(command.parent), os.environ.get("PATH", os.defpath))),
        "PYTHONPATH": str(ROOT),
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(_state(home)),
        "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(_state(home)),
        PLAY_ENV: play,
    }
    done = subprocess.run(
        [sys.executable, "-c", CHILD], cwd=home, env=env, capture_output=True, timeout=2 * WAIT_S, check=False
    )
    records = read_records(_state(home))
    if done.returncode or not _spent(home).exists() or len(records) != 1 or records[0]["kind"] != "bounded-child":
        return None
    return records[0]


def slow_save_kept(home: Path) -> bool:
    try:
        record = played(home, SLOW)
        return record is not None and within(WAIT_S, lambda: not running(record["identity"]["pid"])) and kept(home)
    finally:
        drained(_state(home))


def hung_ended(home: Path) -> bool:
    """Whether the sweep keeps a renewal inside its limit and ends it once the limit and the grace are over."""
    from hooks.lifecycle.codex_refresh_kick import LIMIT_S

    try:
        record = played(home, HANGS)
        if record is None:
            return False
        pid = record["identity"]["pid"]
        early, over = (swept(_state(home), later)[pid]["action"] for later in (0, LIMIT_S + 60))
        alive = running(pid)
        swept(_state(home), LIMIT_S + 120)
        return (early, over, alive) == ("keep", "keep", True) and within(WAIT_S, lambda: not running(pid))
    finally:
        drained(_state(home))


def read() -> bool:
    from scripts.swarm.lab_start_check import CannotTell

    if not Path("/proc/self/stat").exists():
        raise CannotTell("cannot tell, this machine has no process folder to see the renewal end")
    with TemporaryDirectory() as first, TemporaryDirectory() as second:
        return slow_save_kept(Path(first).resolve()) and hung_ended(Path(second).resolve())
