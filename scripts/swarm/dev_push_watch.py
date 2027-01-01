"""Dev push watch: tells the agents whose landings are in a red Dev push round about each error the round added.

The promotion refresh of the tick calls it. It reads the failed jobs of a round while the round still runs, so a repair
can join the next one. Each receiver gets one notice for a round, and another only when the round shows a new error text:
failed tests with the same error text are one cause. An error or a cause the last finished round already held is not
told again. An error goes to the landings since the last green round that changed its own file or a file its failure
text names, for a cause in several test files the file all of them name, else to every landing since then; the master
hears of an error when one of its landings has no live agent or names no task. One agent takes the repair of a round,
and later notices name it. A job whose runner was lost goes to no landing: the slave seat hears of it and the round starts again once.
A round dropped before its short set ran starts again once behind a newer red one, so its head gets its verdict.

In the swarm of this repository it also tells the master of each failed run a schedule started, here or in antoncore.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import takewhile
from typing import TYPE_CHECKING, Any, cast

from scripts.ci_gate_dispatch import SHORT_RUN, SHORT_SET
from scripts.inbox.record_step import step
from scripts.inbox.store import InboxStore
from scripts.swarm import dev_red, github_reads, naming, panic, promotion_owner, promotion_watch, release_wait
from scripts.swarm.ledger_events import Mail
from scripts.swarm.store import PREFIX, SwarmError

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands
    from scripts.swarm.store import RedisStore, SwarmConfig

CALLER = "swarm.dev_push_watch"
RUNS = f"repos/{{owner}}/{{repo}}/actions/workflows/{SHORT_RUN}/runs?branch=dev&event=push&per_page=100"
RUNS_JQ = ".workflow_runs[] | {id, status, conclusion, head_sha, html_url, run_attempt} | @json"
NEWER_JQ = ".workflow_runs[] | {id, conclusion} | @json"
FAILED_JQ = (
    '.jobs[] | select(.conclusion == "failure" or .conclusion == "timed_out")'
    " | {id, name, runner_name, steps: [.steps[]? | {conclusion}]} | @json"
)
SHORT_JQ = (
    f'.jobs[] | select(.name == "{SHORT_SET}" or (.name | startswith("short / ")))'
    " | {name, conclusion, runner_name} | @json"
)
NEVER_RAN = "skipped"
LANDED_JQ = "(.commits[] | {sha, message: .commit.message}), (.files[]? | {filename}) | @json"
SELECT_JQ = '.jobs[] | select(.name | endswith("/ select / execute_job")) | {id} | @json'
SELECTED = re.compile(r"\bfiles_\d+=(.*)")
SHA_JQ = ".[] | {sha} | @json"
TYPE_ERRORS = re.compile(r"##\[error\](\S+\.py) has \d+ type errors")
TASK = re.compile(r"\btask ([a-z][\w-]*\d[\w-]*|(?:t|doc)-[\w-]+)")
BARE_TASK = re.compile(r"(?<![\w/.-])(?:(?:t|doc|sl)(?:-[a-z0-9]+)+|t\d{3,})(?![\w/-])")
FILE = re.compile(r"(?<!\S)\S+?\.py\b")
REST = re.compile(r".*")
RAISED = re.compile(r"^E\s+(\w[\w.]*(?:Error|Exception|Exit|Interrupt): .*\S)", re.MULTILINE)
VAGUE = re.compile(r"(?:[\w.]+:?)?")
COMPARED = re.compile(r"(?:AssertionError: )?assert\b")
RUN_URL = re.compile(r"https://github\.com/[^/]+/[^/]+/actions/runs/(\d+)(?:[/?#].*)?")
STAMP = re.compile(r"^\S+Z ", re.MULTILINE)
SECTION = re.compile(
    r"^_+ (?:ERROR (?:at \w+ of|collecting) )?(\S[^\s\[]*)(?:\[[^\n]*)? _+\n(.*?)(?=^(?:_+ [^\n]* _+$|=+ |-+ Captured ))",
    re.MULTILINE | re.DOTALL,
)
CHECKOUT = re.compile(r"/[^\s'\"]*")
OUTAGES = (*promotion_watch.OUTAGE_SIGNS, "failed to do request")
OUTAGE_LINES = 15
REFRESH_MS = 120_000
LOGS_A_PASS = 4
PATHS_A_PASS = 10
GREENS_A_PASS = 4
NAMED = 10
SAID = 300
LOG_TRIES = 3
KEEP_S = 86_400
TEXT = "Dev push round {url} is red on errors it added: {causes}{landed} {repair}"
LANDED = " The landings looked at, cancelled rounds included, likeliest first: {tasks}."
REPAIR = (
    "Repair yours on dev now: no image and no full gate comes out until a round is green. Take the repair first, which "
    "also tells who holds it once somebody does: agentihooks swarm {slug} repair {url}"
)
HELD = "{holder} holds the repair of this round, so send it what you know and repair nothing beside it."
HOLDING = "You hold the repair of this round: no image and no full gate comes out until a round is green."
YOURS = "Your landing of {tasks} is one of the {count} that can have caused them."
UNNAMED = "commit {sha} that names no task"
GONE = "No live agent holds {tasks}, among the landings that can have caused them, so see that someone repairs them."
LOST_SIGN = "lost communication with the server"
LOST_TEXT = (
    "Runner lost: Dev push round {url} ended with jobs whose runner lost its connection to GitHub, {count} in all, so "
    "no landing is asked to repair them: {jobs}. {outcome}"
)
STARTED = "The failed jobs were started again, once, so nothing is needed from you."
OVERTAKEN = "A newer round tests these commits too, so nothing was started again."
LOST_AGAIN = "The round was started again before, so see why its machines go away; nothing starts it a third time."
REFUSED = "GitHub refused to start the failed jobs again, so start them by hand."
DROPPED_REFUSED = (
    "Dev push round {dropped} was dropped before its tests ran and {url} behind it is red. GitHub refused to start the "
    "dropped round again, so start it by hand, or its head gets no verdict and no gate."
)

REPO, _, SCHEDULED_REPO = panic.REPOS
SCHEDULED_RUNS = tuple(
    (repo, f"repos/{repo}/actions/runs?event={event}&created=%3E%3D{{since}}&per_page=100")
    for repo, event in (
        (SCHEDULED_REPO, "schedule"),
        (SCHEDULED_REPO, "workflow_dispatch&branch=dev"),
        (REPO, "schedule"),
    )
)
SCHEDULED_JQ = ".workflow_runs[] | {id, name, event, actor: .actor.login, conclusion, html_url} | @json"
SCHEDULE_BOT = "github-actions[bot]"
FAILED = ("failure", "timed_out", "startup_failure")
SCHEDULED_REFRESH_MS = 600_000
SCHEDULED_AGE = timedelta(days=2)
SCHEDULED_TEXT = (
    "The scheduled workflow {name} of {repo} failed: {url}. No landing caused this run, so see that someone reads its "
    "log and repairs it."
)


def key(slug: str, part: str) -> str:
    return ":".join((PREFIX, slug, "dev-push", part))


def errors_of(name: str, log: str) -> set[str]:
    """The type errors by file and the failed tests a job's log names, else the job itself; an outage names nothing."""
    tests = {test.split("[")[0] for test in promotion_watch.FAILED_TEST.findall(log)}
    named = {f"type errors in {path}" for path in TYPE_ERRORS.findall(log)} | tests
    end = "\n".join(log.partition("##[error]")[0].splitlines()[-OUTAGE_LINES:])
    if named or any(sign in end for sign in OUTAGES):
        return named
    return {f"the job {name}"}


