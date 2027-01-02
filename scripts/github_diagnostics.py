import hashlib
import json
import re
import time
from datetime import UTC, datetime

from scripts.aicode_tokens import atomic_write
from scripts.platform_compat import file_lock
from scripts.swarm import github_reads

CEILING = 300
HOUR = 3600
DIAGNOSTIC = re.compile(r"^/?repos/[^/]+/[^/]+/actions/(?:runs/\d+/jobs|jobs/\d+/logs)(?:\?|$)")


class Refused(ValueError):
    pass


def endpoint(command: list[str]) -> str | None:
    if len(command) < 3 or command[1] != "api":
        return None
    return next((word for word in command[2:] if DIAGNOSTIC.match(word)), None)


def admit(command: list[str], agent: str, now: float) -> str | None:
    path = endpoint(command)
    if not agent or path is None:
        return None
    if "--paginate" in command:
        return "GitHub diagnostic pagination refused: read one page through agentihooks github-app read ENDPOINT"
    key = hashlib.sha256(agent.encode()).hexdigest()
    entry = github_reads.home() / f"diagnostic-{key}.json"
    with file_lock(entry.with_suffix(".lock")):
        try:
            kept = [stamp for stamp in json.loads(entry.read_text()) if now - HOUR < stamp <= now]
        except FileNotFoundError:
            kept = []
        if len(kept) >= CEILING:
            at = datetime.fromtimestamp(min(kept) + HOUR, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
            return (
                f"GitHub diagnostic read refused for {agent}: {len(kept)} reads, ceiling {CEILING} per rolling hour; "
                f"next read at {at}. Read retained answers with agentihooks github-app read {path} --cached-only"
            )
        atomic_write(entry, json.dumps([*kept, now]).encode(), 0o600)
    return None


def read(path: str, agent: str, cached_only: bool, command: list[str], env: dict[str, str]) -> str:
    if not DIAGNOSTIC.match(path):
        raise ValueError("a diagnostic read needs one run jobs or job logs endpoint")

    def fetch() -> str:
        if cached_only:
            raise Refused("no retained diagnostic answer; no GitHub request made")
        if refusal := admit(["gh", "api", path], agent, time.time()):
            raise Refused(refusal)
        result = github_reads.rest(
            f"agent.{agent}",
            command,
            capture_output=True,
            check=True,
            text=True,
            timeout=30,
            env=env,
        )
        return result.stdout

    if "/logs" in path:
        return github_reads.job_log(path, fetch)
    return str(github_reads.snapshot(path, time.time(), lambda: {"body": fetch()})["body"])
