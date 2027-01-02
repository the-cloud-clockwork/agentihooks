import re
import subprocess
import sys
import time
from datetime import UTC, datetime

LIMITED = re.compile(r"rate limit", re.IGNORECASE)
SECONDARY_WAIT = 60
MAX_WAIT = 900
WAITS = 4
calls = 0
# One budget per process, so nested retries and polling loops cannot outwait the queue check timeout.
slept = 0.0
deadline: float | None = None


def reset_wait() -> float:
    from scripts import github_response

    found = github_response.LAST.get()
    headers = found[1] if found else {}
    try:
        reset = float(headers["x-ratelimit-reset"])
    except (ValueError, KeyError):
        return SECONDARY_WAIT
    return min(MAX_WAIT, max(1.0, reset - time.time() + 1))


def _run(args: list[str], timeout: float, text: bool, *, observe: bool = False) -> subprocess.CompletedProcess:
    from scripts import gh_audit

    global calls
    calls += 1
    github_reads = gh_audit.reads()
    caller = github_reads.CALLER.get(None) or gh_audit.process_caller()
    if observe:
        from scripts.ci_record_download import Transfer

        transfer = Transfer()
        with github_reads.observing_admission(transfer.admitted):
            return github_reads.rest(
                caller,
                ["api", *args],
                transfer.run,
                capture_output=True,
                check=True,
                timeout=timeout,
                text=text,
            )
    return github_reads.rest(
        caller,
        ["api", *args],
        subprocess.run,
        capture_output=True,
        check=True,
        timeout=timeout,
        text=text,
        quota_headers=True,
    )


def gh_api(
    args: list[str], *, timeout: float, text: bool = False, observe: bool = False
) -> subprocess.CompletedProcess:
    global slept
    options = {"observe": True} if observe else {}
    for _ in range(WAITS):
        try:
            return _run(args, timeout, text, **options)
        except subprocess.CalledProcessError as error:
            stderr = str(error.stderr)
            left = MAX_WAIT - slept if deadline is None else min(MAX_WAIT - slept, deadline - time.monotonic())
            if left <= 0 or not LIMITED.search(stderr):
                raise
            wait = min(left, SECONDARY_WAIT if "secondary" in stderr.lower() else reset_wait())
            print(f"GitHub API rate limit reached; waiting {wait:.0f} seconds for the reset", file=sys.stderr)
            time.sleep(wait)
            slept += wait
    return _run(args, timeout, text, **options)


def report(name: str) -> None:
    print(f"{name} made {calls} GitHub API calls", file=sys.stderr)


def budget(name: str, when: str) -> None:
    from scripts import github_response
    from scripts.swarm import github_reads

    global calls
    try:
        calls += 1
        done = github_reads.rest(
            f"ci_budget.{name}",
            ["api", "installation/repositories?per_page=1", "--include"],
            run=subprocess.run,
            capture_output=True,
            timeout=30,
            text=True,
        )
        headers = github_response.headers(done.stdout)
        reset = datetime.fromtimestamp(int(headers["x-ratelimit-reset"]), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = (
            f"{headers['x-ratelimit-remaining']} of {headers['x-ratelimit-limit']} App API calls left, resets {reset}"
        )
    except (OSError, subprocess.SubprocessError, KeyError, OverflowError, ValueError):
        line = "App API budget unreadable"
    print(f"{name} {when}: {line}", file=sys.stderr)


if __name__ == "__main__":
    try:
        sys.stdout.write(gh_api(sys.argv[1:], timeout=120, text=True).stdout)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error.stderr or error))
    finally:
        print(f"made {calls} GitHub API calls", file=sys.stderr)
