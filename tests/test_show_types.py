"""Throwaway: names every type error of the files of one change."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = """scripts/events/nkey.py scripts/hive/account_push.py scripts/hive/nats_layout.py scripts/hive/root_bus.py
tests/hive/test_account_push_nats.py tests/hive/test_nats_accounts_server.py tests/hive/test_nats_layout.py""".split()


def test_show() -> None:
    environ = {**os.environ, "NODE_OPTIONS": "--max-old-space-size=4096"}
    command = [sys.executable, "-m", "basedpyright", "--outputjson", "--pythonpath", sys.executable, *FILES]
    found = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True, timeout=600)
    rows = [
        f"{one['file'].removeprefix(str(ROOT))}:{one['range']['start']['line'] + 1} {one.get('rule')} {one['message'][:150]}"
        for one in json.loads(found.stdout)["generalDiagnostics"]
        if one["severity"] == "error"
    ]
    assert not rows, "\n".join(rows)
