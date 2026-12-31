"""Screens task, follow up and phase adds against what the ledger already holds, before the locked apply takes the write lock."""

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scripts import owned_launches
from scripts.swarm_ledger.op_context import OpContext

ROOT = Path(__file__).resolve().parents[2]
CHILD = (sys.executable, "-m", "scripts.swarm_ledger.ledger_duplicates")
BUDGET_S = 5.0
UNCHECKED = "unchecked"
TICK = "swarm"
MINTED = ("plan", "release")
KINDS = {"task_add": "task", "add_item": "followup", "phase_add": "phase", "phase_append": "phase"}
LABELS = {"task": "task", "followup": "follow up", "phase": "phase"}
REFUSAL = (
    '{label} {new} repeats {kind} {id} "{title}" ({state}, rank {rank}, phase {phase}): {fate}. '
    'If it is a different change, add it with --not-duplicate "<why it differs>"'
)
UNCHECKED_PREFIX = "the duplicate check did not"
UNCHECKED_WARNING = UNCHECKED_PREFIX + " run for {label} {new} because {why}, so it was added unchecked"
LANDED_REPEAT = (
    '{label} {new} repeats {label} {id} "{title}", added while its duplicate check ran. '
    'If it is a different change, add it with --not-duplicate "<why it differs>"'
)
CONCURRENT = UNCHECKED_PREFIX + " compare {label} {new} with {ids}, added while it ran, so check them for repeats"
UNANSWERED = "the classifier did not answer"
SLOW = "it took longer than {budget:g} seconds"
FAILED = "it failed with {error}"


@dataclass(frozen=True)
class Screen:
    refused: dict = field(default_factory=dict)
    warnings: dict = field(default_factory=dict)
    seen: frozenset = frozenset()


@dataclass(frozen=True)
class Gate:
    screen: Screen
    inner: object

    def apply(self, doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, apply_op: object) -> bool:
        if op["op"] == "phase_append":
            return self.append(doc, op, ctx, apply_op)
        reason = self.screen.refused.get(op["id"]) or self.landed_repeat(doc, op)
        accepted = self.inner.apply(doc, op, ctx, _refuse(reason) if reason else apply_op)
        if accepted:
            self.flag(doc, [op])
        return accepted

    def append(self, doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, apply_op: object) -> bool:
        items = _items(op)
        reasons = [self.screen.refused.get(item["id"]) or self.landed_repeat(doc, item) for item in items]
        refused = [reason for reason in reasons if reason]
        kept = [entry for entry, reason in zip(op["phases"], reasons) if not reason]
        if not kept:
            return self.inner.apply(doc, op, ctx, _refuse(*refused))
        ctx.refused.extend(refused)
        accepted = self.inner.apply(doc, {**op, "phases": kept}, ctx, apply_op)
        if accepted:
            self.flag(doc, [item for item, reason in zip(items, reasons) if not reason])
        return accepted

    def flag(self, doc: dict, ops: list[dict]) -> None:
        for op in ops:
            if op["id"] not in self.screen.warnings and checked(op):
                self.flag_concurrent(doc, op)

    def landed(self, doc: dict, op: dict) -> list[dict]:
        if op["op"] == "task_add":
            return [t for t in doc.get("tasks", []) if t["id"] not in self.screen.seen]
        if op["op"] == "phase_add":
            return [p for p in doc.get("phases", []) if _phase(p["id"]) not in self.screen.seen]
        return [f for f in doc.get("followups", []) if _seen(f) not in self.screen.seen and not f.get("done")]

    def landed_repeat(self, doc: dict, op: dict) -> str:
        if not checked(op):
            return ""
        title = _plain(_text(op))
        match = next((i for i in self.landed(doc, op) if _plain(_text(i)) == title), None)
        if not match:
            return ""
        return LANDED_REPEAT.format(label=LABELS[KINDS[op["op"]]], new=_new(op), id=match["id"], title=_text(match))

    def flag_concurrent(self, doc: dict, op: dict) -> None:
        if landed := [i["id"] for i in self.landed(doc, op)]:
            label = LABELS[KINDS[op["op"]]]
            self.screen.warnings[op["id"]] = CONCURRENT.format(label=label, new=_new(op), ids=", ".join(landed))