def _api(repo: str, run: Callable[..., Any], *args: str) -> str:
    reads = cast(Any, github_reads)
    return reads.rest(
        CALLER, ["api", *args], run, **reads.location(repo), capture_output=True, text=True, check=True, timeout=60
    ).stdout


def _read(repo: str, endpoint: str, jq: str, run: Callable[..., Any], pages: tuple[str, ...] = ()) -> list[Any]:
    return [json.loads(line) for line in _api(repo, run, endpoint, *pages, "--jq", jq).splitlines() if line]


def _failure_text(error: str, sections: list[tuple[str, str]]) -> str:
    """What the pytest report says of a failed test, which heads its section with the test's name, without the file
    and the group a test runs in."""
    title = ".".join(error.split("@")[0].split("::")[1:]) or error
    return "".join(body for name, body in sections if name == title)


def _said(log: str) -> dict[str, str]:
    """The error text the summary line of each failed test ends with."""
    said: dict[str, str] = {}
    for found in promotion_watch.FAILED_TEST.finditer(log):
        rest = REST.match(log, found.end()) if found[0].endswith(" - ") else None
        if rest:
            said.setdefault(found[1].split("[")[0], rest[0].strip()[:SAID])
    return said


def _error_text(report: str) -> str:
    """The error text of a failed test, whose report starts with its summary text: the last exception of the report
    when that line says nothing, and empty when neither says a thing."""
    said = report.partition("\n")[0].strip()
    if not VAGUE.fullmatch(said):
        return said
    raised = RAISED.findall(report)
    return raised[-1][:SAID] if raised else ""


