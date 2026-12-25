"""Live check that the pages are published from a home machine and the public page names a late commit of dev."""

import http.client
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from scripts.swarm.lab_start_check import CannotTell

REPO = "the-cloud-clockwork/agentihooks"
CLASSES = f"https://raw.githubusercontent.com/{REPO}/dev/.github/runner-classes.json"
COMMITS = f"https://github.com/{REPO}/commits/dev.atom"
PAGE = "https://the-cloud-clockwork.github.io/agentihooks/devlog/"
NEWEST = 20
TIMEOUT_S = 5


def read(url: str) -> str:
    """Return the text of a public address, or raise CannotTell where it gives no answer."""
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as answer:
            return answer.read().decode()
    except (OSError, http.client.HTTPException) as error:
        raise CannotTell(f"cannot tell, {url} gave no answer: {error}") from error


def published() -> bool:
    """Whether the publishing job has the light home class and the page names one of the newest commits of dev."""
    with ThreadPoolExecutor() as pool:
        classes, commits, page = pool.map(read, (CLASSES, COMMITS, PAGE))
    late: list[str] = re.findall(r"Commit/([0-9a-f]{40})", commits)[:NEWEST]
    if not late:
        raise CannotTell(f"cannot tell, {COMMITS} names no commit")
    return json.loads(classes).get("pages.yml/deploy") == "light" and any(f"/commit/{sha}" in page for sha in late)
