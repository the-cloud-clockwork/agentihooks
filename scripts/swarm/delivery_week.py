"""Weekly delivery numbers of the agentihooks repository, computed by code from GitHub and kept in Redis.

A week runs Monday 00:00 UTC to the next Monday. Its report counts the landings on dev in it and in the two weeks
before, one per push that adds a changelog note, the pull requests merged into dev, the median hours each stayed open,
and the median number of distinct Tests pull_request run ids per merged pull request, across every head from creation
to merge, failures and cancellations included, reruns shown apart as attempts, merge queue and push runs left out. A
week with a failed or capped read is incomplete and never counts toward recovery.
"""

import argparse
import json
import statistics
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import compress
from pathlib import Path
from typing import Any

from scripts import owned_launches
from scripts.ci_gate_dispatch import SHORT_RUN
from scripts.swarm import merge_path
from scripts.swarm.store import ROOT, SwarmError

FLOOR = 300
CONVENTION = (
    "runs per merged pull request count distinct Tests pull_request run ids on any head of the pull request created "
    "from its creation to its merge, failures and cancellations included; reruns are attempts, shown apart; merge "
    "queue and push runs are excluded"
)
LANDING_RULE = (
    "a landing is one push to dev, a merge included, that adds a changelog note, however many commits it carries; a "
    "push that adds none, such as the repair of an earlier landing, is not counted"
)
LANDED = ("push", "pr_merge", "merge_queue_merge")
NOTES = "changelog.d/"
PUSHES = ".[] | {activity_type, timestamp, before, after} | @json"
NEW_NOTES = f'[.files[]? | select(.status == "added" and (.filename | startswith("{NOTES}")))] | length'
RED = ("failure", "timed_out", "startup_failure")
GREEN = "success"
RUN_HEADS = "{total: .total_count, heads: [.workflow_runs[].head_sha]} | @json"
PERIODS = (("month", timedelta(days=30)), ("quarter", timedelta(days=90)), ("year", timedelta(days=365)))
SHOWN_WEEKS = 3
READERS = 4
KEY = f"{ROOT}:delivery-week"
LATEST = f"{KEY}:latest"
LOCK = f"{KEY}:lock"
LOCK_S = 900
STARTED = f"{KEY}:started"
START_EVERY_S = 3600
WEEK = timedelta(days=7)
SEARCH_CAP = 1000
MIN_SPLIT = timedelta(hours=1)
CAPPED = "shorten the window"
LINKS = 100
PULLS = (
    "query($q: String!, $endCursor: String) { search(query: $q, type: ISSUE, first: 50, after: $endCursor) {"
    " issueCount pageInfo { hasNextPage endCursor } nodes { ... on PullRequest { number url createdAt mergedAt"
    f" commits(first: {LINKS}) {{ totalCount nodes {{ commit {{ oid }} }} }}"
    f" timelineItems(first: {LINKS}, itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT]) {{ totalCount: filteredCount nodes {{"
    " ... on HeadRefForcePushedEvent { beforeCommit { oid } afterCommit { oid } } } } } } } }"
)
Runner = Callable[..., Any]
READS: Any = merge_path


def _seconds(stamp: str) -> float:
    return datetime.fromisoformat(stamp).timestamp()


def _stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _within(stamp: str | None, since: float, until: float) -> bool:
    return stamp is not None and since <= _seconds(stamp) < until


def _promotion(run: dict[str, Any]) -> bool:
    return run["event"] == "pull_request" and (
        run["head_branch"] == "dev" or run["head_branch"].startswith("promotion/")
    )


def week_start(at: datetime) -> datetime:
    """Monday 00:00 UTC of the week holding the moment."""
    day = at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=day.weekday())


def _name(week: datetime) -> str:
    return week.strftime("%Y-%m-%d")


def shown_weeks(week: datetime) -> list[datetime]:
    """The week and those before it that its report shows, oldest first."""
    return [week - WEEK * back for back in reversed(range(SHOWN_WEEKS))]


def last_complete_week(now: datetime) -> datetime:
    """The Monday that opened the last week to have ended."""
    return week_start(now) - WEEK