def _cause(error: str, report: str) -> str:
    """What failed tests of one cause share: their error text, which counts for one test file only when it compares
    values and gives no reason; an error without a text stands for itself."""
    said = _error_text(report)
    return f"{error.split('::')[0]} {said}" if COMPARED.match(said) else said or error


def _job_errors(redis: Any, slug: str, repo: str, job: dict[str, Any], run: Callable[..., Any]) -> dict[str, str]:
    """The errors a job's log names, each with its summary text and, below it, its failure text."""
    try:
        log = _api(repo, run, f"repos/{{owner}}/{{repo}}/actions/jobs/{job['id']}/logs", "--allow-escape-sequences")
    except dev_red.READ_ERRORS:
        tries = key(slug, f"tries:{job['id']}")
        count = redis.incr(tries)
        redis.expire(tries, KEEP_S)
        if count < LOG_TRIES:
            raise
        log = ""
    sections, said = SECTION.findall(STAMP.sub("", log)), _said(log)
    return {
        error: f"{said.get(error, '')}\n{_failure_text(error, sections)}" for error in errors_of(_job_name(job), log)
    }


def _job_name(job: dict[str, Any]) -> str:
    return job["name"].split(" / execute")[0]


def _landings(repo: str, before: str, head: str, run: Callable[..., Any]) -> tuple[dict[str, set[str]], list[str]]:
    """The tasks each commit since a base names, by commit, and the files changed since; a commit that names no task
    counts under its own name as a landing no agent holds."""
    asked = f"repos/{{owner}}/{{repo}}/compare/{before}...{head}?per_page=100"
    found = _read(repo, asked, LANDED_JQ, run, ("--paginate",))
    tasks = {
        row["sha"]: _tasks_of(row["message"]) or {UNNAMED.format(sha=row["sha"][:10])} for row in found if "sha" in row
    }
    return tasks, [row["filename"] for row in found if "filename" in row]


def _checkout(match: re.Match[str]) -> str:
    parts = match[0].split("/")
    for index in range(len(parts) - 3, 1, -1):
        if parts[index] and parts[index] == parts[index + 1]:
            return "/".join(parts[index + 2 :])
    return match[0]


def _tasks_of(message: str) -> set[str]:
    """The tasks a commit message names behind the word task, else every task id in it."""
    return set(TASK.findall(message) or BARE_TASK.findall(message))


def _named(text: str, files: Iterable[str]) -> list[str]:
    """The files among the given ones that a failure text names, by path or, for a module, by dotted name."""
    text = CHECKOUT.sub(_checkout, text)
    known = [path for path in files if "/" in path or not path.endswith(".py")]
    return [path for path in known if re.search(rf"(?<![\w./-])(?:{_names(path)})(?!\w)", text)]


def _names(path: str) -> str:
    dotted = f"|{re.escape(path[:-3].replace('/', '.'))}" if path.endswith(".py") else ""
    return re.escape(path) + dotted


