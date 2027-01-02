import fcntl
import os
import subprocess
import sys
from collections.abc import Mapping

from scripts import owned_launches
from scripts.recall.store import agentihooks_home


def start(slug: str, environ: Mapping[str, str]) -> bool:
    path = agentihooks_home(environ) / "note-index" / f"{slug}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        with path.with_suffix(".log").open("ab") as errors:
            owned_launches.job(
                lambda: subprocess.Popen(
                    [sys.executable, "-m", "scripts.instruction_register.note_index_job", str(lock.fileno()), slug],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=errors,
                    start_new_session=True,
                    pass_fds=(lock.fileno(),),
                    env=dict(environ),
                )
            )
    return True


def main(argv: list[str]) -> int:
    from scripts.instruction_register.swarm import fill_notes
    from scripts.swarm import store

    with os.fdopen(int(argv[0])):
        connected = store.connect()
        failed = fill_notes(connected.memory, argv[1])
        for outcome in failed:
            print(f"note {outcome.instruction.ref}: {outcome.reason}", file=sys.stderr)
        return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