def screen(doc: dict, ops: list[dict]) -> Screen:
    items = [item for op in ops for item in _items(op)]
    held = {p["id"] for p in doc.get("phases", [])}
    adds = [item for item in items if checked(item) and not (item["op"] == "phase_add" and item["phase"] in held)]
    if not adds:
        return Screen()
    refused, warnings = {}, {}
    for kind in ("task", "followup", "phase"):
        if group := [op for op in adds if KINDS[op["op"]] == kind]:
            _judge(doc, kind, group, refused, warnings)
    seen = {t["id"] for t in doc.get("tasks", [])} | {op["task"] for op in ops if op["op"] == "task_add"}
    seen |= {_seen(f) for f in doc.get("followups", [])} | {
        _seen(op) for op in ops if op["op"] == "add_item" and op["list"] == "followups"
    }
    seen |= {_phase(p["id"]) for p in doc.get("phases", [])} | {
        _phase(item["phase"]) for item in items if item["op"] == "phase_add"
    }
    return Screen(refused, warnings, frozenset(seen))


def checked(op: dict) -> bool:
    if op["op"] == "add_item":
        return op["list"] == "followups" and not op.get("not_duplicate")
    if op["op"] == "phase_append":
        return any(checked(item) for item in _items(op))
    if op["op"] == "phase_add":
        return not op.get("not_duplicate")
    if op["op"] != "task_add" or op.get("not_duplicate"):
        return False
    return not (op["by"] == TICK and op["task"] in {f"{kind}-{op.get('phase', '')}" for kind in MINTED})


def refusal(op: dict, match: dict) -> str:
    fate = "it is already built" if match["state"] == "done" else "it is on the ledger and will be built"
    return REFUSAL.format(
        label=LABELS[KINDS[op["op"]]],
        new=_new(op),
        kind=LABELS[match["kind"]],
        id=match["id"],
        title=match["title"],
        state=match["state"],
        rank=match["rank"] or "none",
        phase=match["phase_title"] or "none",
        fate=fate,
    )


def find(doc: dict, adds: list[dict], kind: str = "task") -> list:
    held = {key: doc.get(key, []) for key in ("tasks", "phases", "followups")}
    request = json.dumps({"doc": held, "kind": kind, "items": adds})
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    launched = owned_launches.waited(
        lambda: subprocess.Popen(CHILD, **pipes, text=True, cwd=ROOT, start_new_session=True)
    )
    with launched as child, child:
        try:
            out, err = child.communicate(request, timeout=BUDGET_S)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            raise
    if child.returncode:
        raise Died(_error(err))
    return json.loads(out.splitlines()[-1])


class Died(Exception):
    pass


def _judge(doc, kind, adds, refused, warnings):
    found, why = _find(doc, adds, kind)
    for op, match in zip(adds, found):
        if match == UNCHECKED:
            warnings[op["id"]] = UNCHECKED_WARNING.format(label=LABELS[kind], new=_new(op), why=why)
        elif match is not None:
            refused[op["id"]] = refusal(op, match)


def _new(op):
    return op[{"task_add": "task", "phase_add": "phase"}.get(op["op"], "id")]


def _items(op):
    if op["op"] != "phase_append":
        return [op]
    return [{**entry, "op": "phase_add", "id": f"{op['id']}/{entry['phase']}"} for entry in op["phases"]]


def _phase(phase_id):
    return f"phases/{phase_id}"


def _seen(followup):
    return f"followups/{followup['id']}"


def _text(item):
    return item.get("title") or item["text"]


def _find(doc, adds, kind):
    try:
        return find(doc, adds, kind), UNANSWERED
    except subprocess.TimeoutExpired:
        why = SLOW.format(budget=BUDGET_S)
    except Died as exc:
        why = FAILED.format(error=exc)
    except Exception as exc:
        why = FAILED.format(error=type(exc).__name__)
    return [UNCHECKED] * len(adds), why


def _error(stderr):
    lines = stderr.strip().splitlines()
    return lines[-1].partition(":")[0] if lines else "no message"


def _plain(title):
    return title.casefold().split()


def _refuse(*reasons: str) -> Callable[[dict[str, Any], dict[str, Any], OpContext], bool]:
    def refuse(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
        ctx.refused.extend(reasons)
        return False

    return refuse
