"""Lab health for the Doctor: an unreachable lab, mismatches on an authoritative gate, gates that cannot be read, a
predicted hotfix, merge group or dev grading wait above its limit and a verdict cache hit ratio under its floor."""

import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts.ci_lab import delivery, shadow, shadow_report, static_exclusions, static_gates
from scripts.swarm import lab_capacity, release_wait
from scripts.swarm.health.findings import CI_BEHIND_MINUTES, MINUTE_MS, Finding, ci_behind_minutes

HIT_FLOOR_ENV = "AGENTIHOOKS_DOCTOR_LAB_HIT_FLOOR"
HIT_FLOOR = 0.6
FRACTION = re.compile(r"0(\.\d*)?|1(\.0*)?|\.\d+")
HEADS = 10
UNREACHABLE = "lab unreachable"
BEHIND = "lab behind"
HIT_RATIO = "lab cache hit ratio"
MISMATCH = "lab gate mismatch"
UNREADABLE = "lab gates unreadable"
BASE = "dev"
BASE_TREE = """query($owner: String!, $name: String!, $workflows: String!, $delivery: String!, $exclusions: String!) {
  repository(owner: $owner, name: $name) {
    workflows: object(expression: $workflows) { ... on Tree { entries { name object { ...file } } } }
    delivery: object(expression: $delivery) { ...file }
    exclusions: object(expression: $exclusions) { ...file }
  }
}
fragment file on Blob { text isTruncated }"""


@dataclass(frozen=True)
class Limits:
    """The predicted wait in minutes past which the lab is behind, and the verdict cache hit ratio floor."""

    behind_minutes: int = CI_BEHIND_MINUTES
    hit_floor: float = HIT_FLOOR

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Limits":
        """The limits the environment sets, each falling back to its default when unset or malformed."""
        raw = environ.get(HIT_FLOOR_ENV)
        return cls(ci_behind_minutes(environ), float(raw) if raw and FRACTION.fullmatch(raw) else HIT_FLOOR)


def _unreachable(slug: str, block: dict[str, Any], now_ms: int) -> Finding:
    """The failed read as a finding, measured in minutes from the last good read or, with none, the failure."""
    url, error, good = block["url"], block["error"], block.get("at")
    minutes = (now_ms - (good or block["error_at"])) // MINUTE_MS
    return Finding(
        UNREACHABLE,
        slug,
        f"the lab at {url} has not answered a capacity read for {minutes} minutes: {error}",
        (f"lab {url}", f"error at {block['error_at']}: {error}", f"last good read at {good or 'never'}"),
        "the last capacity read failed",
        minutes,
    )


def _behind(slug: str, block: dict[str, Any], now_ms: int, limit: int) -> list[Finding]:
    """The fresh reading's hotfix, merge group or dev grading wait as a finding when it runs past the limit."""
    minutes = lab_capacity.behind(block, now_ms)
    if minutes <= limit:
        return []
    return [
        Finding(
            BEHIND,
            slug,
            lab_capacity.BEHIND.format(minutes=minutes),
            (f"hotfix, merge group or dev grading predicted wait {minutes} minutes", f"capacity read at {block['at']}"),
            f"a predicted hotfix, merge group or dev grading wait above {limit} minutes",
            minutes,
        )
    ]


def _hit_ratios(block: dict[str, Any], now_ms: int, floor: float) -> list[Finding]:
    """One finding per class of a fresh reading whose verdict cache answers under the floor."""
    if now_ms - block["at"] > lab_capacity.FRESH_MS:
        return []
    found: list[Finding] = []
    for name, entry in sorted(block["capacity"]["classes"].items()):
        ratio = entry.get("verdict_cache_hit_ratio")
        if ratio is None or ratio >= floor:
            continue
        found.append(
            Finding(
                HIT_RATIO,
                name,
                f"the lab verdict cache answered {round(ratio * 100)} percent of {name} lookups, "
                f"under the floor of {round(floor * 100)} percent",
                (f"class {name} verdict cache hit ratio {ratio}", f"capacity read at {block['at']}"),
                f"a verdict cache hit ratio below {floor} ({HIT_FLOOR_ENV})",
                round(ratio * 100),
            )
        )
    return found


def findings(slug: str, block: dict[str, Any] | None, now_ms: int, limits: Limits) -> list[Finding]:
    """Every capacity finding of the swarm's stored lab block: a failed last read alone, else a wait past the limit
    and each class under the hit floor."""
    if block is None:
        return []
    if block["error"]:
        return [_unreachable(slug, block, now_ms)]
    return [*_behind(slug, block, now_ms, limits.behind_minutes), *_hit_ratios(block, now_ms, limits.hit_floor)]


def gate_findings(counted: Mapping[str, int], heads: int) -> list[Finding]:
    """One finding per authoritative gate with a mismatch over the newest heads."""
    return [
        Finding(
            MISMATCH,
            gate,
            f"the authoritative gate {gate} disagrees with GitHub Actions on {count} of the newest {heads} "
            "pull request heads",
            (
                f"gate {gate} is authoritative in delivery.yaml",
                f"lab check {shadow_report.LISTED_NAME}{gate} or {shadow.LAB_NAME}{gate}, the newer, against the "
                f"github-actions job on the newest {heads} pull request heads",
            ),
            "any mismatch on an authoritative gate",
            count,
        )
        for gate, count in sorted(counted.items())
        if count > 0
    ]


