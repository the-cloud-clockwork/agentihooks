"""A hub admission's own view of one swarm, read row by row instead of through the whole ledger export: the task, the
rows it names, the running rows, its overview and phase, a plan task's dependency phases with their comments, tasks
and artifacts, and the claim gate verdict the ledger judges over its stored state, so no gate is judged on a partial
document."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import batched
from typing import Any

from scripts.swarm import change_class, freeze, lane_lines, readiness
from scripts.swarm.health import focus_check
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_swarm_lane

NAMES = ("depends_on", "parked_on", "group_members")
RUNNING = ("claimed", "pr")
BRANCH_FIELDS = ("branch", "branch_repo", "pr_url")
RUNNING_FIELDS = ("state", "claimed_by", "awaiting", "done", "territory", "branch", "branch_repo", "pr_url")
WAITING_FIELDS = (
    "awaiting",
    "branch",
    "claimed_by",
    "contract",
    "depends_on",
    "group_members",
    "hive",
    "kind",
    "lane",
    "merged_into",
    "needs",
    "out_of_scope",
    "parked_on",
    "phase",
    "pr_url",
    "rank",
    "slice",
    "state",
    "workstation",
)
RELATED_FIELDS = tuple(sorted({*RUNNING_FIELDS, *WAITING_FIELDS, "title", "description", "proof"}))
EVIDENCE_FIELDS = ("phase", "title", "state", "pr_url", "proof")
EVIDENCE_ROWS = 50
GONE = "the task is gone"
DONE = "it is done"
NO_TASK = "tasks/none"
Mark = Callable[[str], None]
Claims = Callable[[RedisStore, str], Callable[[str], bool]]
Admitting = Callable[[RedisStore, str, SwarmConfig, dict[str, Any]], Callable[[dict[str, Any]], bool]]


@dataclass(frozen=True)
class View:
    """The snapshot the readiness checks judge, the document the claim seeds read, the ledger's hold verdict and the
    swarm lane line of a task, from that same verdict."""

    snapshot: readiness.Snapshot
    doc: dict[str, Any]
    held: Callable[[dict[str, Any]], str]
    lane_line: Callable[[str], dict[str, str]]

    @property
    def rows(self) -> dict[str, Any]:
        return self.snapshot.rows


def claimed(store: Any, slug: str) -> Callable[[str], bool]:
    """A task an unfinished agent of the swarm holds or the store names a claimant for."""
    owned: set[str] = {agent.task for agent in store.agents(slug) if agent.state != "finished"}
    return lambda task_id: task_id in owned or store.claimant(slug, task_id) is not None


def admits(store: RedisStore, slug: str, config: SwarmConfig, rows: dict[str, Any]) -> Callable[[dict[str, Any]], bool]:
    """Whether the running swarm admits one task."""
    return lambda task: config.state == "running"


def verdict(found: dict[str, Any] | None, task_id: str) -> str:
    """The reason the ledger's claim gate holds one task; empty when it is claimable."""
    if found is None:
        return GONE
    if task_id in found["done"]:
        return DONE
    judged = [row["verdict"] for row in found["tasks"] if row["id"] == task_id]
    if not judged:
        return GONE
    return "" if judged[0] == focus_check.CLAIMABLE else str(judged[0])


def withdrawal(event: Any, view: View) -> str:
    """Why an offer no longer stands: the snapshot's own checks first, then the ledger's claim gate verdict."""
    return readiness.withdrawal(event, view.snapshot) or view.held(view.rows[event.key])


def named(rows: list[dict[str, Any]]) -> set[str]:
    """The ids the rows' dependencies, parks, group members and merge target name."""
    listed = {str(each) for row in rows for key in NAMES for each in row.get(key) or ()}
    return listed | {str(row["merged_into"]) for row in rows if row.get("merged_into")}


