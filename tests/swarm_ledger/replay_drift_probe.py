import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

PLAN = (("passive", 24), ("forced", 4), ("forced-noanchor", 4), ("forced-nocv", 4), ("frames", 6))
WATCH_FROM = 52


def order() -> list[tuple[str, int]]:
    queues = [[(variant, n) for n in range(count)] for variant, count in PLAN]
    runs = []
    while any(queues):
        for queue in queues:
            if queue:
                runs.append(queue.pop(0))
    return runs


@pytest.mark.timeout(840)
def test_replay_drift_probe(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    driver = Path(__file__).with_name("replay_drift_driver.py")
    reports = Path(os.environ.get("PROOF_REPORT_DIR") or tmp_path / "reports") / "replay-drift"
    reports.mkdir(parents=True, exist_ok=True)

    def one(job: tuple[str, int]) -> tuple[str, int, int, str, Path]:
        variant, n = job
        out = reports / f"{variant}-{n}.json"
        result = subprocess.run(
            [sys.executable, "-I", str(driver), str(root), str(tmp_path / f"{variant}-{n}"), str(out), variant],
            capture_output=True,
            text=True,
            timeout=300,
        )
        return variant, n, result.returncode, result.stderr[-3000:], out

    with ThreadPoolExecutor(3) as pool:
        done = list(pool.map(one, order()))
    summary = []
    for variant, n, code, err, out in done:
        if code:
            print(f"{variant}-{n}: exit {code}\n{err}")
            summary.append({"run": f"{variant}-{n}", "exit": code})
            continue
        data = json.loads(out.read_text())
        steps = data["steps"][WATCH_FROM:]
        scrolls = [step["scroll"] for step in steps]
        state = steps[-1]["state"]
        line = {
            "run": f"{variant}-{n}",
            "browser": data["browser"],
            "scrolls": scrolls,
            "boxes": [step["boxes"] for step in steps],
            "drift": scrolls[-1] != scrolls[-2],
            "scrollHeight": state["scrollHeight"],
            "clientHeight": state["clientHeight"],
            "realFrame": state["realFrame"],
        }
        summary.append(line)
        print(json.dumps(line))
    (reports / "summary.json").write_text(json.dumps(summary, indent=1))
    drifted = {}
    for line in summary:
        if "drift" in line:
            drifted.setdefault(line["run"].rsplit("-", 1)[0], []).append(line["drift"])
    for variant, flags in drifted.items():
        print(f"variant {variant}: {sum(flags)} of {len(flags)} replays moved scroll during later")