def _pointed(
    repo: str, head: str, errors: dict[str, list[str]], landings: dict[str, set[str]], run: Callable[..., Any]
) -> dict[str, set[str]]:
    """The tasks each error, given with the files its text names, points at: those that changed its own file or such a
    file. The errors whose own file no landing changed are looked up first, before the reads of a pass are used up."""
    changed: dict[str, set[str]] = {}

    def landed(paths: list[str]) -> set[str]:
        for path in paths:
            if path not in changed:
                if len(changed) == PATHS_A_PASS:
                    return set()
                asked = f"repos/{{owner}}/{{repo}}/commits?sha={head}&path={path}&per_page=30"
                commits = _read(repo, asked, SHA_JQ, run)
                changed[path] = {task for commit in commits for task in landings.get(commit["sha"], ())}
        return {task for path in paths for task in changed[path]}

    own = {error: landed(FILE.findall(error.removeprefix("type errors in "))[:1]) for error in errors}
    return {error: own[error] | landed(errors[error]) for error in sorted(errors, key=lambda error: bool(own[error]))}


def _shared(found: dict[str, str], named: dict[str, list[str]]) -> dict[str, list[str]]:
    """The files that every report of a cause names, by cause, for a cause with failed tests in several files. A report
    that names no file is left out of the count."""
    causes: dict[str, list[str]] = {}
    for error, report in found.items():
        causes.setdefault(_cause(error, report), []).append(error)
    shared: dict[str, list[str]] = {}
    for cause, errors in causes.items():
        lists = [named[error] for error in errors if named[error]]
        if lists and len({error.split("::")[0] for error in errors}) > 1:
            shared[cause] = [path for path in lists[0] if all(path in names for names in lists)]
    return shared


def _ran(repo: str, green: dict[str, Any], tests: set[str], run: Callable[..., Any]) -> set[str]:
    """The test files a green round ran, as its selection log lists them; every one when that log cannot be read."""
    jobs = f"repos/{{owner}}/{{repo}}/actions/runs/{green['id']}/jobs?per_page=100"
    try:
        logs = [
            _api(repo, run, f"repos/{{owner}}/{{repo}}/actions/jobs/{job['id']}/logs", "--allow-escape-sequences")
            for job in _read(repo, jobs, SELECT_JQ, run, ("--paginate",))
        ]
    except dev_red.READ_ERRORS:
        return tests
    listed = {unit.split("::")[0] for log in logs for units in SELECTED.findall(log) for unit in units.split()}
    return tests & listed if logs else tests


def _proven(
    repo: str, greens: list[dict[str, Any]], errors: Iterable[str], run: Callable[..., Any]
) -> dict[str, list[str]]:
    """The failed tests by the head of the newest green round that ran their file, else of the last one looked at."""
    files = {error: error.split("::")[0] for error in errors}
    proven: dict[str, str] = {}
    head: str = ""
    for green in greens[:GREENS_A_PASS]:
        unproven: set[str] = {file for file in files.values() if file not in proven}
        if not unproven:
            break
        head = str(green["head_sha"])
        proven.update(dict.fromkeys(_ran(repo, green, unproven, run), head))
    starts: dict[str, list[str]] = {}
    for error, file in files.items():
        starts.setdefault(proven.get(file, head), []).append(error)
    return starts


def _since(
    repo: str, base: str, head: str, found: dict[str, str], run: Callable[..., Any]
) -> tuple[dict[str, set[str]], set[str]]:
    """The tasks each error, given with its failure text, points at among the landings since a base, and every task
    landed since. The errors of one cause point at the landings of the files all of them name, where there are any."""
    landings, files = _landings(repo, base, head, run)
    named = {error: _named(text, files) for error, text in found.items()}
    shared = _pointed(repo, head, _shared(found, named), landings, run)
    pointed = {error: shared.get(_cause(error, text), set[str]()) for error, text in found.items()}
    alone = {error: named[error] for error, tasks in pointed.items() if not tasks}
    pointed |= _pointed(repo, head, alone, landings, run)
    return pointed, {task for tasks in landings.values() for task in tasks}


