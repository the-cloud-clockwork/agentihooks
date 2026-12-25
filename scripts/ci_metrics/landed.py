"""Reads every commit that landed on the integration branch of each repository the GitHub App can read.

The integration branch is dev, else the default branch. The history is read 100 commits a call without pull requests,
since a page that also asks for them takes several times as long and can fail; only the commits whose subject ends in no
squash number are asked for theirs, in smaller batches.
"""

import json
import re
import subprocess
import time
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import batched
from typing import Any

from scripts.ci_metrics import report
from scripts.ci_storage import rows
from scripts.swarm import metrics_outbox

READ_USER_ENV = "AGENTIHOOKS_METRICS_READ_USER"
READ_PASSWORD_ENV = "AGENTIHOOKS_METRICS_READ_PASSWORD"
INTEGRATION = "dev"
DAYS = 120
OVERLAP_HOURS = 6
ATTEMPTS = 3
TIMEOUT_S = 60
LOOKUPS = 50
WORKERS = 4
CLOCK_SKEW = timedelta(minutes=10)
SQUASH = re.compile(r"\(#(\d+)\)$")
SPACE = re.compile(r"(\s)")
HISTORY = """query($owner:String!,$name:String!,$rev:String!,$since:GitTimestamp!,$until:GitTimestamp!,$after:String){
repository(owner:$owner,name:$name){object(expression:$rev){... on Commit{oid
history(first:100,since:$since,until:$until,after:$after){totalCount pageInfo{hasNextPage endCursor}
nodes{oid message committedDate author{name user{login}}}}}}}}"""
MERGED = """query($owner:String!,$name:String!,$branch:String!){repository(owner:$owner,name:$name){
pullRequests(first:20,states:MERGED,baseRefName:$branch,orderBy:{field:UPDATED_AT,direction:DESC}){
pageInfo{hasNextPage} nodes{mergedAt updatedAt}}}}"""
NAMED = "associatedPullRequests(first:100){nodes{number merged baseRefName}}"


class Unread(Exception):
    """One repository's commits could not be read or shipped whole."""


@dataclass(frozen=True)
class Repository:
    """One repository, its owner and name in one, and its default branch."""

    name: str
    default: str


def repositories() -> list[Repository]:
    """Every repository the GitHub App installation can read."""
    found = rows("installation/repositories?per_page=100", "repositories")
    return [Repository(item["full_name"], item["default_branch"]) for item in found]


def graphql(repo: str, query: str, *fields: tuple[str, str]) -> dict[str, Any]:
    """The repository of one GraphQL read through gh, tried again when GitHub fails it."""
    owner, name = repo.split("/")
    given = (("query", query), ("owner", owner), ("name", name), *fields)
    command = ["gh", "api", "graphql", *(part for key, value in given for part in ("-f", f"{key}={value}"))]
    reason = ""
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(attempt * 2)
        try:
            done = subprocess.run(command, capture_output=True, text=True, check=True, timeout=TIMEOUT_S)
        except subprocess.CalledProcessError as failed:
            reason = " ".join(str(failed.stderr).split())
        except subprocess.TimeoutExpired:
            reason = f"no answer in {TIMEOUT_S} seconds"
        else:
            return json.loads(done.stdout)["data"]["repository"]
    raise Unread(f"GitHub read failed: {reason}")


def history(repo: str, branch: str, since: datetime, until: datetime) -> list[dict[str, Any]] | None:
    """The commits of a branch in the window, newest first, or None when the repository has no such branch.

    Later pages are read from the commit the first page saw, so a push in between moves no page.
    """
    window = (("since", since.isoformat()), ("until", until.isoformat()))
    found: list[dict[str, Any]] = []
    place = (("rev", f"refs/heads/{branch}"),)
    while True:
        head = graphql(repo, HISTORY, *window, *place)["object"]
        if head is None:
            return None
        page = head["history"]
        found.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        place = (("rev", head["oid"]), ("after", page["pageInfo"]["endCursor"]))
    if len(found) != page["totalCount"]:
        raise Unread(f"GitHub counts {page['totalCount']} commits on {branch} and listed {len(found)}")
    return found


def commits(repo: Repository, since: datetime, until: datetime) -> tuple[str, list[dict[str, Any]]]:
    """The branch counted and its commits in the window, oldest first; an empty repository has none."""
    for branch in dict.fromkeys((INTEGRATION, repo.default)):
        found = history(repo.name, branch, since, until)
        if found is not None:
            return branch, sorted(found, key=landed_at)
    return repo.default, []


