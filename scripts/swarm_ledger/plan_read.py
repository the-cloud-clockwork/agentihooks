"""agentihooks plan read: the task's plan chunk with ten lines of margin on each side.

agentihooks plan read [--task ID] [--phase ID | --section NUMBER] [--slug SLUG]

The task defaults to AGENTIHOOKS_SWARM_TASK and the ledger to AGENTIHOOKS_SWARM.
--phase prints the phase's whole plan range with the same margin.
"""

import argparse
import functools
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from importlib import import_module
from typing import Any

COMMAND = "agentihooks plan read"
MARGIN = 10
LINK = re.compile(r"\]\(#([\w.-]+)\)")
ANCHOR = re.compile(r'<a id="[\w.-]+"></a>')
MARKER = re.compile(r"^(?:[-*+]|#{1,6}|\d+[.)])\s+")


def _ledger(name: str) -> Any:
    """A ledger module, loaded at the call so that ledger_core stays out of hook processes."""
    return import_module(f"scripts.swarm_ledger.{name}")


def chunk(text: str, lines: str, margin: int = MARGIN) -> str:
    start, end = _ledger("plan_ranges").bounds(lines)
    rows = text.splitlines()
    return "".join(f"{row}\n" for row in rows[max(1, start - margin) - 1 : min(len(rows), end + margin)])


def exact(doc: dict[str, Any], task: dict[str, Any], load: Callable[[str, str], bytes] | None = None) -> str:
    phase = _phase(doc, task.get("phase")) or {}
    source = _ledger("plan_packages").text() if _packaged(phase, task) else _stored(doc, phase, task, load)
    text = chunk(source, task["plan_lines"], margin=0)
    if not text.strip():
        raise ValueError(f"plan lines {task['plan_lines']} hold no text")
    return text


def numbered(text: str, lines: str) -> list[tuple[int, str]]:
    start = _ledger("plan_ranges").bounds(lines)[0]
    return [(number, row.strip()) for number, row in enumerate(text.splitlines(), start) if row.strip()]


def section(source: str, anchor: str, printed: set[int] | None = None) -> str:
    entries = [entry for entry in _ledger("plan_ranges").sections(source) if entry[1] or entry[2].strip()]
    tag = f'<a id="{anchor}"></a>'
    heading = next(
        (i + 1 for i, (_, d, line) in enumerate(entries[:-1]) if not d and line.strip() == tag and entries[i + 1][1]),
        None,
    )
    if heading is None:
        return ""
    first, depth, _ = entries[heading]
    stop = next((n - 1 for n, d, _ in entries[heading + 1 :] if 0 < d <= depth), None)
    rows = source.splitlines()[first - 1 : stop]
    while rows and (not rows[-1].strip() or ANCHOR.fullmatch(rows[-1].strip())):
        rows.pop()
    if printed is None:
        return "".join(f"{row}\n" for row in rows)
    remaining = "".join(f"{row}\n" for n, row in enumerate(rows, first) if n not in printed)
    printed.update(range(first, first + len(rows)))
    return remaining


def linked(source: str, lines: str, margin: int = 0) -> str:
    start, end = _ledger("plan_ranges").bounds(lines)
    rows = source.splitlines()[start - 1 : end]
    tags = {row.strip() for row in rows}
    anchors = dict.fromkeys(a for row in rows for a in LINK.findall(row) if f'<a id="{a}"></a>' not in tags)
    printed = set(range(start - margin, end + margin + 1))
    return "".join(f"\n{case}" for anchor in anchors if (case := section(source, anchor, printed)))


def pointer(task: dict) -> str:
    if not task.get("plan_lines"):
        return ""
    whole = f"; add --phase {task['phase']} for the whole phase" if task.get("phase") else ""
    return (
        f"Plan: run {COMMAND} to read only your slice of the plan, lines {task['plan_lines']} "
        f"with ten lines of margin each side{whole}."
    )


def _lead(task: dict) -> str:
    return task.get("merged_into") or task["id"]


def sharers(doc: dict[str, Any], task: dict[str, Any]) -> list[str]:
    if not task.get("plan_lines"):
        return []
    tasks: list[dict[str, Any]] = doc.get("tasks") or []
    held = _document(doc, task)
    return [
        str(other["id"])
        for other in tasks
        if other["id"] != task["id"]
        and other.get("state") != "done"
        and other.get("plan_lines") == task["plan_lines"]
        and (other.get("phase") or "") == (task.get("phase") or "")
        and _document(doc, other) == held
        and _lead(other) != _lead(task)
    ]


def moves_plan(doc: dict[str, Any], task: dict[str, Any], after: dict[str, Any]) -> bool:
    """True when a write leaves the task's lines counting in another plan than before."""
    return _document(doc, after) != _document(doc, task)


def published_link(doc: dict[str, Any], link: str) -> str:
    """The link when it names a published plan, else empty: such a task counts in its phase's plan."""
    return link if _plan_of(doc, link) else ""