def heads(pull: dict[str, Any]) -> set[str]:
    """Every commit the pull request's head pointed at: its commits and both ends of each force push."""
    nodes: list[dict[str, Any]] = [node for node in pull["commits"]["nodes"] if node]
    found: set[str] = {node["commit"]["oid"] for node in nodes if node.get("commit")}
    events: list[dict[str, Any]] = [event for event in pull["timelineItems"]["nodes"] if event]
    for event in events:
        for end in ("beforeCommit", "afterCommit"):
            commit: dict[str, Any] = event.get(end) or {}
            if commit.get("oid"):
                found.add(commit["oid"])
    return found


def capped(pull: dict[str, Any]) -> bool:
    """Whether the read of the pull request's heads stopped at its page limit, so some runs may be unlinked."""
    return pull["commits"]["totalCount"] > LINKS or pull["timelineItems"]["totalCount"] > LINKS


def pull_runs(pull: dict[str, Any], runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The distinct pull_request Tests runs on the pull request's heads created from its creation to its merge."""
    shas = heads(pull)
    opened, merged = _seconds(pull["createdAt"]), _seconds(pull["mergedAt"])
    chosen: dict[int, dict[str, Any]] = {}
    for run in runs:
        if run.get("event") != "pull_request" or _promotion(run) or run["head_sha"] not in shas:
            continue
        if opened <= _seconds(run["created_at"]) <= merged:
            chosen[run["id"]] = run
    return list(chosen.values())


def numbers(pulls: list[dict[str, Any]], runs: list[dict[str, Any]], since: float, until: float) -> dict[str, Any]:
    """Merged count, median hours open and median runs and attempts per merge of the pull requests merged in the
    window, with the pull requests whose heads could not all be read."""
    merged = {pull["url"]: pull for pull in pulls if _within(pull.get("mergedAt"), since, until)}
    hours = [(_seconds(pull["mergedAt"]) - _seconds(pull["createdAt"])) / 3600 for pull in merged.values()]
    linked = {url: pull_runs(pull, runs) for url, pull in merged.items()}
    counts = [len(found) for found in linked.values()]
    attempts = [sum(int(run.get("run_attempt") or 1) for run in found) for found in linked.values()]
    return {
        "merged": len(merged),
        "median_hours_open": round(statistics.median(hours), 1) if hours else None,
        "median_runs_per_merge": statistics.median(counts) if counts else None,
        "median_attempts_per_merge": statistics.median(attempts) if attempts else None,
        "zero_run_pulls": counts.count(0),
        "unlinked_pulls": sorted(url for url, pull in merged.items() if capped(pull)),
    }


def compute(
    pulls: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    week: datetime,
    complete: bool = True,
    landed: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The week's report from its merged pull requests, every pull_request Tests run that could belong to them and the
    landings of the shown weeks."""
    found = numbers(pulls, runs, week.timestamp(), (week + WEEK).timestamp())
    weeks = landed or {}
    return {
        "week": _name(week),
        "until": _name(week + WEEK),
        "landings": weeks.get(_name(week)),
        "landing_weeks": weeks,
        "landing_rule": LANDING_RULE,
        **found,
        "complete": complete and not found["unlinked_pulls"],
        "convention": CONVENTION,
    }


def _merged_in(repo_dir: str, repo: str, since: datetime, until: datetime, run: Runner) -> list[dict[str, Any]]:
    """Pull requests merged into dev in [since, until), the window halved while the search caps its answer."""
    span = f"{_stamp(since.timestamp())}..{_stamp(until.timestamp() - 1)}"
    query = f"repo:{repo} is:pr is:merged base:dev merged:{span}"
    pages: list[dict[str, Any]] = READS._search(repo_dir, PULLS, {"q": query}, run, True)
    total: int = pages[0]["issueCount"]
    if total > SEARCH_CAP:
        if until - since <= MIN_SPLIT:
            raise SwarmError(f"{total} pull requests merged in {span}, more than one search can list")
        middle = since + (until - since) / 2
        return _merged_in(repo_dir, repo, since, middle, run) + _merged_in(repo_dir, repo, middle, until, run)
    pulls: list[dict[str, Any]] = [node for page in pages for node in page["nodes"] if node]
    if len(pulls) < total:
        raise SwarmError(f"listed {len(pulls)} of {total} pull requests merged in {span}")
    return pulls


def _runs_in(repo_dir: str, since: float, until: float, run: Runner) -> list[dict[str, Any]]:
    """Every pull_request Tests run created in [since, until), the window halved while a listing caps its answer."""
    try:
        listed: list[dict[str, Any]] = READS.read_runs(repo_dir, "pull_request", (since, until), run)
        return listed
    except SwarmError as exc:
        if CAPPED not in str(exc) or until - since <= MIN_SPLIT.total_seconds():
            raise
    middle = since + (until - since) / 2
    return _runs_in(repo_dir, since, middle, run) + _runs_in(repo_dir, middle, until, run)


def read_window(
    repo_dir: str, since: datetime, until: datetime, run: Runner
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """The repository, the pull requests merged in the window and every pull_request Tests run since the first of
    them opened, deduplicated by run id."""
    repo: str = READS._gh(["api", "repos/{owner}/{repo}", "--jq", ".full_name"], repo_dir, run).strip()
    pulls = _merged_in(repo_dir, repo, since, until, run)
    opened = min((_seconds(pull["createdAt"]) for pull in pulls), default=since.timestamp())
    runs = _runs_in(repo_dir, opened, until.timestamp(), run)
    return repo, pulls, list({found["id"]: found for found in runs}.values())


def _pushes_in(repo_dir: str, since: datetime, until: datetime, run: Runner) -> list[dict[str, Any]]:
    """Every push to dev in [since, until), merges included, from the repository's activity."""
    age = datetime.now(UTC) - since
    period = next((name for name, span in PERIODS if age < span), None)
    if not period:
        raise SwarmError("GitHub keeps no push of dev from more than a year ago")
    path = f"repos/{{owner}}/{{repo}}/activity?ref=refs/heads/dev&time_period={period}&per_page=100"
    out: str = READS._gh(["api", path, "--paginate", "--jq", PUSHES], repo_dir, run)
    listed: list[dict[str, Any]] = [json.loads(line) for line in out.splitlines() if line.strip()]
    return [
        push
        for push in listed
        if push["activity_type"] in LANDED and _within(push["timestamp"], since.timestamp(), until.timestamp())
    ]


def _adds_note(repo_dir: str, run: Runner, push: dict[str, Any]) -> bool:
    path = f"repos/{{owner}}/{{repo}}/compare/{push['before']}...{push['after']}"
    return int(READS._gh(["api", path, "--jq", NEW_NOTES], repo_dir, run)) > 0


def _landings(repo_dir: str, pushes: list[dict[str, Any]], run: Runner) -> list[dict[str, Any]]:
    """The pushes that are landings by LANDING_RULE; one whose files cannot be read fails the read."""
    with ThreadPoolExecutor(READERS) as readers:
        noted = list(readers.map(partial(_adds_note, repo_dir, run), pushes))
    return list(compress(pushes, noted))


def _week_of(push: dict[str, Any]) -> str:
    return _name(week_start(datetime.fromisoformat(push["timestamp"])))


def count_landings(repo_dir: str, weeks: list[datetime], run: Runner) -> dict[str, int]:
    """The landings of each week by LANDING_RULE; a push whose files cannot be read fails the count."""
    if not weeks:
        return {}
    wanted = {_name(week) for week in weeks}
    pushes = [push for push in _pushes_in(repo_dir, min(weeks), max(weeks) + WEEK, run) if _week_of(push) in wanted]
    counts = Counter(_week_of(push) for push in _landings(repo_dir, pushes, run))
    return {name: counts[name] for name in sorted(wanted)}


def _run_heads(repo_dir: str, conclusion: str, since: datetime, until: datetime, run: Runner) -> list[str]:
    """The head of every Dev push run created in [since, until) that ended with the conclusion, the window halved while
    a listing caps its answer."""
    span = f"{_stamp(since.timestamp())}..{_stamp(until.timestamp() - 1)}"
    path = (
        f"repos/{{owner}}/{{repo}}/actions/workflows/{SHORT_RUN}/runs?event=push&branch=dev&status={conclusion}"
        f"&created={span}&per_page=100"
    )
    out: str = READS._gh(["api", path, "--paginate", "--jq", RUN_HEADS], repo_dir, run)
    pages: list[dict[str, Any]] = [json.loads(line) for line in out.splitlines() if line.strip()]
    found: list[str] = [head for page in pages for head in page["heads"]]
    if pages and len(found) >= pages[0]["total"]:
        return found
    if not pages or until - since <= MIN_SPLIT:
        raise SwarmError(f"listed {len(found)} of the {conclusion} Dev push runs created in {span}")
    middle = since + (until - since) / 2
    return _run_heads(repo_dir, conclusion, since, middle, run) + _run_heads(repo_dir, conclusion, middle, until, run)


def red_per_landing(repo_dir: str, since: datetime, until: datetime, run: Runner = subprocess.run) -> float | None:
    """The red Dev push runs of the window per landing whose run was not cancelled, or None when the window holds no
    such landing or a read failed. A run can be red for any cause."""
    try:
        red = [head for conclusion in RED for head in _run_heads(repo_dir, conclusion, since, until, run)]
        finished = {*red, *_run_heads(repo_dir, GREEN, since, until, run)}
        pushes = [push for push in _pushes_in(repo_dir, since, until, run) if push["after"] in finished]
        landed = len(_landings(repo_dir, pushes, run))
    except (SwarmError, ValueError):
        return None
    return round(len(red) / landed, 3) if landed else None


def measure(repo_dir: str, since: datetime, until: datetime, run: Runner = subprocess.run) -> dict[str, Any] | None:
    """The window's numbers, or None when a read failed or some merged pull request's heads could not all be read."""
    try:
        _, pulls, runs = read_window(repo_dir, since, until, run)
    except SwarmError:
        return None
    found = numbers(pulls, runs, since.timestamp(), until.timestamp())
    return None if found["unlinked_pulls"] else found


def collect(
    repo_dir: str,
    week: datetime,
    run: Runner = subprocess.run,
    now: datetime | None = None,
    known: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Read the week from GitHub and compute its report; a failed read or a week not yet ended is incomplete. Landings
    of an earlier shown week already known are not read again."""
    ended = week + WEEK <= (now or datetime.now(UTC))
    shown = shown_weeks(week)
    kept = {_name(day): known[_name(day)] for day in shown[:-1] if known and _name(day) in known}
    try:
        repo, pulls, runs = read_window(repo_dir, week, week + WEEK, run)
        read_now = count_landings(repo_dir, [day for day in shown if _name(day) not in kept], run)
    except (SwarmError, ValueError) as exc:
        return {**compute([], [], week, complete=False), "merged": None, "error": str(exc)}
    landed = dict(sorted({**kept, **read_now}.items()))
    return {**compute(pulls, runs, week, complete=ended, landed=landed), "repo": repo}


def save(redis: Any, report: dict[str, Any]) -> None:
    """Keep the week's report and move the latest key to it unless a later week is already kept."""
    redis.set(f"{KEY}:{report['week']}", json.dumps(report))
    if report["week"] >= (redis.get(LATEST) or ""):
        redis.set(LATEST, report["week"])


def read(redis: Any, week: str | None = None) -> dict[str, Any] | None:
    """The kept report of the week, or of the latest week when none is named."""
    name = week or redis.get(LATEST)
    raw = redis.get(f"{KEY}:{name}") if name else None
    return json.loads(raw) if raw else None


def recovered(redis: Any) -> bool:
    """Whether the latest week is complete and holds more landings on dev than the floor."""
    report = read(redis)
    return bool(report and report.get("complete") and report.get("landings") and report["landings"] > FLOOR)


def _settled(kept: dict[str, Any] | None) -> bool:
    """Whether the kept report is complete and counts landings, which reports kept before the landing rule do not."""
    return bool(kept and kept.get("complete") and kept.get("landings") is not None)


def _known(redis: Any, week: datetime) -> dict[str, int]:
    """The landings that settled reports of the earlier shown weeks already counted."""
    found: dict[str, int] = {}
    for day in shown_weeks(week)[:-1]:
        kept = read(redis, _name(day))
        if kept and _settled(kept):
            found.update(kept["landing_weeks"])
    return found


def finalize(redis: Any, repo_dir: str, now: datetime, run: Runner = subprocess.run) -> dict[str, Any] | None:
    """Compute and keep the last ended week once it holds no complete report; None when nothing was due."""
    week = last_complete_week(now)
    if _settled(read(redis, _name(week))):
        return None
    if not redis.set(LOCK, now.isoformat(), nx=True, ex=LOCK_S):
        return None
    try:
        report = collect(repo_dir, week, run, now, _known(redis, week))
        save(redis, report)
        return report
    finally:
        redis.delete(LOCK)


def render(report: dict[str, Any] | None) -> str:
    """One line for a person: the week, its landings with their rule and last weeks, its pull request numbers and
    whether it is complete."""
    if report is None:
        return "no weekly delivery report is kept yet"
    state = "complete" if report.get("complete") else "incomplete"
    weeks: dict[str, int] = report.get("landing_weeks") or {}
    counted = ", ".join(f"{week} {count}" for week, count in sorted(weeks.items())) or "none counted"
    return (
        f"week {report['week']}: {report.get('landings') or 'no counted'} landings on dev, more than {FLOOR} lift the feature hold; "
        f"last weeks: {counted}; {LANDING_RULE}; {report['merged']} merged pull requests, median "
        f"{report['median_hours_open']} hours open, median {report['median_runs_per_merge']} Tests runs per merge "
        f"(aim 1), median {report['median_attempts_per_merge']} attempts; {state}"
    )


def due(redis: Any, now: datetime) -> bool:
    """Whether the last ended week still lacks a complete report and no computation holds the lock."""
    return not _settled(read(redis, _name(last_complete_week(now)))) and not redis.exists(LOCK)


def start(redis: Any, now: datetime, spawn: Callable[[], None] | None = None, repo: str = "") -> bool:
    """Start the detached weekly computation when it is due, at most once per start window."""
    if not due(redis, now) or not redis.set(STARTED, now.isoformat(), nx=True, ex=START_EVERY_S):
        return False
    (spawn or (lambda: _spawn(repo)))()
    return True


def _spawn(repo: str) -> None:
    log = Path.home() / ".agentihooks" / "logs" / "delivery-week.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as errors:
        owned_launches.job(
            lambda: subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "scripts.swarm.delivery_week",
                    "finalize",
                    *(["--repo-dir", repo] if repo else []),
                ],
                stdin=subprocess.DEVNULL,
                stdout=errors,
                stderr=errors,
                start_new_session=True,
                cwd=str(Path(__file__).resolve().parents[2]),
            )
        )


def main(argv: list[str] | None = None) -> int:
    """Show the kept report, compute a named week and keep it, or finalize the last ended week when due."""
    from scripts.swarm import store as stores

    parser = argparse.ArgumentParser(prog="delivery_week")
    parser.add_argument("action", choices=("show", "compute", "finalize"))
    parser.add_argument("--week", help="the Monday that opens the week, YYYY-MM-DD")
    parser.add_argument("--repo-dir", default=str(Path(__file__).resolve().parents[2]))
    args = parser.parse_args(argv)
    module: Any = stores
    store: Any = module.connect()
    redis = store.redis
    if args.action == "compute":
        start_at = datetime.strptime(args.week, "%Y-%m-%d").replace(tzinfo=UTC) if args.week else None
        report = collect(args.repo_dir, week_start(start_at) if start_at else last_complete_week(datetime.now(UTC)))
        save(redis, report)
    elif args.action == "finalize":
        report = finalize(redis, args.repo_dir, datetime.now(UTC)) or read(redis)
    else:
        report = read(redis, args.week)
    print(render(report))
    print(json.dumps({**(report or {}), "recovered": recovered(redis)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
