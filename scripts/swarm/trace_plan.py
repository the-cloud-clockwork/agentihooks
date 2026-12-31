"""Trace plan: the classifier traces each piece of a task's plan to the task, its phase and the project intent.

plan.md in the task work folder holds one piece per line, `- what | area, area | why`. A piece the classifier finds
off intent is cut and, once the plan passes, filed as a ledger follow up. An area written `repo:path` belongs to that
repository, any other to the task's own, and each repository's slice is sized on its own; a plan that grows into a
new repository is traced whole. A new scope authorization asks every piece again but keeps a passed plan's size. A
plan with more than half its pieces cut, or a slice sized above one pull request, fails whole: it returns to the
planner once, then the task is blocked. The verdict lands in plan-verdict.json beside the plan. With no classifier
answer the verdict is unchecked, counted as fail-open.
"""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from hooks.classifier import ClassifierError, code_rules, decide, definitions, runner
from scripts.aicode_tokens import atomic_write
from scripts.gates import log as gate_log
from scripts.gates.base import Who
from scripts.swarm import naming
from scripts.swarm_ledger import ledger_comments

PLAN = "plan.md"
VERDICT = "plan-verdict.json"
PURPOSE = "trace-plan"
FORMAT = "one piece per line: - what | area, area | why"
SCOPE_MARK = "in scope:"
COVER_MARK = "covered:"
MAX_AUTHORIZATIONS = 5
MAX_PIECES = 100
RETURNS = 1
ONE_PR = 1
PASS, FAIL, UNCHECKED = "pass", "fail", "unchecked"
NO_ANSWER = "the classifier did not answer"
FAIL_KINDS = {"enforce": "deny", "observe": "observe"}
CLEARANCE = PurePosixPath("mutation-cleared.txt")
CLEARANCE_FOLDER = PurePosixPath("mutation-clearances")
FEATURE_MAP = PurePosixPath("feature-map.json")
REGISTRIES = (("tests",), ("feature-map.d",))
NAME = re.compile(r"[^\s`'\"(),;]+")
REPO_AREA = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*):.")
OWN_REPO = "the task's own repository"


@dataclass(frozen=True)
class TracePlan:
    name: str = "trace-plan"
    default_mode: str = "observe"


GATE = TracePlan()


@dataclass(frozen=True)
class Piece:
    what: str
    areas: tuple[str, ...]
    why: str
    repo: str = ""

    @property
    def key(self):
        return " | ".join((self.what, ", ".join(self.areas), self.why))


def followup_text(task_id, what):
    return f"Cut from the plan: {what}"


def _piece(line: str, number: int, task_id: str, task_ids: tuple | list) -> Piece:
    parts = [part.strip() for part in line[2:].split("|")]
    areas = tuple(area for area in (a.strip() for a in parts[1].split(",")) if area) if len(parts) == 3 else ()
    if len(parts) != 3 or not (parts[0] and areas and parts[2]):
        raise ValueError(f"plan line {number} is not a piece; write {FORMAT}")
    repos = {_repository(area) for area in areas}
    if len(repos) > 1:
        raise ValueError(f"plan line {number} names more than one repository; give each repository its own pieces")
    piece = Piece(parts[0], areas, parts[2], repos.pop())
    found = ledger_comments.problems(followup_text(task_id, piece.what), "item", task_ids=task_ids)
    if found:
        raise ValueError(
            f"plan line {number}: the ledger would refuse its follow up, write what in plain words: {'; '.join(found)}"
        )
    return piece


def _repository(area: str) -> str:
    named = REPO_AREA.match(area)
    return named[1] if named else ""


def repositories(pieces: list[Piece]) -> list[str]:
    """The repositories the pieces name, the task's own as an empty name, in order of first appearance."""
    return list(dict.fromkeys(piece.repo for piece in pieces))


def parse(text: str, task_id: str, task_ids: tuple[str, ...] | list[str] = ()) -> list[Piece]:
    pieces = [
        _piece(line, n, task_id, task_ids) for n, line in enumerate(text.splitlines(), 1) if line.startswith("- ")
    ]
    if not pieces:
        raise ValueError(f"the plan holds no pieces; write {FORMAT}")
    if len(pieces) > MAX_PIECES:
        raise ValueError(f"the plan holds {len(pieces)} pieces, at most {MAX_PIECES}")
    return pieces