def _document(doc: dict[str, Any], task: dict[str, Any]) -> str:
    """The plan a task's lines count in: its slice's plan, which a republish moves while the task's link stays, else the
    plan its own link names, else its phase's plan."""
    if held := str(task.get("slice") or ""):
        return f"plans/{held.removeprefix('slices/').partition('.')[0]}"
    link = str(task.get("plan_url") or "")
    if own := _plan_of(doc, link):
        return own
    if not task.get("phase"):
        return link
    phase: dict[str, Any] = _phase(doc, task["phase"]) or {}
    ref: dict[str, str] = phase.get("plan_ref") or {}
    return str(
        phase.get("plan") or _plan_of(doc, ref.get("artifact", "")) or _plan_of(doc, str(phase.get("plan_url") or ""))
    )


def _plan_of(doc: dict[str, Any], link: str) -> str:
    rows: list[dict[str, Any]] = doc.get("plans") or []
    return next((f"plans/{row['id']}" for row in rows if link and link in (row.get("url"), row.get("artifact"))), "")


def own_rows(text: str, lines: str, task: dict) -> list[tuple[int, str]]:
    named = re.compile(rf"{re.escape(task['id'])}(?![\w.-])")
    title = task.get("title", "").strip().casefold()
    start = _ledger("plan_ranges").bounds(lines)[0]
    run: list[tuple[int, str]] = []
    for number, row in enumerate(text.splitlines(), start):
        cell = MARKER.sub("", row.strip().strip("|").split("|")[0].strip())
        if named.match(cell) or (title and cell.casefold() == title):
            if run and number != run[-1][0] + 1:
                break
            run.append((number, row))
    return run


def scoped(doc: dict, task: dict, part: dict) -> dict:
    others = sharers(doc, task)
    if not others or not isinstance(part.get("plan_chunk"), str):
        return part
    shared = f"plan lines {part['plan_lines']} are shared with tasks {', '.join(others)}"
    rows = own_rows(part["plan_chunk"], part["plan_lines"], task)
    if not rows:
        return {"shared_slice": f"{shared}, and no row names this task, so none of them is its scope"}
    span = f"{rows[0][0]}-{rows[-1][0]}"
    return {
        "plan_lines": span,
        "plan_chunk": "".join(f"{row}\n" for _, row in rows),
        "shared_slice": f"{shared}; this task's scope is plan lines {span}, the rows that name it",
    }


def _sliced_task(doc: dict, slug: str, task_id: str | None) -> dict:
    task = next((t for t in doc.get("tasks", []) if t.get("id") == task_id), None)
    if task is None:
        raise ValueError(f"no task {task_id} in ledger {slug}")
    return task


def _phase(doc: dict, phase_id: str | None) -> dict | None:
    return next((p for p in doc.get("phases", []) if p.get("id") == phase_id), None)


def _url(phase: dict, task: dict) -> str:
    return task.get("plan_url") or phase.get("plan_url") or ""


def _packaged(phase: dict, task: dict) -> bool:
    linked = _ledger("plan_packages").linked
    return not phase.get("plan_ref") and bool(task) and linked(str(task.get("plan_slice")), _url(phase, task))


def _own_ref(doc: Mapping[str, Any], phase: Mapping[str, Any], task: Mapping[str, Any]) -> dict[str, str] | None:
    link = task.get("plan_url")
    if not link or link == phase.get("plan_url"):
        return None
    rows: list[dict[str, Any]] = doc.get("plans") or []
    artifact = next(
        (str(row["artifact"]) for row in rows if row.get("artifact") and link in (row.get("url"), row["artifact"])),
        None,
    )
    return {"artifact": artifact, "lines": str(task["plan_lines"])} if artifact else None


def _stored(
    doc: dict[str, Any], phase: dict[str, Any], task: dict[str, Any], load: Callable[[str, str], bytes] | None = None
) -> str:
    ref = _own_ref(doc, phase, task) or phase.get("plan_ref")
    if not ref and task and _url(phase, task):
        ref = {"artifact": _url(phase, task), "lines": task["plan_lines"]}
    if not ref:
        raise ValueError(f"phase {phase.get('id')} has no plan range")
    return _ledger("plan_ranges").stored_text(ref, doc, load)


def _unsliced(doc: dict[str, Any], task: dict[str, Any], cited: str, load: Callable[[str, str], bytes] | None) -> str:
    from scripts.plans import sections

    spec = f"This task has no plan lines; its description is the whole spec.\n\n{task.get('description', '')}\n"
    phase = _phase(doc, task.get("phase")) or {}
    if not sections.mentions(cited) or not (phase.get("plan_ref") or _url(phase, task)):
        return spec
    try:
        source = _stored(doc, phase, {**task, "plan_lines": "1-1"}, load)
    except ValueError as error:
        return f"{spec}\nThe sections this task names are not listed, its plan cannot be read: {error}\n"
    return spec + sections.names(source, cited)


