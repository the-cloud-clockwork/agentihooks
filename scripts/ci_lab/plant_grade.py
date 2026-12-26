import argparse
import json
import re
import subprocess
import sys
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scripts.ci_lab import plant_proofs, plant_publish
from scripts.ci_lab.digests import GradeInputs, grade_key
from scripts.ci_lab.outcomes import RETRIED
from scripts.ci_lab.remote.checkout import at

NOT_FAILED = frozenset({"success", "skipped", "neutral"})
CLEAN_TWIN = "clean twin"
TIMEOUT_S = 3000.0
READS = 10
READ_PAUSE_S = 5
READ_PAUSE_EACH_S = 1.5
PUSH_PAUSE_S = 3
FAULTS = (ValueError, OSError, subprocess.SubprocessError)
Pair = plant_proofs.Pair
Answer = list[Mapping[str, Any]] | Exception


@dataclass(frozen=True)
class Ports:
    fetch: Callable[[str, float], Mapping[str, Any]]
    sleep: Callable[[float], None]
    clock: Callable[[], float]
    push: Callable[[Path, plant_proofs.Pair, str, str], None]


def _fetch(path: str, timeout_s: float) -> Mapping[str, Any]:
    result = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True, timeout=min(30, timeout_s))
    return json.loads(result.stdout)


def _matching(repository: str, head: str, run: str, ports: Ports, deadline: float) -> list[Mapping[str, Any]]:
    slug = repository.removeprefix("https://github.com/")
    matching: list[Mapping[str, Any]] = []
    for page in range(1, 101):
        path = f"repos/{slug}/commits/{head}/check-runs?filter=all&per_page=100&page={page}"
        remaining = deadline - ports.clock()
        if remaining <= 0:
            raise TimeoutError(f"grade {run} expired while reading checks")
        rows = ports.fetch(path, remaining)["check_runs"]
        if ports.clock() >= deadline:
            raise TimeoutError(f"grade {run} expired while reading checks")
        matching.extend(
            row for row in rows if row.get("external_id") == run and row["name"].startswith(("lab/", "lab-shadow/"))
        )
        if len(rows) < 100:
            return matching
    raise ValueError(f"grade {run} check history exceeds one hundred pages")


def _run(repository: str, head: str, base: str) -> str:
    return grade_key(GradeInputs(repository, head, base, "pull_request", base))


def _finished(repository: str, head: str, run: str, ports: Ports, deadline: float) -> list[Mapping[str, Any]]:
    """The checks of a grade once all are completed, or none while it still runs."""
    rows = _matching(repository, head, run, ports, deadline)
    required = [row for row in rows if row["name"].split("/", 1)[1] == "required"]
    if len(required) > 1:
        raise ValueError(f"grade {run} has ambiguous required checks")
    return rows if required and all(row["status"] == "completed" for row in rows) else []


def _graded(
    root: Path, repository: str, queue: deque[tuple[str, Pair]], ports: Ports, deadline: float, timeout_s: float
) -> Iterator[tuple[str, Answer]]:
    """Push every queued head with its pair, then give each its checks or the error that ended it, in the order they
    finish. The caller may queue further heads between two answers. A read GitHub fails is tried again, `READS` times
    in a row at most."""
    pending: dict[str, str] = {}
    failed: Counter[str] = Counter()
    while (queue or pending) and ports.clock() < deadline:
        while queue and ports.clock() < deadline:
            head, pair = queue.popleft()
            try:
                ports.push(root, pair, head, repository)
                pending[head] = _run(repository, head, pair.base)
            except FAULTS as error:
                yield head, error
            if queue:
                ports.sleep(PUSH_PAUSE_S)
        for head, run in list(pending.items()):
            try:
                answer: Answer = _finished(repository, head, run, ports, deadline)
                failed[head] = 0
            except subprocess.SubprocessError as error:
                failed[head] += 1
                answer = error if failed[head] == READS else []
            except (ValueError, OSError) as error:
                answer = error
            if answer:
                del pending[head]
                yield head, answer
        if pending and not queue:
            pause = max(READ_PAUSE_S, READ_PAUSE_EACH_S * len(pending))
            ports.sleep(min(pause, max(0, deadline - ports.clock())))
    pending |= {head: _run(repository, head, pair.base) for head, pair in queue}
    for head, run in pending.items():
        yield head, TimeoutError(f"grade {run} did not finish within {timeout_s} seconds")


def _verdict(rows: list[Mapping[str, Any]], pair: plant_proofs.Pair, planted: bool) -> str:
    checks = {row["name"].split("/", 1)[1]: row for row in rows}
    if len(checks) != len(rows):
        raise ValueError(f"{pair.name} grade has ambiguous gate checks")
    required = checks.pop("required")
    gate = pair.gate.partition("/")[0]
    named = {gate, *pair.also}
    side = "plant" if planted else "twin"
    red = planted and not pair.retry
    expected = "failure" if red else "success"
    failed = {gate for gate, check in checks.items() if check["conclusion"] not in NOT_FAILED}
    if (
        required["conclusion"] != expected
        or failed != (named if red else set())
        or any(name not in checks or checks[name]["conclusion"] != expected for name in named)
    ):
        raise ValueError(f"{pair.name} {side} grade has the wrong verdict: {failed}")
    output: Mapping[str, Any] = checks[gate].get("output") or {}
    if pair.retry and (f"- {RETRIED} " in (output.get("summary") or "")) != planted:
        raise ValueError(f"{pair.name} {side} grade names {'no' if planted else 'a'} retry")
    if red:
        diagnostic = pair.reason.partition(":")[0]
        if not re.search(rf"\b{re.escape(diagnostic)}\b", output.get("text") or ""):
            raise ValueError(f"{pair.name} plant grade lacks the expected diagnostic: {diagnostic}")
    return str(required["html_url"])


