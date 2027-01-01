"""Hold a proof of the whole suite back while a full gate on dev has unfinished test parts, for at most a given time.

The gate never waits for a proof. A gate held pending behind another one runs no test part yet and holds nothing."""

import argparse
import os
import subprocess
import time

from scripts.ci_budget.jobs import read_jobs
from scripts.ci_gate_dispatch import gate_runs

PART = "unit ("
JOB_PAGE = 50
POLL_S = 60
IDLE = ("completed", "pending")


def busy(repository: str) -> list[str]:
    """One line for each running gate on dev whose test parts have not all ended; GitHub lists no part before the gate
    has split its tests, so a running gate without one is busy too."""
    found: list[str] = []
    for run in gate_runs(repository):
        if run["status"] in IDLE:
            continue
        jobs = read_jobs(f"repos/{repository}/actions/runs/{run['id']}/jobs", JOB_PAGE)
        parts = [job["status"] for job in jobs if job["name"].startswith(PART)]
        unfinished = sum(status != "completed" for status in parts)
        if unfinished or not parts:
            state = (
                f"{unfinished} of {len(parts)} test parts unfinished" if parts else "its test parts have not started"
            )
            found.append(f"the full gate {run['html_url']}: {state}")
    return found


def wait(repository: str, minutes: int) -> None:
    """Return once no gate is busy, or after the given minutes with a warning that names what still runs."""
    deadline = time.monotonic() + minutes * 60
    while True:
        try:
            found = busy(repository)
        except (subprocess.SubprocessError, ValueError, KeyError) as error:
            found = [f"GitHub did not name the running gates: {type(error).__name__}"]
        if not found:
            print("::notice title=Gate wait::No full gate on dev has unfinished test parts, so the proof starts.")
            return
        named = "; ".join(found)
        if time.monotonic() >= deadline:
            print(f"::warning title=Gate wait::Waited {minutes} minutes, so the proof starts beside {named}")
            return
        print(f"{time.strftime('%H:%M:%S', time.gmtime())} UTC Waiting for {named}", flush=True)
        time.sleep(POLL_S)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--minutes", type=int, required=True)
    wait(os.environ["GITHUB_REPOSITORY"], parser.parse_args().minutes)


if __name__ == "__main__":
    main()
