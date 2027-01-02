"""A hold a fix adds names the number it moves, and leaves after 48 hours when that number has not moved.

Each hold is registered here with its metric, the direction it should move and the reader that measures it. The first
evaluation records when the hold went live and measures the metric over the 48 hours before. At 48 hours the same
metric is measured over the 48 hours after: a move in its direction keeps the hold, no move retires it. A missing
measurement at 48 hours retires the hold and records why. Each record names its metric; one of another metric, or of
none, is dropped and the watch starts again.

``red_runs_per_landing`` counts red dev push runs, which can be red for any cause, not only the one a hold prevents.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from scripts import owned_launches
from scripts.swarm.store import ROOT

KEY = f"{ROOT}:hold-expiry"
STARTED = f"{KEY}:started"
START_EVERY_S = 3600
WINDOW_MS = 48 * 3600_000
RETRY_MS = 3600_000
DOWN = "down"
UP = "up"
GITHUB = "github"
LEDGER = "ledger"
WAITS = "waits"
UNCLOSED = ("open", "claimed", "pr", "blocked")
WATCHING = "watching"
KEPT = "kept"
RETIRED = "retired"
RED_PER_LANDING = "red_runs_per_landing"
REFUTED_REOPENED = "refuted_reopened"
LONG_WAIT_HOURS = "long_wait_hours"
METRICS = ("merged", "median_hours_open", "median_runs_per_merge", RED_PER_LANDING, REFUTED_REOPENED, LONG_WAIT_HOURS)
MEDIANS = ("median_hours_open", "median_runs_per_merge")


@dataclass(frozen=True)
class HoldSpec:
    name: str
    metric: str
    direction: str
    read: str


HOLDS: dict[str, HoldSpec] = {
    "launch_inventory_step": HoldSpec("launch_inventory_step", RED_PER_LANDING, DOWN, GITHUB),
    "_fresh_checks_step": HoldSpec("_fresh_checks_step", RED_PER_LANDING, DOWN, GITHUB),
    "_untested_step": HoldSpec("_untested_step", RED_PER_LANDING, DOWN, GITHUB),
    "_module_page_step": HoldSpec("_module_page_step", RED_PER_LANDING, DOWN, GITHUB),
    "_dead_names_step": HoldSpec("_dead_names_step", RED_PER_LANDING, DOWN, GITHUB),
    "_patched_names_step": HoldSpec("_patched_names_step", RED_PER_LANDING, DOWN, GITHUB),
    "_released_map_step": HoldSpec("_released_map_step", RED_PER_LANDING, DOWN, GITHUB),
    "_docs_words_step": HoldSpec("_docs_words_step", RED_PER_LANDING, DOWN, GITHUB),
    "_wall_clock_step": HoldSpec("_wall_clock_step", RED_PER_LANDING, DOWN, GITHUB),
    "_runner_classes_step": HoldSpec("_runner_classes_step", RED_PER_LANDING, DOWN, GITHUB),
    "protection_refusal": HoldSpec("protection_refusal", RED_PER_LANDING, DOWN, GITHUB),
    "order-expert": HoldSpec("order-expert", RED_PER_LANDING, DOWN, GITHUB),
    "build-land": HoldSpec("build-land", RED_PER_LANDING, DOWN, GITHUB),
    "long-wait": HoldSpec("long-wait", LONG_WAIT_HOURS, DOWN, WAITS),
    "swarm_priority.hold": HoldSpec("swarm_priority.hold", "median_hours_open", DOWN, GITHUB),
    "done_gate.refuted_landing": HoldSpec("done_gate.refuted_landing", REFUTED_REOPENED, DOWN, LEDGER),
}
Measure = Callable[[str, int, int], float | None]


def state(redis: Any, name: str) -> dict[str, Any]:
    """The kept evaluation of the hold, empty before its first evaluation."""
    raw = redis.get(f"{KEY}:{name}")
    return json.loads(raw) if raw else {}


def watched(redis: Any, spec: HoldSpec) -> dict[str, Any]:
    """The evaluation of the present metric, recovering retirements without a measured judgment."""
    kept = state(redis, spec.name)
    if kept.get("metric") != spec.metric:
        return {}
    if (
        kept.get("status") == RETIRED
        and kept.get("why") == f"{spec.metric} was not measured"
        and any(measured(spec.metric, kept.get(field)) is None for field in ("baseline", "current"))
    ):
        return {**kept, "status": WATCHING}
    return kept


def _save(redis: Any, name: str, kept: dict[str, Any]) -> None:
    redis.set(f"{KEY}:{name}", json.dumps(kept))


def live(redis: Any, name: str) -> bool:
    """Whether the hold still applies: every hold does until an evaluation of its present metric retires it, and when
    Redis cannot say."""
    try:
        spec = HOLDS.get(name)
        kept = watched(redis, spec) if spec else state(redis, name)
        return kept.get("status") != RETIRED
    except Exception:
        return True


def measured(metric: str, value: float | None) -> float | None:
    """The reading, or None when it is missing or a median reads zero: a window of admin fast path merges gives a
    median no later window can move below, so it is no measurement. A merged count of zero is a real count."""
    return None if value is None or (metric in MEDIANS and value <= 0) else value


def judged(spec: HoldSpec, baseline: float, current: float) -> str:
    """Kept when the metric moved in the hold's direction, else retired."""
    moved = current > baseline if spec.direction == UP else current < baseline
    return KEPT if moved else RETIRED