def plan_hash(pieces: list[Piece], state: dict[str, Any]) -> str:
    inputs = [state.get("task", ""), state.get("task intent", ""), [piece.key for piece in pieces]]
    return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()


def intent(doc: dict[str, Any], task_id: str) -> dict[str, Any]:
    task = next((t for t in doc.get("tasks", []) if t.get("id") == task_id), {})
    phase = next((p for p in doc.get("phases", []) if p.get("id") == task.get("phase")), {})
    return {
        "project intent": doc.get("overview", ""),
        "phase": phase.get("title", ""),
        "phase intent": phase.get("description", ""),
        "task": task.get("title", ""),
        "task intent": task.get("description", ""),
        "task ids": [t["id"] for t in doc.get("tasks", [])],
        "scope authorizations": authorizations(task),
    }


def rulings(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the latest scope rulings among the comments of ``task``, in stored order."""
    found = [c for c in task.get("comments", []) if not c.get("deleted") and _authorizes(c)]
    return found[-MAX_AUTHORIZATIONS:]


def authorizations(task: dict[str, Any]) -> list[dict[str, str]]:
    return [{"id": c["id"], "by": c["by"], "text": c["text"]} for c in rulings(task)]


def _authorizes(comment: dict[str, Any]) -> bool:
    marked = comment["text"].lstrip().lower().startswith(SCOPE_MARK)
    return "relayed_by" in comment or (marked and rules(comment["by"]))


def rules(by: str) -> bool:
    return by == "operator" or by.startswith("master@") or naming.master_lane(by)


def coverage_rulings(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the rulings among the comments of ``task`` that its plan covers it: who, when it was made or amended,
    and the reason its marked line gives."""
    return [
        {"id": c["id"], "by": c["by"], "at": max(c.get("at") or 0, c.get("edited_at") or 0), "reason": reason}
        for c in task.get("comments", [])
        if not c.get("deleted") and rules(c["by"]) and (reason := _coverage_reason(c["text"]))
    ]


def _coverage_reason(text: str) -> str:
    lines = (line.strip() for line in text.splitlines())
    return next((line[len(COVER_MARK) :].strip() for line in lines if line.lower().startswith(COVER_MARK)), "")


def _ids(state):
    return [a["id"] for a in state.get("scope authorizations", [])]


def _covering(answers, covers, slot, covered):
    return next(
        (c["id"] for c in covers if c["slot"] == slot and answers[f"covers_{slot}_{c['grant']}"].noul >= covered),
        None,
    )


def _row(piece: Piece, probability: float | None, off_intent: float | None, authorized: str | None, named: str) -> dict:
    kept = _kept(_ruling(piece.areas, named) or authorized is not None, probability, off_intent)
    row = {"what": piece.what, "areas": list(piece.areas), "why": piece.why, "probability": probability, "kept": kept}
    return row | ({"repo": piece.repo} if piece.repo else {}) | ({"authorized": authorized} if authorized else {})


def _ruling(areas: tuple[str, ...], named: str) -> bool:
    """True when code keeps the piece whatever the classifier says: clearances, one changelog fragment, or regression
    test and feature map areas the task's recon plan names."""
    return (
        all(is_clearance(area) for area in areas)
        or (len(areas) == 1 and _changelog_fragment(areas[0]))
        or all(_registered(area, named) for area in areas)
    )


def _registered(area: str, named: str) -> bool:
    """True when area is a regression test or feature map area that a whole path in named, the recon plan's area
    text, names or sits under."""
    shown = _plain(area)
    path = PurePosixPath(shown)
    registry = path == FEATURE_MAP or path.parts[:1] in REGISTRIES
    names = {_plain(word.rstrip(".:")) for word in NAME.findall(named)}
    return registry and ".." not in path.parts and any(name == shown or name.startswith(f"{shown}/") for name in names)


def _plain(text: str) -> str:
    """text as a path inside its repository, without a leading repository name or ./"""
    repo = _repository(text)
    return PurePosixPath(text[len(repo) + 1 :] if repo else text).as_posix()


def _digest(named: str) -> str:
    return hashlib.sha256(named.encode()).hexdigest() if named else ""


def _kept(ruling, probability, off_intent) -> bool:
    return ruling or probability is None or probability >= off_intent


def _row_key(row):
    return Piece(row["what"], tuple(row["areas"]), row["why"]).key


def _known(previous: dict, pieces: list[Piece], ids: list[str], state: dict, recon: str) -> list[dict]:
    rows = previous.get("pieces") or []
    if len(rows) >= len(pieces) or previous.get("authorizations", []) != ids:
        return []
    return list(rows) if _passed_prefix(previous, pieces, state, recon) else []


def _passed_prefix(previous: dict, pieces: list[Piece], state: dict, recon: str) -> bool:
    """True when passed scope rows still prefix the plan under the same task, recon and repositories."""
    rows = previous.get("pieces") or []
    if previous.get("verdict") != PASS or previous.get("recon", "") != recon:
        return False
    head = pieces[: len(rows)]
    return (
        [_row_key(row) for row in rows] == [piece.key for piece in head]
        and previous.get("plan_hash") == plan_hash(head, state)
        and set(repositories(pieces)) == set(repositories(head))
    )


def _size_slots(previous: dict, pieces: list[Piece], state: dict, recon: str) -> tuple[list[int], bool]:
    before = [
        Piece(row["what"], tuple(row["areas"]), row["why"], row.get("repo", "")) for row in previous.get("pieces", [])
    ]
    if (
        previous.get("verdict") != PASS
        or previous.get("recon", "") != recon
        or previous.get("plan_hash") != plan_hash(before, state)
        or set(repositories(pieces)) != set(repositories(before))
    ):
        return list(range(len(pieces))), False
    known = {(piece.repo, piece.key) for piece in before}
    return [i for i, piece in enumerate(pieces) if (piece.repo, piece.key) not in known], True


def _params(
    fresh: list[Piece], start: int, sized: bool, ids: list[str], named: str, slots: list[int] | None = None
) -> dict:
    selected = [(start + i, piece) for i, piece in enumerate(fresh) if sized and (slots is None or start + i in slots)]
    return {
        "pieces": [
            {"slot": start + i, "number": start + i + 1, "what": piece.what, "ruling": _ruling(piece.areas, named)}
            for i, piece in enumerate(fresh)
        ],
        "covers": [
            {"slot": start + i, "number": start + i + 1, "what": piece.what, "grant": g, "id": auth}
            for i, piece in enumerate(fresh)
            if not _ruling(piece.areas, named)
            for g, auth in enumerate(ids)
        ],
        "sized": [
            {
                "repo": repo or OWN_REPO,
                "suffix": f"_{i}" if i else "",
                "numbers": [slot + 1 for slot, piece in selected if piece.repo == repo],
            }
            for i, repo in enumerate(repositories([piece for _, piece in selected]))
        ],
    }


def _size(answer, sizes):
    level = round(answer.score)
    return {"level": level, "name": sizes[level], "confidence": answer.confidence}


def failures(rows: list[dict], sizes: list[tuple[str, dict]], too_big: float) -> list[str]:
    reasons = []
    cut = sum(1 for row in rows if not row["kept"])
    if cut * 2 > len(rows):
        reasons.append(f"{cut} of {len(rows)} pieces are off the task intent, more than half")
    for repo, size in sizes:
        if size["level"] > ONE_PR and size["confidence"] >= too_big:
            where = f"the slice in {repo}" if len(sizes) > 1 else "the plan"
            reasons.append(
                f"{where} is sized {size['name']} at confidence {size['confidence']:.2f}, above one pull request"
            )
    return reasons


def _sizes(answers: dict, sized: list[dict], names: list[str]) -> list[tuple[str, dict]]:
    return [(item["repo"], _size(answers[f"size{item['suffix']}"], names)) for item in sized]


def _largest(sizes: list[tuple[str, dict]]) -> dict:
    return max((size for _, size in sizes), key=lambda size: (size["level"], size["confidence"]))


def _combined_sizes(previous: dict, pieces: list[Piece], sizes: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    stored = {
        row["repo"]: {key: value for key, value in row.items() if key != "repo"} for row in previous.get("sizes", [])
    }
    if not stored and previous.get("size"):
        stored[repositories(pieces)[0] or OWN_REPO] = previous["size"]
    for repo, size in sizes:
        stored[repo] = _largest([(repo, stored[repo]), (repo, size)]) if repo in stored else size
    return list(stored.items())


def _verdicts(definition: definitions.Definition, state: dict, params: dict, answers: dict) -> dict:
    off_intent = definition.thresholds["off_intent"]
    rows = [
        {
            "kept": _kept(
                piece["ruling"]
                or _covering(answers, params["covers"], piece["slot"], definition.thresholds["covered"]) is not None,
                answers[f"piece_{piece['slot']}"].noul,
                off_intent,
            )
        }
        for piece in params["pieces"]
        if params["pieces"][0]["slot"] == 0
    ]
    sizes = _sizes(answers, params["sized"], levels(definition))
    return {"verdict": FAIL if failures(rows, sizes, definition.thresholds["too_big_confidence"]) else PASS}


RULE = code_rules.CodeRule(code_rules.asked, _verdicts, {"verdict": (PASS, FAIL)}, {"verdict": FAIL})


def is_clearance(area: str) -> bool:
    path = PurePosixPath(area)
    return path == CLEARANCE or path == CLEARANCE_FOLDER or CLEARANCE_FOLDER in path.parents


def _changelog_fragment(area: str) -> bool:
    path = PurePosixPath(area)
    folder = path.parts[:1] == ("changelog.d",)
    return folder and (
        len(path.parts) == 1 or (len(path.parts) == 2 and path.suffix == ".md" and path.name != "README.md")
    )


def _source_areas(areas: tuple) -> list[str]:
    return [area for area in areas if PurePosixPath(area).parts[:1] != ("tests",) and not is_clearance(area)]


def trace(pieces: list[Piece], state: dict, previous: dict | None, now_ms: int | None = None, named: str = "") -> dict:
    previous, ids, recon = previous or {}, _ids(state), _digest(named)
    known = _known(previous, pieces, ids, state, recon)
    slots, reuse_size = _size_slots(previous, pieces, state, recon)
    start, fresh = len(known), pieces[len(known) :]
    wire = [
        {"piece": start + i + 1, "what": p.what, "areas": _source_areas(p.areas), "why": p.why}
        | ({"repo": p.repo} if p.repo else {})
        for i, p in enumerate(fresh)
    ]
    base = {
        "plan_hash": plan_hash(pieces, state),
        "failures": previous.get("failures", 0),
        "filed": list(previous.get("filed", [])),
        "accepted": list(previous.get("accepted", [])),
        "at": int(time.time() * 1000) if now_ms is None else now_ms,
        "authorizations": ids,
        "sizes": list(previous.get("sizes", [])) if reuse_size else [],
        "recon": recon,
    }
    params = _params(fresh, start, bool(slots), ids, named, slots)
    try:
        output = runner.run(PURPOSE, {**state, "pieces": wire}, params, decider=decide)
    except ClassifierError:
        rows = known + [_row(piece, None, None, None, named) for piece in fresh]
        return _record(UNCHECKED, rows, previous.get("size") if reuse_size else None, [NO_ANSWER], "", False, base)
    result, off_intent = output.raw, output.thresholds["off_intent"]
    rows = known + [
        _row(
            piece,
            result.answers[f"piece_{start + i}"].noul,
            off_intent,
            _covering(result.answers, params["covers"], start + i, output.thresholds["covered"]),
            named,
        )
        for i, piece in enumerate(fresh)
    ]
    sizes = _sizes(result.answers, params["sized"], levels(output.definition))
    reasons = failures([] if known else rows, sizes, output.thresholds["too_big_confidence"])
    verdict = FAIL if reasons else PASS
    base["failures"] += verdict == FAIL and previous.get("plan_hash") != base["plan_hash"]
    remembered = _combined_sizes(previous if reuse_size else {}, pieces, sizes)
    base["sizes"] = [{"repo": repo, **size} for repo, size in remembered] if len(remembered) > 1 else []
    size = _largest(remembered) if remembered else previous.get("size")
    return _record(verdict, rows, size, reasons, result.source, result.calibrated, base)


def _record(
    verdict: str, rows: list[dict], size: dict | None, reasons: list[str], source: str, calibrated: bool, base: dict
) -> dict:
    return (
        {
            "verdict": verdict,
            "plan_hash": base["plan_hash"],
            "pieces": rows,
            "size": size,
            "reasons": reasons,
            "source": source,
            "calibrated": calibrated,
            "failures": base["failures"],
            "filed": base["filed"],
            "accepted": base["accepted"],
            "at": base["at"],
        }
        | ({"sizes": base["sizes"]} if base["sizes"] else {})
        | ({"authorizations": base["authorizations"]} if base["authorizations"] else {})
        | ({"recon": base["recon"]} if base["recon"] else {})
    )


def load(folder):
    try:
        record = json.loads((folder / VERDICT).read_text())
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def save(folder: Path, record: dict[str, Any]) -> None:
    atomic_write(folder / VERDICT, json.dumps(record).encode(), 0o600)


def cut_id(who, key):
    digest = hashlib.sha256("\n".join((who.swarm, who.task, key)).encode()).hexdigest()
    return f"cut-{digest[:16]}"


def _log(record, who, mode, home):
    if record["verdict"] == UNCHECKED:
        gate_log.append(who.swarm, gate_log.Row.of(GATE.name, "fail-open", who, reason=NO_ANSWER), home)
    elif record["verdict"] == FAIL and mode in FAIL_KINDS:
        reason = " and ".join(record["reasons"])
        gate_log.append(who.swarm, gate_log.Row.of(GATE.name, FAIL_KINDS[mode], who, reason=reason), home)


def _legacy_filed(record: dict[str, Any], key: str, text: str, ledger: Any, who: Who) -> bool:
    return key in record["filed"] and {"text": text} in ledger.listed(who.swarm, "followups", ("text",))


def _file_cuts(folder, record, ledger, who, home):
    accepted = record.setdefault("accepted", [])
    for row in record["pieces"]:
        key, text = _row_key(row), followup_text(who.task, row["what"])
        if row["kept"] or key in accepted:
            continue
        if not _legacy_filed(record, key, text, ledger, who):
            if not ledger.followup_once(who.swarm, text, who.name, cut_id(who, key)):
                continue
            gate_log.append(who.swarm, gate_log.Row.of(GATE.name, "count", who, reason=f"cut: {row['what']}"), home)
        accepted.append(key)
        save(folder, record)


def _read(folder, who, state):
    try:
        text = (folder / PLAN).read_text()
    except OSError:
        raise ValueError(f"write the plan first: {folder / PLAN}, {FORMAT}") from None
    return parse(text, who.task, state.get("task ids", ()))


def run(
    folder: Path,
    state: dict[str, Any],
    ledger: Any,
    who: Who,
    mode: str,
    home: Path | str | None = None,
    now_ms: int | None = None,
) -> tuple[dict[str, Any], bool]:
    """Trace the plan in folder; returns the verdict record and whether the task must be blocked."""
    from scripts.gates import recon

    try:
        pieces = _read(folder, who, state)
    except ValueError as exc:
        if mode in FAIL_KINDS:
            gate_log.append(who.swarm, gate_log.Row.of(GATE.name, FAIL_KINDS[mode], who, reason=str(exc)), home)
        raise
    record, block, named = load(folder), False, recon.named(folder)
    changed = record.get("plan_hash") != plan_hash(pieces, state) or record.get("authorizations", []) != _ids(state)
    if changed or record.get("recon", "") != _digest(named) or record.get("verdict") == UNCHECKED:
        record = trace(pieces, state, record, now_ms, named)
        _log(record, who, mode, home)
        save(folder, record)
        block = record["verdict"] == FAIL and record["failures"] > RETURNS and mode == "enforce"
    if record["verdict"] == PASS:
        _file_cuts(folder, record, ledger, who, home)
    return record, block


def block_note(record):
    return f"Blocked by the plan trace after {record['failures']} failed plans: {' and '.join(record['reasons'])}"


def report(task_id: str, record: dict[str, Any], block: bool) -> dict[str, Any]:
    if block:
        step = "stop now; the plan failed twice and the task is blocked"
    elif record["verdict"] == FAIL:
        step = f"revise plan.md and run trace-plan again: {' and '.join(record['reasons'])}"
    elif record["verdict"] == UNCHECKED:
        step = (
            f"{NO_ANSWER}; unchecked is no verdict; edits are allowed and counted, run trace-plan again before landing"
        )
    else:
        step = "edit only inside the kept pieces' areas; each cut piece is a ledger follow up"
    return {
        "task": task_id,
        "verdict": record["verdict"],
        "kept": [row["what"] for row in record["pieces"] if row["kept"]],
        "cut": [row["what"] for row in record["pieces"] if not row["kept"]],
        "authorized": [
            {"what": row["what"], "authorization": row["authorized"]} for row in record["pieces"] if "authorized" in row
        ],
        "reasons": record["reasons"],
        "next": step,
    }


def levels(definition: definitions.Definition) -> list[str]:
    return next(spec.question.levels for spec in definition.questions if spec.name == "size")


def __getattr__(name):
    if name == "SIZES":
        return levels(definitions.load(PURPOSE))
    raise AttributeError(name)