def _blame(
    repo: str, last: dict[str, Any], earlier: list[dict[str, Any]], found: dict[str, str], run: Callable[..., Any]
) -> tuple[dict[str, set[str]], list[str]]:
    """The tasks that can have caused each error of a round, given with its failure text, and every task landed since
    the last green round, those an error points at first. A failed test that points at no landing since then is looked
    for since the last green round that ran it."""
    head = last["head_sha"]
    greens = [before for before in earlier if before["conclusion"] == "success"]
    start = (greens or earlier[-1:] or [{"head_sha": f"{head}^"}])[0]["head_sha"]
    pointed, landed = _since(repo, start, head, found, run)
    suspects = {error: tasks or landed for error, tasks in pointed.items()}
    everyone = set(landed)
    lost = [error for error, tasks in pointed.items() if not tasks and "::" in error]
    for base, errors in _proven(repo, greens, lost, run).items():
        if base not in ("", start):
            again, older = _since(repo, base, head, {error: found[error] for error in errors}, run)
            suspects.update({error: tasks or older for error, tasks in again.items()})
            pointed.update(again)
            everyone.update(older)
    likely = {task for tasks in pointed.values() for task in tasks}
    return suspects, [*sorted(likely), *sorted(everyone - likely)]


def _list(names: list[str]) -> str:
    more = f" and {len(names) - NAMED} more" if len(names) > NAMED else ""
    return ", ".join(names[:NAMED]) + more


def _causes(errors: Iterable[str], reports: dict[str, str]) -> str:
    """The errors by error text, the text with the most failed tests first, each text shown once."""
    texts: dict[str, list[str]] = {}
    for error in sorted(errors):
        texts.setdefault(_error_text(reports.get(error, "")), []).append(error)
    lines = texts.pop("", [])
    for said, names in sorted(texts.items(), key=lambda row: len(row[1])):
        count = f"{len(names)} failed tests" if len(names) > 1 else "a failed test"
        lines.insert(0, f'{count} with the error text "{said}": {_list(names)}')
    return _list(lines)


def _tell(
    mail: Any,
    doc: dict[str, Any],
    last: dict[str, Any],
    suspects: dict[str, set[str]],
    landed: Iterable[str] = (),
    reports: dict[str, str] | None = None,
    holder: str = "",
) -> list[str]:
    """Send each receiver one notice with all its errors, by the landings of it that can have caused them."""
    rows = {task["id"]: task for task in doc.get("tasks", [])}
    told: dict[str, dict[tuple[frozenset[str], int], set[str]]] = {}
    for error, tasks in suspects.items():
        holders = {task: mail.seats.get(rows.get(task, {}).get("claimed_by")) for task in tasks}
        for address in {seat for seat in holders.values() if seat}:
            mine = frozenset(task for task, seat in holders.items() if seat == address)
            told.setdefault(address, {}).setdefault((mine, len(tasks)), set()).add(error)
        gone = frozenset(task for task, seat in holders.items() if not seat)
        if gone or not tasks:
            told.setdefault(mail.master, {}).setdefault((gone, 0), set()).add(error)
    since = LANDED.format(tasks=", ".join(landed)) if landed else ""
    actions: list[str] = []
    for address, groups in told.items():
        parts: list[str] = []
        for (tasks, count), errors in groups.items():
            names = _list(sorted(tasks)) or "a task"
            why = YOURS.format(tasks=names, count=count) if count else GONE.format(tasks=names)
            parts.append(f"{_causes(errors, reports or {})}. {why}")
        repair = _repair_line(mail, address, holder, last["html_url"])
        text = TEXT.format(url=last["html_url"], causes=" Also: ".join(parts), landed=since, repair=repair)
        listed = sorted({error for errors in groups.values() for error in errors})
        digest = sha256("\n".join(listed).encode()).hexdigest()[:16]
        actions += mail.send(f"dev-push-{last['id']}-{address}-{digest}", address, text)
    return actions


def _repair_line(mail: Any, address: str, holder: str, url: str) -> str:
    """Who repairs the round: the live agent that took it, else the receiver, who is asked to take it."""
    if holder not in mail.seats:
        return REPAIR.format(slug=mail.slug, url=url)
    return HOLDING if mail.seats[holder] == address else HELD.format(holder=holder)