def due(kept: dict[str, Any], now_ms: int) -> bool:
    """Whether the hold needs an evaluation now: never evaluated, or past 48 hours and not yet judged."""
    if not kept:
        return True
    if kept["status"] in (KEPT, RETIRED) or now_ms - kept["activated_ms"] < WINDOW_MS:
        return False
    return kept["status"] == WATCHING or now_ms - kept.get("judged_ms", 0) >= RETRY_MS


def evaluate(redis: Any, now_ms: int, measure: Measure, holds: dict[str, HoldSpec] | None = None) -> list[str]:
    """Evaluate every due hold and return one line per change, verifying each retirement by reading it back."""
    actions: list[str] = []
    for name, spec in (HOLDS if holds is None else holds).items():
        kept = watched(redis, spec)
        if not due(kept, now_ms):
            continue
        if not kept:
            baseline = measured(spec.metric, measure(spec.metric, now_ms - WINDOW_MS, now_ms))
            watch = {"metric": spec.metric, "activated_ms": now_ms, "baseline": baseline, "status": WATCHING}
            _save(redis, name, watch)
            actions.append(f"hold {name} watched: {spec.metric} {baseline} over the 48 hours before")
            continue
        activated = kept["activated_ms"]
        current = measured(spec.metric, measure(spec.metric, activated, activated + WINDOW_MS))
        baseline = measured(spec.metric, kept.get("baseline"))
        if baseline is None:
            baseline = measured(spec.metric, measure(spec.metric, activated - WINDOW_MS, activated))
        if baseline is None or current is None:
            verdict, why = KEPT, f"{spec.metric} was not measured"
        else:
            verdict = judged(spec, baseline, current)
            why = f"{spec.metric} {baseline} then {current}, aim {spec.direction}"
        saved = {"baseline": baseline, "current": current, "status": verdict, "why": why, "judged_ms": now_ms}
        _save(redis, name, {**kept, **saved})
        if verdict == RETIRED and live(redis, name):
            actions.append(f"hold {name} retirement did not read back")
            continue
        actions.append(f"hold {name} {verdict}: {why}")
    return actions


def github_measure(repo_dir: str, run: Callable[..., Any] = subprocess.run) -> Measure:
    """A measure reading the metric from GitHub over a window of milliseconds."""
    from scripts.swarm import delivery_week

    def read(metric: str, since_ms: int, until_ms: int) -> float | None:
        since, until = (datetime.fromtimestamp(at / 1000, UTC) for at in (since_ms, until_ms))
        if metric == RED_PER_LANDING:
            return delivery_week.red_per_landing(repo_dir, since, until, run)
        found = delivery_week.measure(repo_dir, since, until, run)
        value = None if found is None else found.get(metric)
        return None if value is None else float(value)

    return read


