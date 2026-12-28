"""Live check that the image a hive runs has the master user beside the worker, and that its start runs workers unless
told otherwise. It reads the start script and never runs it, since a second start would register the live hive again."""

import os
import pwd
from pathlib import Path

START = Path("/opt/worker-hive/start.sh")
MASTER = (10002, 10002, "/home/master")
DEFAULT = '"${HIVE_RUNS:=workers}"'


def ready() -> bool:
    """Whether the image has both and this session lives in the home of its own user; CannotTell off a hive image."""
    from scripts.swarm.lab_start_check import CannotTell

    if not START.is_file():
        raise CannotTell("cannot tell, this machine does not run the hive image")
    try:
        master = pwd.getpwnam("master")
        own = pwd.getpwuid(os.getuid())
    except KeyError:
        return False
    return (
        (master.pw_uid, master.pw_gid, master.pw_dir) == MASTER
        and DEFAULT in START.read_text()
        and os.environ.get("HOME") == own.pw_dir
    )