def repair_command(store: RedisStore, args: argparse.Namespace) -> None:
    """agentihooks swarm SLUG repair RUN_URL: take the repair of a red Dev push round, or print the live agent that
    holds it already."""
    from scripts.swarm import cli

    found = RUN_URL.fullmatch(args.url)
    if found is None:
        raise SwarmError(f"{args.url} is no link of a GitHub Actions run")
    me: str = cli._me(store, args).name  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    live = {agent.name for agent in store.agents(args.slug) if agent.state != "finished"}
    held = key(args.slug, f"repair:{found[1]}")

    def body(commands: Commands) -> str:
        holder = commands.get(held)
        if holder in live:
            return str(holder)
        commands.set(held, me, ex=KEEP_S)
        return me

    holder = step(store.redis, body, (held,))
    print(json.dumps({"round": args.url, "holder": holder, "yours": holder == me}))


def _lost(repo: str, job: dict[str, Any], run: Callable[..., Any]) -> bool:
    """Whether a failed job ended because its runner was lost: no step failed and GitHub's note on the job, which its
    log does not hold, says so."""
    steps: list[dict[str, Any]] = job.get("steps") or []
    if any(step["conclusion"] in FAILED for step in steps):
        return False
    noted = f"repos/{{owner}}/{{repo}}/check-runs/{job['id']}/annotations"
    return any(LOST_SIGN in note["message"] for note in _read(repo, noted, promotion_watch.ANNOTATIONS_JQ, run))


def _start_again(redis: Any, slug: str, repo: str, last: dict[str, Any], run: Callable[..., Any]) -> str:
    """Start the failed jobs of a round again, once and only behind no newer round, and say what came of it."""
    if last["run_attempt"] > 1:
        return LOST_AGAIN
    if any(row["id"] > last["id"] and row["conclusion"] != "cancelled" for row in _read(repo, RUNS, NEWER_JQ, run)):
        return OVERTAKEN
    started = key(slug, f"started:{last['id']}")
    if not redis.exists(started):
        try:
            _api(repo, run, f"repos/{{owner}}/{{repo}}/actions/runs/{last['id']}/rerun-failed-jobs", "-X", "POST")
        except dev_red.READ_ERRORS as exc:
            error = getattr(exc, "stderr", None) or str(exc)
            print(f"dev push watch could not start round {last['id']} again: {error}", file=sys.stderr)
            return REFUSED
        redis.set(started, 1, ex=KEEP_S)
    return STARTED


def _start_dropped(
    store: RedisStore, slug: str, repo: str, listed: list[dict[str, Any]], run: Callable[..., Any]
) -> list[str]:
    """Start the newest round dropped behind the newest red one again, once for a red round, so its head gets its
    verdict.

    None starts while a round is unfinished, because it would push out the one that waits. None starts when a green
    round is newer than the dropped one, or when the red round before shares an error with the red one, because the
    dropped head holds that error too."""
    redis = store.redis
    rounds = sorted(listed, key=lambda found: found["id"], reverse=True)
    last = next((found for found in rounds if found["conclusion"] != "cancelled"), None)
    if last is None or last["conclusion"] != "failure" or any(found["status"] != "completed" for found in rounds):
        return []
    marked = key(slug, f"dropped:{last['id']}")
    if int(redis.get(key(slug, "done")) or 0) < last["id"] or redis.exists(marked):
        return []
    behind = [found for found in rounds if found["id"] < last["id"]]
    since = list(takewhile(lambda found: found["conclusion"] != "success", behind))
    dropped = next((found for found in since if found["conclusion"] == "cancelled"), None)
    held: set[str] = redis.smembers(key(slug, f"errors:{last['id']}"))
    if dropped is None or dropped["run_attempt"] > 1 or not held:
        return []
    before = [found["id"] for found in since if found["id"] < dropped["id"] and found["conclusion"] == "failure"]
    shared = bool(before) and bool(held & redis.smembers(key(slug, f"errors:{before[0]}")))
    starts = not shared and _short_set_failed(repo, last["id"], run) and _never_ran(repo, dropped["id"], run)
    redis.set(marked, dropped["id"], ex=KEEP_S)
    if not starts:
        return []
    try:
        _api(repo, run, f"repos/{{owner}}/{{repo}}/actions/runs/{dropped['id']}/rerun", "-X", "POST")
    except dev_red.READ_ERRORS as exc:
        error = getattr(exc, "stderr", None) or str(exc)
        print(f"dev push watch could not start round {dropped['id']} again: {error}", file=sys.stderr)
        text = DROPPED_REFUSED.format(dropped=dropped["html_url"], url=last["html_url"])
        return _tell_slave(store, slug, f"dev-push-dropped-{last['id']}", text)
    return [f"started the dropped dev push round {dropped['html_url']} again behind the red {last['html_url']}"]