def ledger_measure(repo_dir: str) -> Measure:
    """A measure counting the refuted closes that were reopened, over every swarm of this store. A reopen clears the
    claim and keeps the evidence, so one is a troubleshoot task not done again whose evidence is the link a judge
    accepted, counted in the window of that judgement. None when a ledger does not answer."""
    from scripts.swarm import store as stores
    from scripts.swarm.ledger_client import LedgerClient, LedgerGone

    def read(metric: str, since_ms: int, until_ms: int) -> float | None:
        store: Any = cast(Any, stores).connect()
        ledger: Any = cast(Any, LedgerClient)()
        found = 0
        for slug in store.slugs():
            try:
                found += sum(since_ms <= at < until_ms for at in _reopened(ledger, slug))
            except LedgerGone:
                continue
            except (stores.SwarmError, OSError) as exc:
                print(f"refuted closes of {slug} were not read: {exc}", file=sys.stderr)
                return None
        return float(found)

    return read


def _reopened(ledger: Any, slug: str) -> Iterator[int]:
    """When the judge spoke, for each refuted close of the swarm that was reopened and not closed again."""
    from scripts.swarm_ledger import ledger_kinds, ledger_refuted

    for task in ledger.tasks_where(slug, states=UNCLOSED, fields=("id", "kind", "state", "proof")):
        proof: dict[str, str] = task.get("proof") or {}
        link = proof.get("evidence", "")
        if ledger_kinds.kind(task) != "troubleshoot" or not ledger_kinds.LINK_RE.match(link.strip()):
            continue
        thread = ledger.thread_entries(slug, f"tasks/{task['id']}", "comments")
        close = {"state": "done", "proof": {ledger_kinds.REFUTED: "reopened", "evidence": link}}
        if not ledger_refuted.settled({**task, "comments": thread}, close)[1]:
            yield max(row["at"] for row in thread if ledger_refuted.JUDGEMENT.match(row["text"]))


def waits_measure(repo_dir: str) -> Measure:
    """A measure of the hours workers kept their place past the mark of a long wait, over every swarm of this store, None
    when one of them cannot say."""
    from scripts.swarm import long_wait
    from scripts.swarm import store as stores

    def read(metric: str, since_ms: int, until_ms: int) -> float | None:
        store: Any = cast(Any, stores).connect()
        found = [long_wait.hours(store, slug, since_ms, until_ms) for slug in store.slugs()]
        return None if None in found else sum(hours or 0.0 for hours in found)

    return read


READERS: dict[str, Callable[[str], Measure]] = {GITHUB: github_measure, LEDGER: ledger_measure, WAITS: waits_measure}


def evaluate_registered(redis: Any, now_ms: int, repo_dir: str) -> list[str]:
    """Evaluate every due registered hold, each with the reader its entry names."""
    actions: list[str] = []
    for name, reader in READERS.items():
        read_by = {hold: spec for hold, spec in HOLDS.items() if spec.read == name}
        actions += evaluate(redis, now_ms, reader(repo_dir), read_by)
    return actions


def start(redis: Any, now_ms: int, spawn: Callable[[], None] | None = None, repo: str = "") -> bool:
    """Start the detached evaluation when a hold is due, at most once per start window."""
    if not any(due(watched(redis, spec), now_ms) for spec in HOLDS.values()):
        return False
    if not redis.set(STARTED, now_ms, nx=True, ex=START_EVERY_S):
        return False
    (spawn or (lambda: _spawn(repo)))()
    return True


def _spawn(repo: str) -> None:
    log = Path.home() / ".agentihooks" / "logs" / "hold-expiry.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as errors:
        owned_launches.job(
            lambda: subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "scripts.swarm.hold_expiry",
                    "evaluate",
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
    """Show every hold's evaluation, or evaluate the due holds against GitHub."""
    from scripts.swarm import store as stores

    parser = argparse.ArgumentParser(prog="hold_expiry")
    parser.add_argument("action", choices=("show", "evaluate"))
    parser.add_argument("--repo-dir", default=str(Path(__file__).resolve().parents[2]))
    args = parser.parse_args(argv)
    module: Any = stores
    store: Any = module.connect()
    redis = store.redis
    if args.action == "evaluate":
        now_ms = int(datetime.now(UTC).timestamp() * 1000)
        for line in evaluate_registered(redis, now_ms, args.repo_dir):
            print(line)
    for name, spec in HOLDS.items():
        shown = {
            "metric": spec.metric,
            "direction": spec.direction,
            "read": spec.read,
            **state(redis, name),
            "live": live(redis, name),
        }
        print(json.dumps({name: shown}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
