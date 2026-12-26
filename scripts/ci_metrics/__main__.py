"""Measures one hour of agentihooks CI runner cost and lead time and writes the rows to ClickHouse.

The hourly CronJob in the agentihooks-swarm namespace runs it from the swarm image. The rows go through the metrics
outbox to the ci_cost and ci_lead_time tables; a run that ships fewer rows than it built fails. The word landed ahead of
the flags runs another mode: one ci_landed row per commit on the integration branch of every readable repository.
"""

import argparse
import json
import os
import sys
import tempfile
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import Any

from scripts import ci_minutes
from scripts.ci_metrics import landed, report, runs
from scripts.swarm import metrics_outbox

LAG_HOURS = 2
OPENED = datetime.min.replace(tzinfo=UTC)
FLUSHES = 3


def ship(
    sink: metrics_outbox.Settings, batches: Mapping[metrics_outbox.Table, list[dict[str, Any]]], now_ms: int
) -> int:
    """Ship every row through a fresh outbox, flushing again while rows wait, and return how many reached the sink."""
    with tempfile.TemporaryDirectory() as folder:
        box = metrics_outbox.Outbox(Path(folder) / metrics_outbox.spool_path().name, sink)
        try:
            for table, found in batches.items():
                box.append(table, found)  # pyright: ignore[reportUnknownMemberType]
            built = sum(len(found) for found in batches.values())
            shipped = 0
            for _ in range(FLUSHES):
                shipped += box.flush(now_ms)  # pyright: ignore[reportUnknownMemberType]
                if shipped == built:
                    break
            return shipped
        finally:
            box.close()


def end_of_window(until: str | None, lag_hours: int, now: datetime) -> datetime:
    """The end of the hour to measure: the given time, or the hour boundary the lag leaves behind now."""
    if until:
        return datetime.strptime(until, ci_minutes.STAMP).replace(tzinfo=UTC)
    return runs.lagged(now, timedelta(hours=lag_hours))


def ship_landed(sink: metrics_outbox.Settings, repo: landed.Repository, since: datetime, until: datetime) -> int:
    """Ship one repository's commits of the window oldest first, a sink batch at a time, and return how many.

    A stop between two batches leaves no gap behind the newest stored commit, where the next run starts.
    """
    branch, found = landed.commits(repo, since, until)
    shipped = 0
    for part in batched(found, metrics_outbox.BATCH):
        built = landed.landed_rows(repo.name, branch, part)
        taken = ship(sink, {report.LANDED: built}, round(time.time() * 1000))
        shipped += taken
        if taken != len(built):
            raise landed.Unread(f"the metrics sink took {taken} of {len(built)} rows")
    return shipped


def landed_main(argv: list[str]) -> int:
    """Ship one row per commit that landed in any repository, and end with an error that names the failed ones."""
    parser = argparse.ArgumentParser(prog="python -m scripts.ci_metrics landed")
    parser.add_argument("--hours", type=int)
    parser.add_argument("--overlap-hours", type=int, default=landed.OVERLAP_HOURS)
    parser.add_argument("--until")
    args = parser.parse_args(argv)
    sink = metrics_outbox.settings(os.environ)  # pyright: ignore[reportUnknownMemberType]
    if sink is None:
        raise SystemExit("ci landed refused: the metrics sink settings are not set")
    until = end_of_window(args.until, 0, datetime.now(UTC)) if args.until else datetime.now(UTC)
    stored: dict[str, int] = {}
    if args.hours is None:
        user, password = os.environ.get(landed.READ_USER_ENV, ""), os.environ.get(landed.READ_PASSWORD_ENV, "")
        stored = landed.newest_stored(sink, metrics_outbox.Settings(sink.url, user, password), until)
    first = until - (timedelta(days=landed.DAYS) if args.hours is None else timedelta(hours=args.hours))
    overlap = timedelta(hours=args.overlap_hours)

    def one(repo: landed.Repository) -> tuple[str, bool]:
        newest = stored.get(repo.name)
        since = first if newest is None else datetime.fromtimestamp(newest / 1000, UTC) - overlap
        try:
            count = ship_landed(sink, repo, since, until)
        except (landed.Unread, LookupError, TypeError, ValueError) as reason:
            return f"{repo.name}: {reason}", False
        return json.dumps({"repository": repo.name, "since": since.isoformat(), "shipped": count}), True

    failed: list[str] = []
    with ThreadPoolExecutor(landed.WORKERS) as pool:
        for line, whole in pool.map(one, landed.repositories()):
            if whole:
                print(line, flush=True)
            else:
                failed.append(line)
    if failed:
        raise SystemExit(f"ci landed failed for {len(failed)} repositories: {'; '.join(failed)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Read one window, compute its rows, ship them and print the headline numbers; `landed` counts commits instead."""
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["landed"]:
        return landed_main(argv[1:])
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--prometheus", required=True)
    parser.add_argument("--lag-hours", type=int, default=LAG_HOURS)
    parser.add_argument("--until")
    args = parser.parse_args(argv)
    sink = metrics_outbox.settings(os.environ)  # pyright: ignore[reportUnknownMemberType]
    if sink is None:
        raise SystemExit("ci metrics refused: the metrics sink settings are not set")
    since, until = runs.window(end_of_window(args.until, args.lag_hours, datetime.now(UTC)))
    pull = runs.read(args.repo, since, until)
    tiers = report.by_tier(report.tallies(pull.runs, pull.jobs))
    leads = report.lead_times(pull.merged, pull.branch_runs, OPENED)
    pending = runs.pending(args.prometheus, until)
    batches = report.rows(args.repo, since, tiers, len(pull.merged), leads, pending)
    built = sum(len(found) for found in batches.values())
    shipped = ship(sink, batches, round(time.time() * 1000))
    print(json.dumps({"since": since.isoformat(), "until": until.isoformat(), "rows": built, "shipped": shipped}))
    print(json.dumps(report.summary(tiers, len(pull.merged), leads, pending)))
    if shipped != built:
        raise SystemExit(f"ci metrics failed: shipped {shipped} of {built} rows to the metrics sink")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
