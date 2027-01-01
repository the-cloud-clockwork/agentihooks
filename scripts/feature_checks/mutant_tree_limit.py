import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def _probe() -> bool:
    from scripts.ci_mutation import memory, report

    fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    allowance = int(fields["VmRSS"].split()[0]) * 1024 + 16 * 1024**2
    watch = memory.ResidentWatch(allowance)
    waiting: set[int] = set()
    rows: list[dict[str, Any]] = []
    for greedy in (False, True):
        pid = os.fork()
        if pid == 0:
            if greedy:
                blocks: list[bytearray] = []
                for _ in range(64):
                    blocks.append(bytearray(1024**2))
                    time.sleep(0.008)
            else:
                time.sleep(0.5)
            os._exit(1)
        waiting.add(pid)
        watch.add(pid)
    while waiting:
        watch.sample()
        for pid in list(waiting):
            found, status = os.waitpid(pid, os.WNOHANG)
            if not found:
                continue
            ended = watch.finish(pid)
            rows.append(
                {
                    "name": f"sample.x_value__mutmut_{pid}",
                    "status": "memory limit"
                    if ended
                    else "killed"
                    if os.waitstatus_to_exitcode(status) == 1
                    else "error",
                    "lines": [2],
                    "fingerprint": "sample",
                    "diff": "-1\n+2",
                    "memory": {"resident_tree_bytes": watch.peaks[pid]},
                }
            )
            waiting.remove(pid)
        if waiting:
            watch.pause()
    graded = report.evaluate("sample.py", rows, {2}, {})
    limited = graded["failures"]
    if graded["counts"] != {"killed": 1, "memory limit": 1} or len(limited) != 1:
        return False
    row = limited[0]
    peak = row["memory"]["resident_tree_bytes"]
    return peak > allowance and f"mutant {row['name']}; peak resident tree: {peak} bytes" in report.survivor_text(
        graded
    )


def held() -> bool:
    from scripts.ci_mutation.memory import RESIDENT_BYTES

    if RESIDENT_BYTES != 1024 * 1024**2:
        return False
    result = subprocess.run([sys.executable, "-m", __name__], capture_output=True, text=True, timeout=10)
    return result.returncode == 0 and json.loads(result.stdout) is True


if __name__ == "__main__":
    print(json.dumps(_probe()))
