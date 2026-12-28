"""Live check that a master login holder counts as live only while its process has the pid and the start time of the
owner record, asked of the installed code over a record in a folder of its own. It reads no login slot."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

SAME, OTHER = "same-start", "other-start"


def told_apart() -> bool:
    """Whether a holder with this process's pid reads live with its start time and dead with another one."""
    from hooks.proc import start_time
    from scripts import master_claude_login as login

    pid = os.getpid()
    began = start_time(pid)
    if began is None:
        return False
    record = {"epoch": 1, "holders": {SAME: pid, OTHER: pid}, login.STARTS: {SAME: began, OTHER: began - 1}}
    with TemporaryDirectory() as folder:
        (Path(folder) / login.OWNER).write_text(json.dumps(record))
        return login.holders(Path(folder)) == {SAME: pid}