def read(
    doc: dict[str, Any],
    slug: str,
    task_id: str | None,
    phase_id: str | None,
    load: Callable[[str, str], bytes] | None = None,
    section_number: str | None = None,
) -> str:
    from scripts.plans import sections

    task = {} if phase_id else _sliced_task(doc, slug, task_id)
    cited = f"{task.get('title', '')}\n{task.get('description', '')}"
    if not phase_id and not task.get("plan_lines") and section_number is None:
        return _unsliced(doc, task, cited, load)
    phase_id = phase_id or task.get("phase")
    phase = _phase(doc, phase_id) if phase_id else {}
    if phase is None:
        raise ValueError(f"no phase {phase_id} in ledger {slug}")
    packaged = _packaged(phase, task)
    if section_number is not None and not packaged and not (phase.get("plan_ref") or _url(phase, task)):
        raise ValueError(f"task {task_id} has no plan")
    source = (
        _ledger("plan_packages").text()
        if packaged
        else _stored(doc, phase, {**task, "plan_lines": task.get("plan_lines") or "1-1"}, load)
    )
    if section_number is not None:
        return sections.text(source, section_number)
    lines = task.get("plan_lines") or phase["plan_ref"]["lines"]
    if task.get("plan_slice"):
        lines = _ledger("plan_ranges").slice_lines(source, task["plan_slice"], f"1-{len(source.splitlines())}")
    named = sections.names(source, f"{cited}\n{chunk(source, lines, margin=0)}", lines) if task else ""
    if packaged:
        return _ledger("plan_packages").read(lines) + named
    whole = chunk(source, lines) + (linked(source, lines, margin=MARGIN) if task else "")
    part = scoped(doc, task, {"plan_lines": lines, "plan_chunk": chunk(source, lines, margin=0)}) if task else {}
    if "shared_slice" not in part:
        return whole + named
    scope = part.get("plan_chunk", f"{task.get('description', '')}\n")
    rest = _without(source, lines, part.get("plan_lines")) + linked(source, lines, margin=MARGIN)
    return f"Scope: {part['shared_slice']}.\n{scope}\nContext only, not scope:\n{rest}{named}"


def _without(source: str, lines: str, own: str | None) -> str:
    start, end = _ledger("plan_ranges").bounds(lines)
    skip = _ledger("plan_ranges").bounds(own) if own else None
    return "".join(
        f"{row}\n"
        for number, row in enumerate(source.splitlines(), 1)
        if start - MARGIN <= number <= end + MARGIN and not (skip and skip[0] <= number <= skip[1])
    )


def _hosted(slug: str, keys: tuple) -> dict | None:
    from scripts.swarm_ledger import ledger

    try:
        return {key: ledger.resource(slug, key, collection=True) for key in keys}
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return None


def _served(env, slug: str, file_id: str) -> bytes:
    from scripts.swarm_ledger import ledger, ledger_link

    request = urllib.request.Request(f"{ledger_link.base(env)}/artifacts/{slug}/{file_id}")
    try:
        with ledger_link.urlopen(request, ledger.REQUEST_TIMEOUT, env) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        raise ValueError(f"no stored artifact {file_id}") from None


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="agentihooks plan", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    reader = sub.add_parser("read", help="print the task's plan chunk with ten lines of margin on each side")
    reader.add_argument("--task", help="task id; defaults to AGENTIHOOKS_SWARM_TASK")
    scope = reader.add_mutually_exclusive_group()
    scope.add_argument("--phase", help="print this phase's whole plan range instead")
    scope.add_argument("--section", help="print a numbered section of the task's own plan")
    reader.add_argument("--slug", help="ledger slug; defaults to AGENTIHOOKS_SWARM")
    args = parser.parse_args(argv)
    slug = args.slug or env.get("AGENTIHOOKS_SWARM")
    if not slug:
        raise SystemExit("plan read needs a swarm: pass --slug or run it inside a swarm session")
    task_id = None if args.phase else args.task or env.get("AGENTIHOOKS_SWARM_TASK", "")
    if task_id == "":
        raise SystemExit("plan read needs a task: pass --task or run it inside a swarm task session")
    own_task = env.get("AGENTIHOOKS_SWARM_TASK")
    if args.section is not None and own_task and (task_id != own_task or slug != env.get("AGENTIHOOKS_SWARM")):
        raise SystemExit(f"--section reads only the plan of this session's own task, {own_task}")
    from scripts.swarm_ledger import ledger_link
    from scripts.swarm_ledger.storage import read_ledger

    hosted = ledger_link.remote(env)
    keys = ("tasks", "phases", "artifacts", "plans")
    doc = _hosted(slug, keys) if hosted else read_ledger(_ledger("ledger_core").LEDGER_DIR, slug, *keys)
    if doc is None:
        raise SystemExit(f"no ledger {slug}")
    try:
        sys.stdout.write(
            read(doc, slug, task_id, args.phase, functools.partial(_served, env) if hosted else None, args.section)
        )
    except ValueError as error:
        raise SystemExit(str(error)) from None
    return 0