def _short_jobs(repo: str, run_id: int, run: Callable[..., Any]) -> list[dict[str, Any]]:
    jobs = f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/jobs?per_page=100"
    return _read(repo, jobs, SHORT_JQ, run, ("--paginate",))


def _short_set_failed(repo: str, run_id: int, run: Callable[..., Any]) -> bool:
    return any(job["name"] == SHORT_SET and job["conclusion"] == "failure" for job in _short_jobs(repo, run_id, run))


def _never_ran(repo: str, run_id: int, run: Callable[..., Any]) -> bool:
    """Whether a cancelled round was dropped while it waited: one cancelled by hand has a short job with a runner."""
    jobs = _short_jobs(repo, run_id, run)
    skipped = any(job["name"] == SHORT_SET and job["conclusion"] == NEVER_RAN for job in jobs)
    return skipped and not any(job["runner_name"] for job in jobs)


def _tell_slave(store: RedisStore, slug: str, mark: str, text: str) -> list[str]:
    """Tell the slave seat of the front door master a text once for its mark."""
    from scripts.swarm_v2 import slave_seats

    mail = cast(Any, Mail)(InboxStore(store.redis), store, slug)
    return mail.send(mark, slave_seats.slave_seat_address(slug, mail.master) or mail.master, text)


def _tell_lost(store: RedisStore, slug: str, last: dict[str, Any], lost: set[str], outcome: str) -> list[str]:
    """Tell the slave seat of the front door master once of the jobs an attempt of a round lost with their runner."""
    text = LOST_TEXT.format(count=len(lost), url=last["html_url"], jobs=_list(sorted(lost)), outcome=outcome)
    return _tell_slave(store, slug, f"dev-push-lost-{last['id']}-{last['run_attempt']}", text)


def _new(found: dict[str, str], held: set[str]) -> dict[str, str]:
    """The errors, given with their failure texts, that are held neither by name nor by cause."""
    return {error: found[error] for error in sorted(found) if held.isdisjoint((error, _cause(error, found[error])))}


def _round(
    slug: str, store: RedisStore, doc: dict[str, Any], repo: str, last: dict[str, Any], earlier: list[Any], run: Any
) -> tuple[list[str], bool]:
    """Tell the new errors of a round, given the rounds before it from the newest, and say whether the round is
    finished with every failed job read. A cancelled round with no failed job is not finished: it can start again."""
    redis = store.redis
    read, errors = key(slug, f"read:{last['id']}"), key(slug, f"errors:{last['id']}")
    gone = key(slug, f"lost:{last['id']}:{last['run_attempt']}")
    listed = f"repos/{{owner}}/{{repo}}/actions/runs/{last['id']}/jobs?per_page=100"
    failed = [job for job in _read(repo, listed, FAILED_JQ, run, ("--paginate",)) if job["name"] != SHORT_SET]
    done: set[str] = redis.smembers(read)
    unread = [job for job in failed if str(job["id"]) not in done]
    now = unread[:LOGS_A_PASS]
    found: dict[str, str] = {}
    for job in now:
        if _lost(repo, job, run):
            redis.sadd(gone, f"{_job_name(job)} on {job['runner_name']}")
            redis.expire(gone, KEEP_S)
        else:
            found |= _job_errors(redis, slug, repo, job, run)
    new = _new(found, redis.smembers(key(slug, "open")) | redis.smembers(errors))
    actions: list[str] = []
    if new:
        suspects, landed = _blame(repo, last, earlier, new, run)
        mail = cast(Any, Mail)(InboxStore(store.redis), store, slug)
        actions = _tell(mail, doc, last, suspects, landed, new, redis.get(key(slug, f"repair:{last['id']}")) or "")
    if now:
        redis.sadd(read, *(str(job["id"]) for job in now))
        redis.expire(read, KEEP_S)
    if found:
        redis.sadd(errors, *found, *(_cause(error, report) for error, report in found.items()))
        redis.expire(errors, KEEP_S)
    cancelled = last["conclusion"] == "cancelled"
    if last["status"] != "completed" or len(unread) > len(now) or (cancelled and not failed):
        return actions, False
    held: set[str] = redis.smembers(errors)
    lost: set[str] = redis.smembers(gone)
    if not lost and not cancelled:
        redis.delete(key(slug, "open"))
    if held:
        redis.sadd(key(slug, "open"), *held)
        redis.expire(key(slug, "open"), KEEP_S)
    if lost:
        outcome = _start_again(redis, slug, repo, last, run)
        actions += _tell_lost(store, slug, last, lost, outcome)
        if outcome == STARTED:
            return actions, False
    redis.set(key(slug, "done"), last["id"])
    return actions, True