def landed_at(commit: Mapping[str, Any]) -> datetime:
    """The committer date of a commit."""
    return datetime.fromisoformat(commit["committedDate"])


def squash_number(commit: Mapping[str, Any]) -> int:
    """The pull request number that ends a squash subject, else 0."""
    subject = commit["message"].partition("\n")[0].strip()
    match = SQUASH.search(subject)
    return int(match[1]) if match else 0


def named(repo: str, branch: str, oids: Sequence[str]) -> dict[str, int]:
    """The pull request merged into the branch that GitHub names for each commit, 0 for none."""
    asked = " ".join(f'c{index}:object(oid:"{oid}"){{... on Commit{{{NAMED}}}}}' for index, oid in enumerate(oids))
    query = f"query($owner:String!,$name:String!){{repository(owner:$owner,name:$name){{{asked}}}}}"
    found = graphql(repo, query)
    return {
        oid: next(
            (
                pull["number"]
                for pull in found[f"c{index}"]["associatedPullRequests"]["nodes"]
                if pull["merged"] and pull["baseRefName"] == branch
            ),
            0,
        )
        for index, oid in enumerate(oids)
    }


def last_merge(repo: str, branch: str) -> datetime | None:
    """A time no pull request was merged into the branch after, or None when none ever was.

    A merge updates its pull request, so one beyond the page read was merged no later than the oldest update on it.
    """
    found = graphql(repo, MERGED, ("branch", branch))["pullRequests"]
    times = [datetime.fromisoformat(pull["mergedAt"]) for pull in found["nodes"]]
    if found["pageInfo"]["hasNextPage"]:
        times.append(datetime.fromisoformat(found["nodes"][-1]["updatedAt"]))
    return max(times, default=None)


def pull_requests(repo: str, branch: str, found: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """The pull request number of each commit, 0 for a direct push.

    A commit made after the last merge came from no pull request, so GitHub is not asked about it.
    """
    numbers = {commit["oid"]: squash_number(commit) for commit in found}
    unnumbered = [commit for commit in found if not numbers[commit["oid"]]]
    merged = last_merge(repo, branch) if unnumbered else None
    if merged is None:
        return numbers
    asked = [commit["oid"] for commit in unnumbered if landed_at(commit) <= merged + CLOCK_SKEW]
    for oids in batched(asked, LOOKUPS):
        numbers |= named(repo, branch, oids)
    return numbers


def author(commit: Mapping[str, Any]) -> str:
    """The author's login, else the name without any mail address in it."""
    person = commit["author"]
    if person["user"]:
        return person["user"]["login"]
    return "".join(part for part in SPACE.split(person["name"] or "") if "@" not in part).strip()


def landed_rows(repo: str, branch: str, found: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The ci_landed rows of some commits of one branch."""
    numbers = pull_requests(repo, branch, found)
    return [
        report.landed_row(repo, branch, commit["oid"], landed_at(commit), numbers[commit["oid"]], author(commit))
        for commit in found
    ]


def newest_stored(sink: metrics_outbox.Settings, reader: metrics_outbox.Settings, until: datetime) -> dict[str, int]:
    """The newest stored commit time up to `until` of each repository, in milliseconds.

    The table is made first, since a read of a table that does not exist looks like a refused one.
    """
    if not metrics_outbox.post(sink, report.LANDED.ddl(), b""):  # pyright: ignore[reportUnknownMemberType]
        raise SystemExit("ci landed refused: the metrics sink did not make the ci_landed table")
    query = (
        f"SELECT ledger, max(landed_ms) AS newest FROM {metrics_outbox.DATABASE}.{report.LANDED.name}"
        f" WHERE landed_ms <= {round(until.timestamp() * 1000)} GROUP BY ledger FORMAT JSONEachRow"
    )
    headers = {metrics_outbox.USER_HEADER: reader.user, metrics_outbox.KEY_HEADER: reader.password}
    try:
        request = urllib.request.Request(reader.url, data=query.encode(), headers=headers)
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            found = [json.loads(line) for line in reply.read().splitlines()]
    except (OSError, ValueError) as failed:
        raise SystemExit(f"ci landed refused: the stored commit times could not be read: {failed}") from failed
    return {item["ledger"]: int(item["newest"]) for item in found}
