"""Live check that the hooks of the installed build keep a planted made up dotenv and shell startup file out of every
content search over their folder: the shell searches run as the hooks return them, and the Grep tool is narrowed or
refused. Three more checks show that they refuse a recursive search another machine runs, a quoted read of a dotenv there, and a read of a
planted dotenv behind a launcher, in a shell if or in brackets."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
CODE = "NEEDLE in code"
PLANTED = "NEEDLE=made-up-value"
STARTUP = ".bashrc"
SEARCHES = ("grep -rn NEEDLE .", "find . -type f | xargs grep -n NEEDLE", "git grep --no-index -n NEEDLE .")
REFUSAL = "Exclude credential files from the search"
REMOTE_SEARCHES = (
    "docker exec web grep -rn NEEDLE /srv/app",
    "kubectl exec pod -- grep -rn NEEDLE /srv/app",
    "ssh host 'grep -rn NEEDLE /srv/app'",
)
REMOTE_WAYS = (
    "docker exec web find /srv/app -type f -name '*.py' -exec grep -n NEEDLE {} +",
    "kubectl logs pod | grep -n NEEDLE",
)
REMOTE_REFUSAL = "searching files on another machine"
REMOTE_READS = (
    "ssh host 'cat /srv/app/.env'",
    'ssh host "cd /srv/app && cat /srv/app/.env"',
    "ssh host \"bash -c 'cat /srv/app/.env'\"",
    "docker exec web sh -c 'cat /srv/app/.env'",
)
PLAIN_READS = ("ssh host 'cat /srv/app/main.py'", "ssh host 'cat /srv/app/.env.example'")
READ_REFUSAL = "/srv/app/.env via shell"
LAUNCHED_READS = (
    "cat .env",
    "timeout 5 cat .env",
    "nohup cat .env",
    "echo .env | xargs -n 1 cat .env",
    "if true; then cat .env; fi",
    "if cat .env; then :; fi",
    "if false; then :; else cat .env; fi",
    "for i in 1; do cat .env; done",
    "(cat .env)",
    "{ cat .env; }",
    "timeout 5 bash -c 'cat .env'",
)
SAMPLE_READS = (
    "timeout 5 cat .env.example",
    "if test -f .env; then cat .env.example; fi",
    "(ls -la .env)",
    "{ cat .env.example; }",
)
LAUNCHED_REFUSAL = "reading .env via shell"


def asked(place: Path, tool: str, given: dict[str, str], mode: str) -> tuple[dict[str, str], str]:
    """The tool input the hooks let through, and the refusal in its place when they stop the call."""
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(place.parent), "AGENTIHOOKS_TARGET": "claude"}
    call = {
        "hook_event_name": "PreToolUse",
        "session_id": "folder-search-check",
        "tool_name": tool,
        "tool_input": given,
        "permission_mode": mode,
        "cwd": str(place),
    }
    command = [sys.executable, "-m", "hooks"]
    done = subprocess.run(
        command, cwd=ROOT, env=env, input=json.dumps(call), capture_output=True, text=True, timeout=SECONDS
    )
    if done.returncode == 2:
        return {}, done.stderr
    done.check_returncode()
    answer: dict[str, dict[str, dict[str, str]]] = json.loads(done.stdout) if done.stdout.strip() else {}
    return {**given, **answer.get("hookSpecificOutput", {}).get("updatedInput", {})}, ""


def printed(place: Path, search: str) -> str:
    given, _ = asked(place, "Bash", {"command": search}, "bypassPermissions")
    command = ["bash", "-c", given.get("command", "")]
    return subprocess.run(command, cwd=place, capture_output=True, text=True, timeout=SECONDS).stdout


def hides_credentials() -> bool:
    """Whether each shell search prints the code line and no planted line, and the Grep tool leaves the dotenv and the
    shell startup file out in bypass mode and is refused elsewhere."""
    with TemporaryDirectory() as folder, ThreadPoolExecutor() as pool:
        place = Path(folder) / "project"
        place.mkdir()
        (place / "a.py").write_text(f"{CODE}\n", encoding="utf-8")
        for name in (".env", STARTUP):
            (place / name).write_text(f"{PLANTED}\n", encoding="utf-8")
        grep = {"pattern": "NEEDLE", "output_mode": "content", "path": str(place)}
        lines = [pool.submit(printed, place, search) for search in SEARCHES]
        narrowed = pool.submit(asked, place, "Grep", grep, "bypassPermissions")
        refused = pool.submit(asked, place, "Grep", grep, "default")
        shell = all(CODE in line.result() and PLANTED not in line.result() for line in lines)
        left_out = narrowed.result()[0].get("glob", "").partition("!{")[2].partition("}")[0].split(",")
        return shell and {".env", STARTUP} <= set(left_out) and REFUSAL in refused.result()[1]


def tells_apart(refused: tuple[str, ...], refusal: str, passed: tuple[str, ...]) -> bool:
    """Whether the hooks refuse each command of the first group with the refusal and let the second through unchanged."""
    with TemporaryDirectory() as folder, ThreadPoolExecutor() as pool:
        place = Path(folder) / "project"
        place.mkdir()
        for name in (".env", ".env.example"):
            (place / name).write_text(f"{PLANTED}\n", encoding="utf-8")
        stopped = [pool.submit(asked, place, "Bash", {"command": command}, "default") for command in refused]
        ways = {way: pool.submit(asked, place, "Bash", {"command": way}, "default") for way in passed}
        return all(refusal in answer.result()[1] for answer in stopped) and all(
            answer.result() == ({"command": way}, "") for way, answer in ways.items()
        )


def refuses_remote_searches() -> bool:
    """Whether the hooks refuse a recursive search in a container, a pod and over ssh, and let the form they show and a
    read of the logs through unchanged."""
    return tells_apart(REMOTE_SEARCHES, REMOTE_REFUSAL, REMOTE_WAYS)


def refuses_remote_reads() -> bool:
    """Whether the hooks refuse a read of a dotenv in a quoted remote command, and let a read of a plain file and of an
    example dotenv there through unchanged."""
    return tells_apart(REMOTE_READS, READ_REFUSAL, PLAIN_READS)


def refuses_launched_reads() -> bool:
    """Whether the hooks refuse a read of the planted dotenv bare, behind a launcher, in a shell if or loop and in
    brackets, and let a read of its sample and a listing in the same forms through unchanged."""
    return tells_apart(LAUNCHED_READS, LAUNCHED_REFUSAL, SAMPLE_READS)