def _followed(listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rounds to read, oldest first: those that run or ended with a verdict, and the newest one though cancelled."""
    rounds = sorted(listed, key=lambda found: found["id"])
    return [
        found
        for found in rounds
        if found["status"] == "in_progress"
        or found["conclusion"] in ("success", "failure")
        or (found["conclusion"] == "cancelled" and found is rounds[-1])
    ]


def _refresh(slug: str, config: SwarmConfig, store: RedisStore, doc: dict[str, Any], run: Any) -> list[str]:
    actions: list[str] = []
    try:
        repo = cast(Any, release_wait).named_repository(config)
        listed = _read(repo, RUNS, RUNS_JQ, run)
        rounds = _followed(listed)
        done = int(store.redis.get(key(slug, "done")) or 0)
        for at, last in enumerate(rounds):
            if last["id"] <= done or (not done and at < len(rounds) - 1):
                continue
            told, finished = _round(slug, store, doc, repo, last, rounds[:at][::-1], run)
            actions += told
            if not finished:
                break
        actions += _start_dropped(store, slug, repo, listed, run)
    except dev_red.READ_ERRORS as exc:
        error = getattr(exc, "stderr", None) or str(exc)
        print(f"dev push watch skipped, reading Dev push runs failed: {error}", file=sys.stderr)
    return actions


def _scheduled(slug: str, config: SwarmConfig, store: RedisStore, now_ms: int, run: Any) -> list[str]:
    """Tell the master once of each failed run a schedule started, itself or by dispatching the workflow on dev."""
    redis, checked = store.redis, key(slug, "scheduled-checked")
    if cast(Any, release_wait).repository(config).lower() != REPO:
        return []
    if now_ms - int(redis.get(checked) or 0) < SCHEDULED_REFRESH_MS:
        return []
    redis.set(checked, now_ms)
    since = (datetime.fromtimestamp(now_ms / 1000, UTC) - SCHEDULED_AGE).date()
    try:
        runs = [
            (repo, row)
            for repo, path in SCHEDULED_RUNS
            for row in _read(REPO, path.format(since=since), SCHEDULED_JQ, run)
        ]
    except dev_red.READ_ERRORS as exc:
        error = getattr(exc, "stderr", None) or str(exc)
        print(f"scheduled run watch skipped, reading {SCHEDULED_REPO} or {REPO} failed: {error}", file=sys.stderr)
        return []
    mail = cast(Any, Mail)(InboxStore(redis), store, slug)
    return [
        action
        for repo, row in runs
        if row["conclusion"] in FAILED and (row["event"] == "schedule" or row["actor"] == SCHEDULE_BOT)
        for action in mail.send(
            f"scheduled-run-{row['id']}",
            mail.master,
            SCHEDULED_TEXT.format(name=row["name"], repo=repo, url=row["html_url"]),
        )
    ]


def refresh(
    slug: str,
    config: SwarmConfig,
    store: RedisStore,
    doc: dict[str, Any],
    now_ms: int,
    run: Callable[..., Any] = subprocess.run,
) -> list[str]:
    redis = store.redis
    if naming.PROOF_RE.fullmatch(slug) or now_ms - int(redis.get(key(slug, "checked")) or 0) < REFRESH_MS:
        return []
    with promotion_owner.intake(slug, config.repo, store) as owner:
        if owner != slug:
            return []
        redis.set(key(slug, "checked"), now_ms)
        return _refresh(slug, config, store, doc, run) + _scheduled(slug, config, store, now_ms, run)