class Narrow:
    """Builds an admission's view of one swarm from narrow ledger reads, the steering evidence of a plan task
    included."""

    def __init__(
        self,
        store: Callable[[], RedisStore],
        ledger: Any,
        claims: Claims = claimed,
        admitting: Admitting = admits,
    ) -> None:
        self._store, self._ledger, self._claims = store, ledger, claims
        self._admitting = admitting

    def task(self, slug: str, task_id: str, mark: Mark) -> View:
        """The view an admission of one task judges and claims from, marking each read it times."""
        row: dict[str, Any] | None = self._ledger.task(slug, task_id)
        mark("row")
        found = [row] if row else []
        related = self._related(slug, found)
        running: list[dict[str, Any]] = self._ledger.tasks_where(slug, states=RUNNING, fields=RUNNING_FIELDS)
        rows = {each["id"]: each for each in running} | related | {each["id"]: each for each in found}
        mark("rows")
        doc = self._doc(slug, row, rows)
        mark("parts")
        judged = self._judged(slug)
        return View(
            self._snapshot(slug, rows),
            doc,
            lambda task: verdict(judged(task["id"]), task["id"]),
            lambda task_id: self._lane_line(slug, judged(task_id)),
        )

    def copy(self, slug: str) -> None:
        """Reads the swarm's claim gate and running rows for no task, so this process holds the ledger copy and the
        task rows every admission judges; the gate goes first, because the rows are then taken from its copy."""
        self._ledger.focus_verdicts(slug, NO_TASK)
        self._ledger.tasks_where(slug, states=RUNNING, fields=("state",))

    def waiting(self, slug: str, capabilities: Callable[[], Iterable[str]]) -> int:
        """The swarm's open tasks only the root hive takes and can place that its claim gate, read once for all
        of them, would let start now. The swarm's own checks, one of which may ask GitHub for the release tags, judge
        only the tasks that gate lets start, and the store is asked who holds only the ones those checks pass."""
        pinned: list[dict[str, Any]] = self._ledger.tasks_where(
            slug, states=("open",), pinned=True, fields=WAITING_FIELDS
        )
        candidates: list[dict[str, Any]] = [row for row in pinned if readiness.root_only(row)]
        if not candidates:
            return 0
        rows = self._related(slug, candidates)
        rows.update({each["id"]: each for each in candidates})
        snapshot = self._snapshot(slug, rows)
        checks: Callable[[dict[str, Any]], bool] = snapshot.admits  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]

        def unchecked(task: dict[str, Any]) -> bool:
            return True

        def unclaimed(task_id: str) -> bool:
            return False

        waiting = readiness.root_waiting(replace(snapshot, claimed=unclaimed, admits=unchecked), capabilities)
        if not waiting:
            return 0
        target = f"tasks/{waiting[0]}" if len(waiting) == 1 else f"{focus_check.IDS}:{','.join(waiting)}"
        found = self._ledger.focus_verdicts(slug, target)
        startable = [task_id for task_id in waiting if not verdict(found, task_id) and checks(rows[task_id])]
        return sum(not snapshot.claimed(task_id) for task_id in startable)

    def handoffs(self, slug: str) -> list[str]:
        from scripts.swarm import offer_quota

        store = self._store()
        opened: list[dict[str, Any]] = self._ledger.tasks_where(
            slug, states=("open",), fields=(*WAITING_FIELDS, "requires_harness", "profile")
        )
        envelopes = store.handoff_envelopes(slug, [row["id"] for row in opened])
        candidates = [row for row in opened if envelopes.get(row["id"])]
        if not candidates:
            return []
        rows = self._related(slug, candidates) | {row["id"]: row for row in candidates}
        view = self._snapshot(slug, rows)
        candidates = [
            row
            for row in candidates
            if readiness.offerable(row, view) and offer_quota.permitted(store.config(slug), row["lane"], row)
        ]
        if not candidates:
            return []
        judged = self._ledger.focus_verdicts(slug, f"{focus_check.IDS}:{','.join(row['id'] for row in candidates)}")
        ready = [row["id"] for row in candidates if not verdict(judged, row["id"])]
        return sorted(
            ready,
            key=lambda task: (
                datetime.fromisoformat(
                    str((envelopes[task] or {}).get("time", "1970-01-01T00:00:00+00:00"))
                ).timestamp(),
                task,
            ),
        )

    def branched(self, slug: str, names: Iterable[str]) -> dict[str, dict[str, Any]]:
        """The tasks on any of the branches a continuation may take, cut to the fields its forbidden set reads."""
        wanted = sorted(set(names) - {""})
        if not wanted:
            return {}
        rows: list[dict[str, Any]] = self._ledger.tasks_where(slug, branches=wanted, fields=BRANCH_FIELDS)
        return {row["id"]: row for row in rows}

    def _related(self, slug: str, found: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        wanted = sorted(named(found) - {row["id"] for row in found})
        rows: list[dict[str, Any]] = self._ledger.tasks_where(slug, ids=wanted, fields=RELATED_FIELDS) if wanted else []
        return {row["id"]: row for row in rows}

    def _doc(self, slug: str, row: dict[str, Any] | None, rows: dict[str, Any]) -> dict[str, Any]:
        phase = self._ledger.item(slug, f"phases/{row['phase']}") if row and row.get("phase") else None
        overview = self._ledger.metadata(slug).get("overview", "")
        if row is not None and phase is not None and row.get("kind") == "plan":
            return self._steering(slug, overview, phase, rows)
        return {"overview": overview, "tasks": list(rows.values()), "phases": [phase] if phase else []}

    def _steering(self, slug: str, overview: str, phase: dict[str, Any], rows: dict[str, Any]) -> dict[str, Any]:
        """A plan task's steering document: its phase, every phase it depends on with its comments, the tasks of those
        phases laid over the rows the view already holds, and the artifact rows when its phase holds a published
        plan."""
        depending = self._dependencies(slug, phase)
        listed = self._phase_tasks(slug, [each["id"] for each in depending]) if depending else []
        merged = {each["id"]: {**rows.get(each["id"], {}), **each} for each in listed}
        tasks = [*merged.values(), *(each for key, each in rows.items() if key not in merged)]
        doc = {"overview": overview, "tasks": tasks, "phases": [phase, *depending]}
        return doc | ({"artifacts": self._ledger.artifacts(slug)} if phase.get("plan_ref") else {})

    def _phase_tasks(self, slug: str, phases: list[str]) -> list[dict[str, Any]]:
        """The tasks of the phases in stored order: first their ids, then their rows a few at a time, because one reply
        over the ledger's size limit is refused."""
        found: list[dict[str, Any]] = self._ledger.tasks_where(slug, phases=phases, fields=("phase",))
        rows: list[dict[str, Any]] = []
        for batch in batched((each["id"] for each in found), EVIDENCE_ROWS):
            rows += self._ledger.tasks_where(slug, ids=batch, fields=EVIDENCE_FIELDS)
        return rows

    def _dependencies(self, slug: str, phase: dict[str, Any]) -> list[dict[str, Any]]:
        """The phases one phase depends on, walked breadth first as the plan evidence walks them, each with its
        comment thread; the walk ends at a phase the ledger does not hold, which the evidence then refuses."""
        pending: list[str] = list(phase.get("depends_on", []))
        seen: set[str] = {phase["id"]}
        found: list[dict[str, Any]] = []
        while pending:
            phase_id = pending.pop(0)
            if phase_id in seen:
                continue
            seen.add(phase_id)
            row: dict[str, Any] | None = self._ledger.item(slug, f"phases/{phase_id}")
            if row is None:
                return found
            comments = self._ledger.thread_entries(slug, f"phases/{phase_id}", "comments")
            found.append({**row, "comments": comments})
            pending.extend(row.get("depends_on", []))
        return found

    def _snapshot(self, slug: str, rows: dict[str, Any]) -> readiness.Snapshot:
        """The rows as the local checks judge them, marked trimmed so the feature hold, which needs the task's phase,
        is left to the ledger's claim gate."""
        store = self._store()
        config = store.config(slug)
        doc = {"tasks": list(rows.values()), "phases": [], "freezes": [], change_class.TRIMMED: True}
        fix = freeze.fix_phase(config)
        return readiness.Snapshot(
            slug, rows, doc, {}, fix, self._claims(store, slug), self._admitting(store, slug, config, rows)
        )

    def _judged(self, slug: str) -> Callable[[str], dict[str, Any] | None]:
        judged: dict[str, dict[str, Any] | None] = {}

        def found(task_id: str) -> dict[str, Any] | None:
            if task_id not in judged:
                judged[task_id] = self._ledger.focus_verdicts(slug, f"tasks/{task_id}")
            return judged[task_id]

        return found

    def _lane_line(self, slug: str, found: dict[str, Any] | None) -> dict[str, str]:
        """The line a task's opening prompt has for the swarm lane its verdict names; nothing for lane 1 or a lane
        without an intent."""
        for row in (found or {}).get("tasks", []):
            if lane := row.get(ledger_swarm_lane.FIELD):
                line = lane_lines.work(lane, self._store().config(slug).lane_intents)
                return {lane_lines.WORK: line} if line else {}
        return {}