def _clean(answer: Answer) -> Exception | None:
    """Why the clean twin proves nothing, if it does not: no grade, a red required check or any red gate."""
    if isinstance(answer, Exception):
        return answer
    red = sorted(row["name"].split("/", 1)[1] for row in answer if row["conclusion"] not in NOT_FAILED)
    return ValueError(f"clean twin grade has the wrong verdict: {red}") if red else None


def _judged(answer: Answer, pair: Pair, planted: bool) -> str | Exception:
    if isinstance(answer, Exception):
        return answer
    try:
        return _verdict(answer, pair, planted)
    except ValueError as error:
        return error


def prove_all(
    root: Path,
    names: Sequence[str],
    base: str,
    repository: str,
    ports: Ports,
    timeout_s: float = TIMEOUT_S,
) -> Iterator[tuple[str, dict[str, str] | Exception]]:
    """Grade the named plants together and give each its proof or the error that refuses it, as it ends. A plant is
    pushed once its twin is green. Plants without twin edits share the clean twin of the base; when that one is not
    green it is the last result, under `CLEAN_TWIN`. `timeout_s` bounds the whole run."""
    if timeout_s <= 0:
        raise ValueError("the grade timeout must be positive")
    deadline = ports.clock() + timeout_s
    twins: dict[str, list[Pair]] = {}
    for name in names:
        try:
            pair = plant_proofs.prepare(root, name, base)
        except FAULTS as error:
            yield name, error
        else:
            twins.setdefault(pair.green, []).append(pair)
    greens: dict[str, str] = {}
    plants: dict[str, Pair] = {}
    queue = deque((green, group[0]) for green, group in twins.items())
    for head, answer in _graded(root, repository, queue, ports, deadline, timeout_s):
        for pair in twins.get(head, []):
            if pair.clean and (stop := _clean(answer)):
                yield CLEAN_TWIN, stop
                return
            link = _judged(answer, pair, False)
            if isinstance(link, Exception):
                yield pair.name, link
            else:
                greens[pair.name] = link
                plants[pair.red] = pair
                queue.append((pair.red, pair))
        if head in twins:
            continue
        pair = plants[head]
        link = _judged(answer, pair, True)
        if isinstance(link, Exception):
            yield pair.name, link
            continue
        yield (
            pair.name,
            {
                "plant": pair.name,
                "gate": pair.gate,
                "reason": pair.reason,
                "base": pair.base,
                "green": greens[pair.name],
                "red": link,
                "green_run": _run(repository, pair.green, pair.base),
                "red_run": _run(repository, pair.red, pair.base),
            },
        )


def prove(
    root: Path, name: str, base: str, repository: str, ports: Ports, timeout_s: float = TIMEOUT_S
) -> dict[str, str]:
    """The proof of one plant; raise what refuses it."""
    _, result = next(prove_all(root, [name], base, repository, ports, timeout_s))
    if isinstance(result, Exception):
        raise result
    return result


def _told(error: Exception) -> str:
    refusal = error.stderr if isinstance(error, subprocess.CalledProcessError) else None
    return f"{error} {refusal or ''}".strip()


def _row(name: str, result: dict[str, str] | Exception) -> str:
    if isinstance(result, Exception):
        reason = " ".join(_told(result).split()).replace("|", "\\|")
        return f"| {name} | not proven | {reason} | | |\n"
    return (
        f"| {name} | {result['gate']} | {result['reason']} | "
        f"[green]({result['green']}) ({result['green_run']}) | "
        f"[red]({result['red']}) ({result['red_run']}) |\n"
    )


def main(argv: Sequence[str], environ: Mapping[str, str], ports: Ports | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.ci_lab grade")
    parser.add_argument(
        "--plant",
        choices=sorted(path.stem for path in (Path.cwd() / plant_proofs.CATALOG).glob("*.json")),
        nargs="+",
        required=True,
    )
    parser.add_argument("--base", default="origin/dev")
    parser.add_argument("--repository")
    parser.add_argument("--timeout", type=float, default=TIMEOUT_S)
    arguments = parser.parse_args(argv)
    root = Path.cwd()
    try:
        repository = arguments.repository
        if repository is None:
            remote = at(root)("remote", "get-url", "origin")
            remote.check_returncode()
            repository = remote.stdout.strip()
        parsed = urlsplit(repository.replace("git@github.com:", "https://github.com/"))
        if parsed.hostname != "github.com":
            raise ValueError("a GitHub repository URL is required")
        canonical = f"https://github.com{parsed.path.rstrip('/').removesuffix('.git')}".lower()
        used = ports or Ports(_fetch, time.sleep, time.monotonic, plant_publish.publish)
        failed = False
        for name, result in prove_all(root, arguments.plant, arguments.base, canonical, used, arguments.timeout):
            if summary := environ.get("GITHUB_STEP_SUMMARY"):
                with Path(summary).open("a") as output:
                    output.write(_row(name, result))
            if isinstance(result, Exception):
                failed = True
                print(f"{name}: {_told(result)}", file=sys.stderr, flush=True)
            else:
                print(json.dumps(result), flush=True)
        return int(failed)
    except FAULTS as error:
        print(_told(error), file=sys.stderr)
        return 1
