"""A hold a fix adds names the number it moves, and leaves after 48 hours when that number has not moved.

Each hold is registered here with its metric and the direction it should move. The first evaluation records when
the hold went live and measures the metric over the 48 hours before. At 48 hours the same metric is measured over the
48 hours after: a move in its direction keeps the hold, no move retires it. A missing measurement keeps the hold,
marks it unmeasured and raises one health count until a later measurement judges it.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.swarm.store import ROOT

KEY = f"{ROOT}:hold-expiry"
STARTED = f"{KEY}:started"
START_EVERY_S = 3600
WINDOW_MS = 48 * 3600_000
RETRY_MS = 3600_000
DOWN = "down"
UP = "up"
WATCHING = "watching"
KEPT = "kept"
RETIRED = "retired"
UNMEASURED = "unmeasured"
METRICS = ("merged", "median_hours_open", "median_runs_per_merge")
MEDIANS = ("median_hours_open", "median_runs_per_merge")
KIND = "unmeasured hold"
THRESHOLD = "no measurement 48 hours after the hold went live"


@dataclass(frozen=True)
class HoldSpec:
    name: str
    metric: str
    direction: str


HOLDS: dict[str, HoldSpec] = {
    "lab_behind": HoldSpec("lab_behind", "median_hours_open", DOWN),
}
Measure = Callable[[str, int, int], float | None]


def state(redis: Any, name: str) -> dict[str, Any]:
    """The kept evaluation of the hold, empty before its first evaluation."""
    raw = redis.get(f"{KEY}:{name}")
    return json.loads(raw) if raw else {}


def _save(redis: Any, name: str, kept: dict[str, Any]) -> None:
    redis.set(f"{KEY}:{name}", json.dumps(kept))


def live(redis: Any, name: str) -> bool:
    """Whether the hold still applies: every hold does until its evaluation retires it, and when Redis cannot say."""
    try:
        return state(redis, name).get("status") != RETIRED
    except Exception:
        return True


def measured(metric: str, value: float | None) -> float | None:
    """The reading, or None when it is missing or a median reads zero: a window of admin fast path merges gives a
    median no later window can move below, so it is no measurement. A merged count of zero is a real count."""
    return None if value is None or (metric in MEDIANS and value <= 0) else value


def judged(spec: HoldSpec, baseline: float, current: float) -> str:
    """Kept when the metric moved in the hold's direction, else retired."""
    moved = current < baseline if spec.direction == DOWN else current > baseline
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
        kept = state(redis, name)
        if not due(kept, now_ms):
            continue
        if not kept:
            baseline = measured(spec.metric, measure(spec.metric, now_ms - WINDOW_MS, now_ms))
            _save(redis, name, {"activated_ms": now_ms, "baseline": baseline, "status": WATCHING})
            actions.append(f"hold {name} watched: {spec.metric} {baseline} over the 48 hours before")
            continue
        activated = kept["activated_ms"]
        current = measured(spec.metric, measure(spec.metric, activated, activated + WINDOW_MS))
        baseline = measured(spec.metric, kept.get("baseline"))
        if baseline is None:
            baseline = measured(spec.metric, measure(spec.metric, activated - WINDOW_MS, activated))
        if baseline is None or current is None:
            _save(redis, name, {**kept, "baseline": baseline, "status": UNMEASURED, "judged_ms": now_ms})
            actions.append(f"hold {name} stays unmeasured: {spec.metric} was not measured")
            continue
        verdict = judged(spec, baseline, current)
        _save(redis, name, {**kept, "baseline": baseline, "current": current, "status": verdict, "judged_ms": now_ms})
        if verdict == RETIRED and live(redis, name):
            actions.append(f"hold {name} retirement did not read back")
            continue
        actions.append(f"hold {name} {verdict}: {spec.metric} {baseline} then {current}, aim {spec.direction}")
    return actions


def findings(redis: Any, now_ms: int) -> list[Any]:
    """One health finding per hold left unmeasured at its 48 hour judgement."""
    from scripts.swarm.health.findings import Finding

    found: list[Any] = []
    for name, spec in HOLDS.items():
        kept = state(redis, name)
        if kept.get("status") != UNMEASURED:
            continue
        hours = (now_ms - kept["activated_ms"]) // 3600_000
        found.append(
            Finding(
                KIND,
                name,
                f"Hold {name} has run {hours} hours without a measurement of {spec.metric}",
                (f"went live at {kept['activated_ms']}",),
                THRESHOLD,
                1,
            )
        )
    return found


def github_measure(repo_dir: str, run: Callable[..., Any] = subprocess.run) -> Measure:
    """A measure reading the metric from GitHub over a window of milliseconds."""
    from scripts.swarm import delivery_week

    def read(metric: str, since_ms: int, until_ms: int) -> float | None:
        found = delivery_week.measure(
            repo_dir, datetime.fromtimestamp(since_ms / 1000, UTC), datetime.fromtimestamp(until_ms / 1000, UTC), run
        )
        value = None if found is None else found.get(metric)
        return None if value is None else float(value)

    return read


def start(redis: Any, now_ms: int, spawn: Callable[[], None] | None = None) -> bool:
    """Start the detached evaluation when a hold is due, at most once per start window."""
    if not any(due(state(redis, name), now_ms) for name in HOLDS):
        return False
    if not redis.set(STARTED, now_ms, nx=True, ex=START_EVERY_S):
        return False
    (spawn or _spawn)()
    return True


def _spawn() -> None:
    log = Path.home() / ".agentihooks" / "logs" / "hold-expiry.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as errors:
        subprocess.Popen(
            [sys.executable, "-m", "scripts.swarm.hold_expiry", "evaluate"],
            stdin=subprocess.DEVNULL,
            stdout=errors,
            stderr=errors,
            start_new_session=True,
            cwd=str(Path(__file__).resolve().parents[2]),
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
        for line in evaluate(redis, now_ms, github_measure(args.repo_dir)):
            print(line)
    for name, spec in HOLDS.items():
        shown = {"metric": spec.metric, "direction": spec.direction, **state(redis, name), "live": live(redis, name)}
        print(json.dumps({name: shown}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
