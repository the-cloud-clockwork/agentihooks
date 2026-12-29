"""Ask GitHub, beside the other stages, for the newest type proof of the tree a push holds, and say when none is green."""

import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from typing import Any, cast

from scripts.swarm import merge_queue, run_wait
from scripts.swarm.store import SwarmError

WAIT_S = 2.0
READ_S = 15
GREEN = "green"
LANDING_REQUIRED_AT = datetime(2026, 12, 30, 21, tzinfo=UTC)
QUERY = """query($url: URI!) { resource(url: $url) { ... on Workflow {
  runs(first: 100, orderBy: {field: CREATED_AT, direction: DESC}) { nodes { url checkSuite {
    branch { name } commit { tree { oid } }
    checkRuns(first: 1, filterBy: {checkName: "branch-type-gate"}) { nodes { status conclusion } }
    landingChecks: checkRuns(first: 1, filterBy: {checkName: "landing"}) { nodes { status conclusion } }
  } } } } } }"""


@dataclass(frozen=True)
class Push:
    repository: tuple[str, str]
    head: str
    tree: str
    branch: str
    landing: bool


def landing_kind(now: datetime | None = None) -> str:
    return "landing" if (now or datetime.now(UTC)) >= LANDING_REQUIRED_AT else "type-gate"


def newest(runs: list[dict[str, Any]], push: Push, proof: str = "type-gate") -> tuple[str, str]:
    unfinished = earlier = ("", "")
    for run in runs:
        suite, link = run["checkSuite"], run["url"]
        aggregate = suite.get("landingChecks", {}).get("nodes", [])
        landing = [job for job in aggregate if job["conclusion"] != "SKIPPED"]
        jobs = landing if landing else [] if proof == "landing" else suite["checkRuns"]["nodes"]
        for job in jobs:
            green = job["conclusion"] == "SUCCESS"
            if suite["commit"]["tree"]["oid"] != push.tree:
                if green and not earlier[0] and suite["branch"] == {"name": push.branch}:
                    earlier = ("earlier", link)
            elif job["status"] != "COMPLETED":
                unfinished = unfinished if unfinished[0] else ("unfinished", link)
            elif job["conclusion"] not in ("SKIPPED", "CANCELLED"):
                return (GREEN, link) if green else unfinished if unfinished[0] else ("red", link)
    return unfinished if unfinished[0] else earlier if earlier[0] else ("no", "")


class Asked:
    """One question to GitHub, asked in a thread of its own: the type proof of a push and the findings that hold it."""

    def __init__(self, push: Push, proof: str = "type-gate") -> None:
        self.push = push
        self.proof = proof
        self.found: list[tuple[str, str]] = []
        self.graded = ""
        self.findings: list[tuple[str, str]] = []
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        url = f"https://github.com/{'/'.join(self.push.repository)}/actions/workflows/proofs.yml"
        try:
            workflow = merge_queue.graphql(QUERY, {"url": url}, timeout=READ_S)["resource"]
            if workflow:
                self.found.append(newest(workflow["runs"]["nodes"], self.push, self.proof))
                if self.push.landing and self.proof == "type-gate":
                    state, link = newest(workflow["runs"]["nodes"], self.push, "landing")
                    if state != GREEN:
                        _keep(self.push, state, link, "landing")
                if link := self.found[0][1]:
                    self.graded, self.findings = run_wait.static_findings(link, "prepush.type_proof")
        except run_wait.Unfinished:
            self.found[0] = ("unfinished", self.found[0][1])
        except (SwarmError, run_wait.Unreachable, KeyError, TypeError, AttributeError) as error:
            print(f"ci_prepush: type proof not read; GitHub did not answer: {error}", file=sys.stderr)

    def standing(self, root: Path, wait: float = WAIT_S) -> list[str]:
        """Return the findings of the proof in files HEAD holds as the proof graded them, none when GitHub has not
        answered ``wait`` seconds after the caller's own work."""
        self.reader.join(wait)
        same = ["git", "-C", str(root), "diff", "--quiet", self.graded, "HEAD", "--"]
        return [
            text for path, text in self.findings if not subprocess.run([*same, path], capture_output=True).returncode
        ]

    def warning(self) -> str:
        self.reader.join(WAIT_S)
        if not self.found or self.found[0][0] == GREEN:
            return ""
        state, link = self.found[0]
        _keep(self.push, state, link, self.proof)
        label = "landing" if self.proof == "landing" else "type"
        named = f"{state} {label} proof of tree {self.push.tree[:12]}" + (f", {link}" if link else "")
        command = f"gh workflow run proofs.yml --ref {self.push.branch or 'BRANCH'} -f proof={self.proof}"
        return f"{named}; run it and land on green: {command}"

    def warnings(self, root: Path) -> list[str]:
        """Return the lines a push that goes is told: the warning of its proof, then each finding that holds a
        landing."""
        told = [line] if (line := self.warning()) else []
        if not self.found:
            return told
        return told + [
            f"the type proof {self.found[0][1]} holds the landing: {finding}" for finding in self.standing(root)
        ]


def _keep(push: Push, state: str, link: str, proof: str = "type-gate") -> None:
    from scripts.gates import base, log

    rows, tool = cast(Any, log), "landing" if push.landing else "push"
    reason = f"{state} head={push.head} tree={push.tree} branch={push.branch} {link}".rstrip()
    try:
        who = cast(Any, base).Who.from_env()
        if who.swarm:
            gate = "landing-proof" if proof == "landing" else "type-proof"
            rows.append(who.swarm, rows.Row.of(gate, "observe", who, tool, reason))
    except Exception as error:
        print(f"ci_prepush: proof notice not logged: {error}")