def _differs(sha: str, runs: Sequence[Mapping[str, Any]], gate: str, sources: shadow.Sources) -> bool:
    """Whether the head holds an Actions verdict and a lab verdict on the listed gate that disagree."""
    found = shadow_report.head(sha, runs, gate, sources, listed=True)
    return found is not None and shadow_report.mismatch(found)


def mismatches(
    fetch: shadow_report.Fetch, repository: str, gates: Sequence[str], sources: shadow.Sources, heads: int
) -> dict[str, int]:
    """Each listed gate's mismatches over the newest pull request heads. The heads and each head's check runs are
    read once for every gate, so a pass costs the same reads whatever the gates; a head counts for a gate when its
    Actions verdict differs from the lab's newest check run under either name the lab posts. No gate, no read."""
    if not gates:
        return {}
    newest = islice(shadow_report.heads_of(fetch, repository, shadow_report.PULL_REQUEST), heads)
    checked = [(sha, shadow_report.check_runs(fetch, repository, sha)) for sha in newest]
    return {gate: sum(_differs(sha, runs, gate, sources) for sha, runs in checked) for gate in gates}


def read(store: Any, slug: str, now_ms: int, environ: Mapping[str, str]) -> list[Finding]:
    """The capacity findings over the swarm's stored lab reading."""
    return findings(slug, lab_capacity.status(store, slug), now_ms, Limits.from_env(environ))


def _whole(path: str, blob: Mapping[str, Any]) -> str:
    if blob["isTruncated"] or blob["text"] is None:
        raise ValueError(f"GitHub returned {path} incomplete")
    return blob["text"]


def base_files(repository: str) -> dict[str, str]:
    """The text by path of what the lab gates are judged from at the head of dev: delivery.yaml, every workflow and
    the static gate exclusions where the branch has them. One GitHub call whatever the number of workflows."""
    owner, name = repository.split("/")
    variables = {
        "query": BASE_TREE,
        "owner": owner,
        "name": name,
        "workflows": f"{BASE}:{delivery.WORKFLOWS}",
        "delivery": f"{BASE}:{delivery.DELIVERY}",
        "exclusions": f"{BASE}:{static_exclusions.PATH}",
    }
    fields = [part for key, value in variables.items() for part in ("-f", f"{key}={value}")]
    answer = shadow_report.gh_api(["graphql", *fields], timeout=shadow_report.TIMEOUT_S, text=True)
    tree = json.loads(answer.stdout)["data"]["repository"]
    if not tree:
        raise ValueError("GitHub returned no repository")
    entries = (tree["workflows"] or {"entries": ()})["entries"]
    blobs = {f"{delivery.WORKFLOWS}/{entry['name']}": entry["object"] for entry in entries}
    blobs |= {delivery.DELIVERY: tree["delivery"], static_exclusions.PATH: tree["exclusions"]}
    for path in (delivery.DELIVERY, static_gates.WORKFLOW.as_posix()):
        if not blobs.get(path):
            raise ValueError(f"{BASE} holds no {path}")
    return {path: _whole(path, blob) for path, blob in blobs.items() if blob}


def _reason(error: Exception) -> str:
    if isinstance(error, subprocess.TimeoutExpired):
        return f"GitHub did not answer in {error.timeout:.0f} seconds"
    if isinstance(error, subprocess.CalledProcessError):
        return " ".join(str(error.stderr).split())
    return str(error)


def _unreadable(slug: str, repository: str, reason: str) -> Finding:
    return Finding(
        UNREADABLE,
        slug,
        f"the lab gates of {repository or slug} cannot be read: {reason}",
        (f"repository {repository or 'unnamed'} at {BASE}", f"error: {reason}"),
        f"the last read of {delivery.DELIVERY} and the workflows at {BASE} failed",
    )


def read_gates(
    store: Any, slug: str, environ: Mapping[str, str], fetch: shadow_report.Fetch = shadow_report.api
) -> list[Finding]:
    """The mismatch findings over the authoritative gates of delivery.yaml at the head of the repository's dev
    branch, with lab verdicts from the App the environment names, or one finding when that branch cannot be read. No
    head is read while no gate is authoritative, and no repository checkout is needed."""
    repository = release_wait.repository(store.config(slug))
    if not repository:
        return [_unreadable(slug, "", "the swarm names no GitHub repository")]
    try:
        files = base_files(repository)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return [_unreadable(slug, repository, _reason(error))]
    with TemporaryDirectory() as folder:
        root = Path(folder)
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        gates = delivery.authoritative(root)
        if not gates:
            return []
        app = environ.get(shadow_report.LAB_APP)
        if not app:
            raise ValueError(f"{shadow_report.LAB_APP} names no lab App, so authoritative gate mismatches are unknown")
        sources = shadow.Sources(shadow.static_jobs(root), app)
    return gate_findings(mismatches(fetch, repository, gates, sources, HEADS), HEADS)
