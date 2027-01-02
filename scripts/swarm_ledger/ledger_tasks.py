"""Swarm tasks: claimable units of work under a phase, each in the eng or ci lane."""

import re
from pathlib import Path
from typing import Any, TypeGuard

from scripts.forge.remote import CHANGE_LINK
from scripts.swarm_ledger import (
    ledger_comments,
    ledger_kinds,
    ledger_plans,
    ledger_rank,
    ledger_refuted,
    ledger_swarm_lane,
    merge_hold,
    ports,
    task_dependencies,
)
from scripts.swarm_ledger.op_context import OpContext

AUTHOR_RE = re.compile(r"^[A-Za-z][\w.@-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,63}$")
ITEM_RE = re.compile(r"^tasks/[^/]+$")
MINTED_RE = re.compile(r"t(\d+)")
SLAVE_LANE = "slave"
LANES = ("eng", "ci", "plan", "review", SLAVE_LANE)
PAIRED_LANES = ("plan", "review")
STATES = ("open", "claimed", "blocked", "pr", "done")
UPDATABLE = (
    "state",
    "claimed_by",
    "issue_url",
    "pr_url",
    "pr_number",
    "pr_head",
    "description",
    "depends_on",
    "territory",
    "lane",
    "kind",
    "contract",
    "proof",
    "workspace",
    "awaiting",
    "artifact",
    "profile",
    "plan_url",
    "plan_slice",
    "rank",
    "branch",
    "branch_repo",
    "repositories",
    "repository_branches",
    "stacked_base",
    "parked_on",
    "parked_repos",
    "overlays",
    "difficulty",
    "difficulty_source",
    "difficulty_confidence",
    "phase",
    "slice",
    "follow_up",
    "split_pulls",
    "pull_scopes",
    "workstation",
    "requires_harness",
    "needs",
    "covers_job",
    "doc_items",
    "repository_ids",
    "seams",
    "intended_files",
    "watchdog",
    "swarm_lane",
    "merge_hold",
    "merge_release",
    "recovery",
    "review_rounds",
    "review_reader_launches",
    "review_readers",
    "pending_scope",
    "pending_comments",
    "pending_release",
    "batching_oversize",
    "change",
    "repairs",
    "fresh_check",
)
CLASS_FIELDS = ("change", "repairs", "fresh_check")
BOOL_FIELDS = ("artifact", "follow_up", "critical", "workstation")
HARNESSES = ("", "claude", "codex")
DIFFICULTIES = ("S", "M", "L")
DIFFICULTY_SOURCES = ("operator", "rule", "classifier", "default")
DIFFICULTY_FIELDS = ("difficulty", "difficulty_source", "difficulty_confidence")
NUMBER_FIELDS = ("difficulty_confidence", "pr_number", "swarm_lane")
MATCHED: dict[str, Any] = {
    "claimed_by": "",
    "claim_generation": 0,
    "pr_url": "",
    "awaiting": "",
    "difficulty": "",
    "group_members": [],
    "review_readers": [],
    "review_rounds": {},
    "review_reader_launches": {},
    "pending_scope": [],
    "pending_comments": {},
    "pending_release": {},
}
LIST_FIELDS = (
    "depends_on",
    "territory",
    "parked_on",
    "parked_repos",
    "overlays",
    "split_pulls",
    "repositories",
    "needs",
    "doc_items",
    "repository_ids",
    "seams",
    "intended_files",
    "review_readers",
    "pending_scope",
)
OVERLAY_CAP = 3
BRANCH_RE = re.compile(r"^(?!-)\S*$")
COMMIT_RE = re.compile(r"^([0-9a-f]{7,64})?$")
OBJECT_FIELDS = (
    "contract",
    "proof",
    "recovery",
    "repository_branches",
    "pull_scopes",
    "watchdog",
    "review_rounds",
    "review_reader_launches",
    "pending_comments",
    "pending_release",
    "batching_oversize",
    "merge_release",
)
MASTER_RECORDS = frozenset({"batching_oversize"})
PULL_SCOPE_KINDS = ("stage", "prerequisite")
URL_FIELDS = ("issue_url", "pr_url", "plan_url")
URL_RE = re.compile(r"^https?://[^\s]+$")
OPS = ("task_add", "task_update")
PARENT_FIELDS = {"slice", "phase", "plan_slice", "plan_lines"}
WORKER_LANES = ("eng", "ci")
EXPERT_LANE = "expert"
SLAVE_CLAIMS = "the slave lane holds a task for a slave seat, so only a slave agent claims it"
INSIDE = (
    "an expert works one mission to its end: do the work inside the mission or ask the master with agentihooks msg send"
)
SWARM = "swarm"
RANK_AUTHORS = ("operator", SWARM, "dispatcher")
RANK_LANES = ("master", "dispatch")
QUOTED = "task_update takes quote, the operator's words, only with a rank"
GENERATION = "claim_generation"
ADVANCED = (
    "claim_generation may be set only on a task if_state names open and if_match names unclaimed, "
    "to one above the claim_generation if_match names"
)
UNRELAYED_TASK = "a rank relay refused: the task does not exist"
UNRELAYED_ROLE = (
    "a rank relay refused: {by} is not the ledger's orchestrator; only the master relays the operator's rank, "
    "anyone else sets the rank without a quote"
)
UNRELAYED_WORDS = (
    "a rank relay refused: the quote is not at least three of the operator's exact words the hooks recorded "
    "in a master or planner session of this swarm: quote his exact words or set the rank without a quote"
)
UNRELAYED_RANK = (
    "a rank relay refused: the operator's quoted words do not name the rank {rank}: quote words that say it "
    "or set the rank without a quote"
)
PROPOSE = 'propose the work with agentihooks ledger followup add "<plain words>" and the master decides'
PUBLISH = (
    "publish the plan with agentihooks ledger publish-plan <file> --phase <phase id>, then link each task with "
    "task set <id> plan_url=<link>"
)


class TaskUpdateRefusal(ValueError):
    def __init__(self, reason: str, holder: str) -> None:
        super().__init__(reason)
        self.holder = holder


def check_lane(task: dict) -> None:
    if task.get("lane", "eng") not in LANES:
        raise ValueError(f"lane must be one of {LANES}")
    for paired in PAIRED_LANES:
        if (ledger_kinds.kind(task) == paired) != (task.get("lane", "eng") == paired):
            raise ValueError(
                f"{paired} tasks must use the {paired} lane, and the {paired} lane accepts only {paired} tasks"
            )
    claimant = task.get("claimed_by")
    if claimant and task.get("lane") == SLAVE_LANE and ports.swarm().naming.lane_of(claimant) != SLAVE_LANE:
        raise ValueError(SLAVE_CLAIMS)


def check(op: dict[str, Any]) -> None:
    by = op.get("by")
    if not isinstance(by, str) or not AUTHOR_RE.match(by) or by == "operator":
        raise ValueError("task ops need `by`, an agent name other than operator")
    if op["op"] == "task_add":
        if (
            not isinstance(op.get("task"), str)
            or not ID_RE.match(op["task"])
            or not isinstance(op.get("title"), str)
            or not op["title"].strip()
        ):
            raise ValueError("task_add needs task <id> and title")
        if op.get("lane") not in LANES:
            raise ValueError(f"lane must be one of {LANES}")
        if not all(isinstance(op.get(key, ""), str) for key in ("phase", "description", "workspace", "slice")):
            raise ValueError("phase, description, workspace and slice must be strings")
        if "not_duplicate" in op and not (isinstance(op["not_duplicate"], str) and op["not_duplicate"].strip()):
            raise ValueError("not_duplicate must say in plain words why the task differs from the one it resembles")
        if not isinstance(op.get("covers_job", ""), str):
            raise ValueError("covers_job must be a string naming the failed dev job the task covers")
        check_filing_quote(op)
        check_lists(op)
        check_bools(op)
        check_critical(op)
        check_profile(op)
        check_requires_harness(op)
        check_urls(op)
        check_rank(op)
        ledger_swarm_lane.check_fields(op)
        check_difficulty(op)
        ledger_kinds.check(op)
        ports.swarm().change_class.check(op)
        merge_hold.check(op)
        check_lane(op)
        gain = op.get("gain", 0)
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or gain < 0:
            raise ValueError("gain must be a nonnegative number")
        ledger_comments.check(op["title"], "item", by=by)
        return
    fields = op.get("fields")
    if not ITEM_RE.match(str(op.get("item"))) or not isinstance(fields, dict) or not fields:
        raise ValueError("task_update needs item tasks/<id> and fields")
    _check_oversize(by, fields)
    check_difficulty(fields)
    merge_hold.check(fields)
    typed = LIST_FIELDS + OBJECT_FIELDS + BOOL_FIELDS + NUMBER_FIELDS + (GENERATION,)
    strings = {k: v for k, v in fields.items() if k not in typed}
    if set(fields) - {*UPDATABLE, GENERATION} or not all(isinstance(v, str) for v in strings.values()):
        raise ValueError(
            f"task_update may set only {UPDATABLE}, as strings, {LIST_FIELDS} as lists or {OBJECT_FIELDS} as objects"
        )
    if "state" in fields and fields["state"] not in STATES:
        raise ValueError(f"state must be one of {STATES}")
    check_guards(op)
    check_generation(op)
    check_quote(op)
    check_lists(fields)
    ports.swarm().delivery_scope.check_release_writer(by, fields)
    check_review_rounds(fields)
    check_stack(fields)
    check_confirmed_pull(fields)
    check_bools(fields)
    check_profile(fields)
    check_requires_harness(fields)
    check_urls(fields)
    check_rank(fields)
    ledger_swarm_lane.check_fields(fields)
    ledger_kinds.check(fields)
    ports.swarm().change_class.check(fields)


def _check_oversize(by: str, fields: dict[str, Any]) -> None:
    if "batching_oversize" not in fields:
        return
    delivery_batching = ports.swarm().delivery_batching

    value = fields["batching_oversize"]
    if not isinstance(value, dict):
        raise ValueError("over cap admission decision must be an object")
    decision: dict[str, Any] = {**value}
    if not by.startswith("master@") or decision.get("approved_by") != by:
        raise ValueError("only the current master may record an over cap admission decision")
    files = decision.get("files")
    if type(files) is not int or not delivery_batching.oversize(fields, str(decision.get("head")), files, {by}):
        raise ValueError("over cap admission needs the exact head, its changed file count and master approval")


def check_guards(op: dict) -> None:
    if not isinstance(op.get("if_plan_lines_missing", False), bool):
        raise ValueError("if_plan_lines_missing must be a boolean")
    if "merge" in op and (op["merge"] != ["proof"] or "proof" not in op["fields"]):
        raise ValueError('merge must be ["proof"], beside the proof fields it keeps the saved ones with')
    guard = op.get("if_state", [])
    if not isinstance(guard, list) or not all(state in STATES for state in guard):
        raise ValueError(f"if_state must be a list of states from {STATES}")
    expected = op.get("if_match", {})
    if not isinstance(expected, dict) or set(expected) - set(MATCHED):
        raise ValueError("if_match must contain task ownership fields")
    if any(not isinstance(value, str) for key, value in expected.items() if isinstance(MATCHED[key], str)):
        raise ValueError("if_match ownership fields must be strings")
    generation = expected.get("claim_generation", 0)
    if type(generation) is not int or generation < 0:
        raise ValueError("if_match claim_generation must be a nonnegative integer")
    members = expected.get("group_members", [])
    if not isinstance(members, list) or not all(isinstance(m, str) and ID_RE.match(m) for m in members):
        raise ValueError("if_match group_members must list task ids")
    check_review_guards(expected)
    check_pending_guards(expected)


def check_generation(op: dict[str, Any]) -> None:
    """A task update sets the claim generation only on an open task its guard names unclaimed, and only one above
    the claim generation its if_match names, so an offer that dead lettered unclaimed retires its claim key without a
    change of claimant and never strands a holder's claim."""
    if GENERATION not in op["fields"]:
        return
    expected = op.get("if_match", {})
    value, guard = op["fields"][GENERATION], expected.get(GENERATION)
    unclaimed = op.get("if_state") == ["open"] and expected.get("claimed_by") == ""
    if not unclaimed or type(value) is not int or type(guard) is not int or value != guard + 1:
        raise ValueError(ADVANCED)


def _guarded(task: dict[str, Any], op: dict[str, Any]) -> bool:
    expected = op.get("if_match", {})
    return (bool(op.get("if_state")) and task.get("state", "open") not in op["if_state"]) or any(
        task.get(key, MATCHED[key]) != value for key, value in expected.items()
    )


def check_filing_quote(op: dict[str, Any]) -> None:
    if "quote" in op and not (isinstance(op["quote"], str) and op["quote"].strip()):
        raise ValueError("task_add quote must be the operator words as nonempty text")


def check_critical(op: dict[str, Any]) -> None:
    if op.get("critical") and not op.get("follow_up"):
        raise ValueError("task_add critical applies only to a follow up task")


def check_quote(op: dict) -> None:
    if "quote" not in op:
        return
    quote = op["quote"]
    if not isinstance(quote, str) or not quote.strip() or set(op["fields"]) != {"rank"}:
        raise ValueError(QUOTED)


def check_stack(fields):
    if "branch" in fields and not (isinstance(fields["branch"], str) and BRANCH_RE.match(fields["branch"])):
        raise ValueError("branch must be a git branch name, or empty to clear it")
    if "branch_repo" in fields and not BRANCH_RE.match(fields["branch_repo"]):
        raise ValueError("branch_repo must be a repository url or path, or empty to clear it")
    if not all(BRANCH_RE.match(repo) for repo in fields.get("parked_repos", [])):
        raise ValueError("parked_repos must list repository urls or paths")
    base = fields.get("stacked_base", "")
    if not (isinstance(base, str) and COMMIT_RE.match(base)):
        raise ValueError("stacked_base must be a lowercase commit hash of 7 to 64 characters, or empty to clear it")
    if not all(ID_RE.match(task_id) for task_id in fields.get("parked_on", [])):
        raise ValueError("parked_on must list task ids")


def check_confirmed_pull(fields: dict[str, Any]) -> None:
    """Refuse a confirmed pull request number that is not a positive integer or a head that is not a commit hash."""
    if "pr_number" in fields and (type(fields["pr_number"]) is not int or fields["pr_number"] < 1):
        raise ValueError("pr_number must be a positive integer")
    head = fields.get("pr_head", "")
    if not (isinstance(head, str) and COMMIT_RE.fullmatch(head)):
        raise ValueError("pr_head must be a lowercase commit hash of 7 to 64 characters, or empty to clear it")


def check_rank(fields):
    if "rank" in fields:
        ledger_rank.canonical(fields["rank"])


def check_difficulty(fields):
    if not set(DIFFICULTY_FIELDS) & set(fields):
        return
    if "difficulty" not in fields:
        raise ValueError("difficulty_source and difficulty_confidence come with a difficulty")
    fields = sized(fields)
    if fields["difficulty"] not in DIFFICULTIES:
        raise ValueError(f"difficulty must be one of {DIFFICULTIES}")
    if fields["difficulty_source"] not in DIFFICULTY_SOURCES:
        raise ValueError(f"difficulty_source must be one of {DIFFICULTY_SOURCES}")
    confidence = fields["difficulty_confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        raise ValueError("difficulty_confidence must be a number from 0 to 1")


def sized(fields):
    if "difficulty" not in fields:
        return fields
    return {"difficulty_source": "operator", "difficulty_confidence": 1.0, **fields}


def check_repository_branches(fields: dict) -> None:
    branches = fields.get("repository_branches", {})
    if not isinstance(branches, dict) or not all(
        isinstance(repo, str)
        and Path(repo).is_absolute()
        and isinstance(branch, str)
        and branch
        and BRANCH_RE.match(branch)
        for repo, branch in branches.items()
    ):
        raise ValueError("repository_branches must map absolute local repository paths to branch names")


def check_pull_scopes(fields: dict) -> None:
    scopes = fields.get("pull_scopes", {})
    if not isinstance(scopes, dict) or not all(
        CHANGE_LINK.fullmatch(url)
        and isinstance(declared, dict)
        and set(declared) == {"kind", "scope"}
        and declared["kind"] in PULL_SCOPE_KINDS
        and isinstance(declared["scope"], str)
        and declared["scope"].strip()
        for url, declared in scopes.items()
    ):
        raise ValueError(
            "pull_scopes must map pull request URLs to a kind, stage or prerequisite, and a nonempty scope"
        )


def check_lists(fields: dict[str, Any]) -> None:
    delivery_relations = ports.swarm().delivery_relations

    check_repository_branches(fields)
    check_pull_scopes(fields)
    check_pending_comments(fields)
    ports.swarm().delivery_scope.check_pending_scope(fields)
    for key in (field for field in LIST_FIELDS if field != "pending_scope"):
        value = fields.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise ValueError(f"{key} must be a list of nonempty strings")
    delivery_relations.validate(fields)
    if not all(Path(repo).is_absolute() for repo in fields.get("repositories", [])):
        raise ValueError("repositories must list absolute local repository paths")
    if len(set(fields.get("overlays", []))) > OVERLAY_CAP:
        raise ValueError(f"overlays lists at most {OVERLAY_CAP} overlay names")


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded JSON value is an object."""
    return isinstance(value, dict)


def _listed(value: object) -> TypeGuard[list[object]]:
    """Whether a decoded JSON value is an array."""
    return isinstance(value, list)


def _names(value: object) -> bool:
    """Whether a decoded JSON value lists nonempty strings."""
    return _listed(value) and all(isinstance(name, str) and name.strip() for name in value)


def _rounds(value: object) -> bool:
    """Whether a decoded JSON value maps round counter names to the stamps of the rounds spent on each."""
    return _mapping(value) and all(name and _names(stamps) for name, stamps in value.items())


def check_review_rounds(fields: dict[str, Any]) -> None:
    """Refuse review rounds that are not round counter names mapped to the stamps of the rounds spent on each."""
    if not _rounds(fields.get("review_rounds", {})):
        raise ValueError("review_rounds must map round counter names to lists of round stamps")
    if not _rounds(fields.get("review_reader_launches", {})):
        raise ValueError("review_reader_launches must map reader names to lists of launch ids")


def check_pending_comments(fields: dict[str, Any]) -> None:
    ports.swarm().delivery_scope.check_pending_comments(fields)


def check_review_guards(expected: dict[str, Any]) -> None:
    """Refuse an if_match on review readers or review rounds in any shape other than the one the field holds."""
    if not _names(expected.get("review_readers", [])):
        raise ValueError("if_match review_readers must list reader names")
    if not _rounds(expected.get("review_rounds", {})):
        raise ValueError("if_match review_rounds must map round counter names to lists of round stamps")
    if not _rounds(expected.get("review_reader_launches", {})):
        raise ValueError("if_match review_reader_launches must map reader names to lists of launch ids")


def check_pending_guards(expected: dict[str, Any]) -> None:
    ports.swarm().delivery_scope.check_pending_guards(expected)


def check_bools(fields: dict[str, Any]) -> None:
    for key in BOOL_FIELDS:
        if key in fields and not isinstance(fields[key], bool):
            raise ValueError(f"{key} must be true or false")


def check_profile(fields: dict[str, Any]) -> None:
    if "profile" in fields and not (
        fields["profile"] == "" or isinstance(fields["profile"], str) and ID_RE.match(fields["profile"])
    ):
        raise ValueError("profile must be a profile name such as frontend, or empty for the lane profile")


def check_requires_harness(fields: dict[str, Any]) -> None:
    if fields.get("requires_harness", "") not in HARNESSES:
        raise ValueError("requires_harness must be claude or codex, or empty for any harness")


def check_urls(fields):
    for key in URL_FIELDS:
        if fields.get(key) and not URL_RE.match(fields[key]):
            raise ValueError(f"{key} must be an http or https link")


def check_task(task: dict[str, Any]) -> None:
    """Rules a task obeys however it arrives: op, seed edit or new ledger."""
    if task.get("lane", "eng") not in LANES:
        raise ValueError(f"tasks/{task.get('id')}/lane must be one of {LANES}")
    if task.get("state", "open") not in STATES:
        raise ValueError(f"tasks/{task.get('id')}/state must be one of {STATES}")
    check_lists(task)
    check_stack(task)
    check_urls(task)
    check_profile(task)
    check_requires_harness(task)
    check_rank(task)
    ledger_swarm_lane.check_fields(task)
    check_difficulty(task)
    ledger_kinds.check(task)
    check_lane(task)
    ledger_refuted.check(task)
    if task.get("state") == "done" and ledger_kinds.unmet(task):
        raise ValueError(f"tasks/{task.get('id')} is done without its proof: {', '.join(ledger_kinds.unmet(task))}")


def _add(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    sent, op = op, ledger_plans.with_slice(doc, ledger_plans.with_plan_slice(doc, op))
    tasks = doc.setdefault("tasks", [])
    if taken := next((t for t in tasks if t["id"] == op["task"]), None):
        ctx.refused.append(
            f'task {taken["id"]} already exists as "{taken["title"]}" ({taken.get("state", "open")}): '
            "pick another id, or pass - as the id to mint one"
        )
        return False
    if not _known(tasks, op.get("depends_on", [])):
        missing = sorted(set(op["depends_on"]) - {t["id"] for t in tasks})
        ctx.refused.append(f"task {op['task']} depends on unknown tasks: {', '.join(missing)}")
        return False
    appended = {p["id"] for p in doc.get("phases", []) if p.get("added_by") == op["by"]}
    if refusal := (
        add_refusal(tasks, op, appended)
        or ("rank" in op and rank_refusal(op["by"]))
        or ("swarm_lane" in op and rank_refusal(op["by"], "swarm_lane"))
        or follow_up_refusal(op)
        or unsliced_refusal(doc, op, op["by"])
        or class_refusal({}, {key: op[key] for key in CLASS_FIELDS if key in op}, op["by"], doc)
    ):
        ctx.refused.append(refusal)
        return False
    task = {
        "id": op["task"],
        "title": op["title"].strip(),
        "description": op.get("description", ""),
        "phase": op.get("phase", ""),
        "lane": op["lane"],
        "state": "open",
        "claimed_by": "",
        "issue_url": "",
        "pr_url": "",
        "depends_on": op.get("depends_on", []),
        "territory": op.get("territory", []),
        "kind": op.get("kind", "code"),
        "done": False,
        "added_at": ctx.at,
        "comments": [],
    }
    for key in (
        "gain",
        "contract",
        "workspace",
        "artifact",
        "profile",
        "overlays",
        "not_duplicate",
        "repositories",
        "repository_branches",
        "repository_ids",
        "doc_items",
        "seams",
        "intended_files",
        "slice",
        "follow_up",
        "critical",
        "workstation",
        "requires_harness",
        "needs",
        "covers_job",
        "swarm_lane",
        merge_hold.FIELD,
        *CLASS_FIELDS,
        *ledger_kinds.WORKFLOW_FIELDS,
    ):
        if key in op:
            task[key] = op[key]
    if "rank" in op:
        task["rank"] = ledger_rank.canonical(op["rank"])
    task.update({k: v for k, v in sized(op).items() if k in DIFFICULTY_FIELDS})
    phase = next((p for p in doc.get("phases", []) if p["id"] == task["phase"]), {})
    task.update(ledger_kinds.phase_contract(task.get("contract", {}), phase))
    if plan_url := op.get("plan_url") or phase.get("plan_url"):
        task["plan_url"] = plan_url
    if "plan_slice" in op:
        from scripts.swarm_ledger import plan_ranges

        try:
            task["plan_lines"] = plan_ranges.task_slice(doc, phase, op["plan_slice"], task.get("plan_url", ""))
        except ValueError as exc:
            ctx.refused.append(str(exc))
            return False
        task["plan_slice"] = op["plan_slice"]
    from scripts.swarm_ledger import ledger_freezes

    if refusal := (ledger_plans.task_refusal(doc, task) or shared_refusal(doc, task)) or (
        task.get("follow_up") and ledger_freezes.filing_refusal(task, sent, ctx)
    ):
        ctx.refused.append(refusal)
        return False
    tasks.append(task)
    ctx.record(op["by"], "added", f"tasks/{task['id']}", text=task["title"])
    _stamp_added(task, op["by"], ctx)
    return True


def _stamp_added(task: dict[str, Any], by: str, ctx: OpContext) -> None:
    item = f"tasks/{task['id']}"
    if "rank" in task:
        ctx.stamp(f"{item}/rank", by)
    if "swarm_lane" in task:
        ledger_swarm_lane.note(item, task["swarm_lane"], by, ctx)


def expert_refusal(by: str, cannot: str) -> str:
    """Why the ledger refuses an expert that act, empty for anyone else."""
    lane_of = ports.swarm().naming.lane_of

    return f"{by} {cannot}: {INSIDE}" if lane_of(by) == EXPERT_LANE else ""


def add_refusal(tasks: list[dict[str, Any]], op: dict[str, Any], appended: Any) -> str:
    lane_of = ports.swarm().naming.lane_of

    by, lane = op["by"], lane_of(op["by"])
    if refused := expert_refusal(by, "cannot add tasks"):
        return refused
    if lane in WORKER_LANES:
        return f"{by} works in the {lane} lane and cannot add tasks: {PROPOSE}"
    if lane != "plan":
        return ""
    plans = [t for t in tasks if (t.get("claimed_by"), t.get("lane"), t.get("state")) == (by, "plan", "claimed")]
    if not plans:
        return "" if op.get("phase") in appended else f"{by} holds no plan task and cannot add tasks: {PROPOSE}"
    if plans[0].get("phase") != op.get("phase"):
        return f"{by} plans phase {plans[0].get('phase')} and cannot add a task outside it: {PROPOSE}"
    return ""


def follow_up_refusal(op: dict) -> str:
    if op.get("follow_up") and (op.get("plan_slice") or op.get("slice")):
        return f"task {op['task']} is a follow up and names no slice: drop --plan-slice or --follow-up"
    return ""


def _single_repair(task: dict[str, Any]) -> bool:
    marked = task.get("plan_slice") or task.get("slice") or task.get("follow_up")
    return not marked and ledger_kinds.kind(task) != "plan"


def unsliced_refusal(doc: dict[str, Any], task: dict[str, Any], by: str) -> str:
    if by == SWARM or not _single_repair(task):
        return ""
    from scripts.swarm_ledger import plan_ranges

    phase = next((p for p in doc.get("phases", []) if p["id"] == task.get("phase")), {})
    try:
        names = plan_ranges.anchors(doc, phase)
    except ValueError as exc:
        return str(exc)
    if not names:
        return ""
    shared = any(t.get("phase") == phase["id"] and _single_repair(t) for t in doc.get("tasks", []))
    if shared and ports.swarm().naming.lane_of(by) != "plan":
        return ""
    return (
        f"phase {phase['id']} has a plan with slice anchors: name the task's slice with --plan-slice "
        f"on task add or plan_slice= on task set, one of {', '.join(names)}"
    )


def rank_refusal(by: str, field: str = "rank") -> str:
    if field == "swarm_lane":
        return ledger_swarm_lane.refusal(by, "task")
    lane_of = ports.swarm().naming.lane_of

    lane = lane_of(by)
    if field == "rank":
        return "" if by in RANK_AUTHORS or lane in RANK_LANES else f"{by} cannot set a task rank: {PROPOSE}"
    if lane in WORKER_LANES:
        return f"{by} works in the {lane} lane and cannot set a task {field}: {PROPOSE}"
    return ""


def update_refusal(doc: dict, op: dict, meta: dict | None = None) -> str:
    if refused := expert_refusal(op.get("by", ""), "changes no task"):
        return refused
    if refused := outage_refusal(op, meta):
        return refused
    for field in ("rank", "difficulty", "phase", "lane", "swarm_lane"):
        if field in op["fields"] and (refusal := rank_refusal(op["by"], field)):
            return refusal
    if refusal := pinned_refusal(op, meta):
        return refusal
    phase = op["fields"].get("phase")
    if phase is not None and phase not in {p["id"] for p in doc["phases"]}:
        return f"phase {phase} is not on this ledger: name one of its phase ids"
    task = next((t for t in doc["tasks"] if t["id"] == op["item"].split("/")[1]), {})
    return (
        park_refusal(op, task)
        or urgent_update_refusal(op, task)
        or ports.swarm().delivery_scope.scope_refusal(task, op["fields"], op["by"])
        or class_refusal(task, op["fields"], op["by"], doc)
    )


def seat_of(slug: str, name: str) -> str:
    """The seat agent ``name`` of a swarm sits in, empty when it sits in none or the store does not answer."""
    from scripts.storage.errors import StoreError

    store = ports.swarm().store
    try:
        return next((agent.seat for agent in store.connect().agents(slug) if agent.name == name), "")
    except (store.SwarmError, StoreError):
        return ""


def class_refusal(task: dict[str, Any], fields: dict[str, Any], by: str, doc: dict[str, Any]) -> str:
    """Why a write that classes a task, or hands an unclaimed feature in the restricted areas to an agent, is
    refused."""
    change_class = ports.swarm().change_class
    return change_class.write_refusal(task, fields, by, ports.swarm().naming.lane_of) or (
        change_class.assignment_refusal(task, fields, doc)
    )


def outage_refusal(op: dict[str, Any], meta: dict[str, Any] | None) -> str:
    if not MASTER_RECORDS & op["fields"].keys():
        return ""
    if (meta or {}).get("members", {}).get(op["by"], {}).get("role") == "orchestrator":
        return ""
    return "only the current master may record batching admission evidence"


def urgent_update_refusal(op: dict[str, Any], task: dict[str, Any]) -> str:
    fields = op["fields"]
    if "rank" not in fields:
        return ""
    ranked = {**task, **fields, "rank": ledger_rank.ALIASES.get(fields["rank"], fields["rank"])}
    held = {**ranked, "follow_up": task.get("follow_up") or fields.get("follow_up")}
    relay = ledger_rank.rank_route(op["item"].removeprefix("tasks/"))
    return ledger_rank.urgent_promotion_refusal(held, op["by"] == ledger_rank.OPERATOR, relay)


def park_refusal(op: dict, task: dict) -> str:
    after = {**task, **op["fields"]}
    if "parked_on" not in op["fields"] or not after["parked_on"] or (after.get("branch") and after.get("stacked_base")):
        return ""
    if ledger_kinds.read_only(after):
        return ""
    return f"{op['item']} cannot be parked without a branch and a stacked base: park it with agentihooks swarm park"


def pinned_refusal(op: dict, meta: dict | None) -> str:
    if "rank" not in op["fields"]:
        return ""
    stamps = (meta or {}).get("stamps", {})
    return ledger_rank.pinned(op["item"].split("/")[1], stamps.get(f"{op['item']}/rank", {}).get("by"))


def _known(tasks, ids):
    return set(ids) <= {t["id"] for t in tasks}


def next_id(tasks):
    numbers = [int(match.group(1)) for t in tasks if (match := MINTED_RE.fullmatch(t["id"]))]
    return f"t{max(numbers, default=0) + 1}"


def slice_ids(task: dict) -> list[str]:
    return [item.strip() for item in task["proof"]["slice"].split(",")]


def invalid_slice(task: dict, tasks: list[dict]) -> list[str]:
    ids = slice_ids(task)
    known = {item["id"]: item for item in tasks}
    return [
        item or "<empty>"
        for item in ids
        if item not in known
        or known[item].get("phase") != task.get("phase")
        or ledger_kinds.kind(known[item]) == "plan"
    ]


def unlinked_slice(task: dict, tasks: list[dict]) -> list[str]:
    ids = set(slice_ids(task))
    return [item["id"] for item in tasks if item["id"] in ids and not item.get("plan_url")]


def slice_refusal(item: str, plan: dict, doc: dict) -> str:
    from scripts.swarm_ledger import plan_ranges

    if bad := invalid_slice(plan, doc["tasks"]):
        return f"{item} has invalid slice task ids: {', '.join(bad)}"
    if unlinked := unlinked_slice(plan, doc["tasks"]):
        return f"{item} slice tasks carry no plan link: {', '.join(unlinked)}. {PUBLISH}"
    if incomplete := plan_ranges.invalid_tasks(plan, doc, slice_ids(plan)):
        return f"{item} slice tasks lack valid plan ranges or anchors: {', '.join(incomplete)}"
    return ""


def _reopened(task: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """Move a done task's pull request to its past pull requests when a reopen leaves the pull request unnamed."""
    if task.get("state") != "done" or fields.get("state", "done") == "done" or fields.get("pr_url"):
        return fields
    if not task.get("pr_url"):
        return fields
    return {**fields, "pr_url": "", "past_pulls": [*task.get("past_pulls", []), task["pr_url"]]}


def held_comment_op(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    return ports.swarm().delivery_scope.held_comment_op(doc, op, ctx, ports.swarm().trace_plan._authorizes)


def _update_fields(task: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    fields = _reopened(task, fields)
    if "contract" in fields:
        fields = {**fields, "contract": {**(task.get("contract") or {}), **fields["contract"]}}
    if (
        "branch" in fields
        and "repository_branches" not in fields
        and list(task.get("repository_branches", {}).values()).count(task.get("branch")) == 1
    ):
        branches = {
            repo: fields["branch"] if branch == task["branch"] else branch
            for repo, branch in task["repository_branches"].items()
        }
        fields = {**fields, "repository_branches": {repo: branch for repo, branch in branches.items() if branch}}
    if ledger_kinds.kind(task) == "plan" and fields.get("kind", "plan") != "plan" and "lane" not in fields:
        return {**fields, "lane": "eng"}
    return fields


def _block_author(by: str) -> bool:
    lane_of = ports.swarm().naming.lane_of

    return by == "operator" or lane_of(by) in ("master", "slave")


def _held_block(task: dict, op: dict, ctx: OpContext) -> bool:
    return (
        task.get("state") == "blocked"
        and "state" in op["fields"]
        and not _block_author(op["by"])
        and _block_author(ledger_rank.author(ctx, f"{op['item']}/state"))
    )


def _record_timing(task: dict[str, Any], changed: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> None:
    if "state" in changed:
        extra = {"pr_url": task.get("pr_url", ""), "branch": task.get("branch", "")} if changed["state"] == "pr" else {}
        ctx.record(op["by"], f"task {changed['state']}", op["item"], **extra)
    elif "pr_url" in changed and task.get("state") == "pr":
        ctx.record(op["by"], "task pr", op["item"], pr_url=task["pr_url"], branch=task.get("branch", ""))
    if "parked_on" in changed:
        ctx.record(op["by"], "task parked" if changed["parked_on"] else "task unparked", op["item"])


def _normalized(op):
    if "rank" in op["fields"]:
        op = {**op, "fields": {**op["fields"], "rank": ledger_rank.canonical(op["fields"]["rank"])}}
    if "difficulty" in op["fields"]:
        op = {**op, "fields": sized(op["fields"])}
    return op


def _done_refusal(doc: dict[str, Any], op: dict[str, Any], after: dict[str, Any], slug: str = "") -> str | None:
    if after.get("state") != "done":
        return None
    if ledger_kinds.unmet(after):
        return f"{op['item']} cannot be done without its proof: {', '.join(ledger_kinds.unmet(after))}"
    if ledger_kinds.kind(after) == "plan":
        return slice_refusal(op["item"], after, doc)
    if ledger_kinds.refuted(after):
        return None
    return fresh_refusal(slug, after) or None


def fresh_refusal(slug: str, task: dict[str, Any]) -> str:
    """Why a fix may not be done yet: no receipt shows its check passing in a session started after its release. It
    runs while the ledger is locked, so it reuses the answers ask_checks got however long the write waited and never
    asks GitHub. It asks with the login of the closing machine, and a hive's may not register the check."""
    from scripts.storage.errors import StoreError

    swarm = ports.swarm()
    if not swarm.fresh_proof.marked(task):
        return ""
    try:
        proof = swarm.fresh_proof
        return proof.require(swarm.store.connect().redis, slug, task, proof.SERVED_LOCKED_S, proof.kept_landing)
    except swarm.fresh_proof.Unregistered as exc:
        return str(exc)
    except (swarm.store.SwarmError, StoreError) as exc:
        return f"tasks/{task.get('id')} is a fix and its fresh session receipt could not be read: {exc}"


def ask_checks(slug: str, doc: dict[str, Any], ops: list[dict[str, Any]]) -> dict[tuple[str, str, str], Any]:
    """Ask the hosted service about the check of each fix these writes close, when this host's package lacks it, and
    GitHub about its landing. The write gets the answers, so the ledger never waits for either while it is locked:
    the service's are kept, GitHub's are returned for the block that holds the write, landings_kept."""
    proof = ports.swarm().fresh_proof
    closed = closed_tasks(doc, ops)
    if any(check and check not in proof.CHECKS for check in {task.get(proof.FIELD) for task in closed}):
        proof.served()
    return proof.ask_landings(slug, closed)


def closed_tasks(doc: dict[str, Any], ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tasks of the ledger these writes close, each as its write leaves it."""
    closing = {
        op["item"].split("/")[1]: op for op in ops if op["op"] == "task_update" and op["fields"].get("state") == "done"
    }
    births: dict[str, int] = {}
    for event in doc.get("_meta", {}).get("events", []):
        at, target = event.get("at"), event.get("target", "")
        if event.get("kind") == "added" and type(at) is int and at > 0 and target.startswith("tasks/"):
            births[target] = min(at, births.get(target, at))
    return [
        {
            **task,
            **ledger_refuted.merged(task, closing[task["id"]]),
            "_history_since": births.get(f"tasks/{task['id']}"),
        }
        for task in doc.get("tasks", [])
        if task["id"] in closing
    ]


def _apply_update(
    task: dict[str, Any], after: dict[str, Any], changed: dict[str, Any], op: dict[str, Any], ctx: OpContext
) -> None:
    if "kind" in changed and after.get("workspace"):
        from scripts.swarm_ledger import ledger_workspace

        ledger_workspace.rewrite(after)
    if "phase" in changed:
        ctx.record(op["by"], "task moved", op["item"], text=f"{task.get('phase') or 'no phase'} to {changed['phase']}")
    task.update(changed)
    if "state" in changed:
        task["done"] = changed["state"] == "done"
    _record_timing(task, changed, op, ctx)
    for key in [key for key in changed if key != "swarm_lane"]:
        ctx.stamp(f"{op['item']}/{key}", op["by"])
    if "swarm_lane" in changed:
        ledger_swarm_lane.note(op["item"], changed["swarm_lane"], op["by"], ctx)
    ctx.dirty = ctx.dirty or bool(changed)


def _gated(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext, task: dict[str, Any] | None) -> bool | None:
    others = [t for t in doc["tasks"] if t["id"] != op["item"].split("/")[1]]
    if task is None or not _known(others, op["fields"].get("depends_on", []) + op["fields"].get("parked_on", [])):
        return False
    if _held_block(task, op, ctx) or _guarded(task, op) or task_dependencies.held(task, op, doc["tasks"], ctx.slug):
        return True
    lane_of = ports.swarm().naming.lane_of
    guarded = merge_hold.write_refusal(task, op["fields"], op["by"], lane_of, seat_of)
    if refusal := guarded or update_refusal(doc, op, ctx.meta):
        ctx.refused.append(refusal)
        return False
    return None


def _flush_pending_comments(task: dict[str, Any], fields: dict[str, Any], ctx: OpContext) -> None:
    ports.swarm().delivery_scope.flush_pending_comments(task, fields, ctx)


def _update(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    task_id = op["item"].split("/")[1]
    task = next((t for t in doc.get("tasks", []) if t["id"] == task_id), None)
    if (gated := _gated(doc, op, ctx, task)) is not None:
        return gated
    op = _normalized(op)
    delivery_scope = ports.swarm().delivery_scope
    fields = delivery_scope.held_scope(task, _update_fields(task, ledger_refuted.merged(task, op)), op["by"])
    fields = delivery_scope.signed_scope(task, fields, op["by"])
    fields = delivery_scope.signed_comments(task, fields, op["by"])
    _flush_pending_comments(task, fields, ctx)
    fields, refusal = ledger_refuted.settled(task, fields)
    after = {**task, **fields}
    try:
        check_lane(after)
    except ValueError as exc:
        holder = (task or {}).get("claimed_by") or after.get("claimed_by") or "nobody"
        raise TaskUpdateRefusal(str(exc), holder) from exc
    if refusal := refusal or _done_refusal(doc, op, after, ctx.slug):
        ctx.refused.append(refusal)
        return False
    _apply_update(task, {**task, **fields}, _changed(task, fields, op, ctx), op, ctx)
    return True


def _relay_rank(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    from scripts.swarm_ledger.ledger_relay import marks_of, relayed

    task = next((t for t in doc["tasks"] if t["id"] == op["item"].split("/")[1]), None)
    rank, words = ledger_rank.canonical(op["fields"]["rank"]), relayed(op, ctx.meta)
    if refusal := _relay_refusal(task, op, ctx.meta, rank, words):
        ctx.refused.append(refusal)
        return False
    task["rank"] = rank
    ctx.stamp(f"{op['item']}/rank", ledger_rank.OPERATOR)
    marks = marks_of(op, {"quote": words})
    ctx.record(ledger_rank.OPERATOR, "rank set", op["item"], text=rank, **marks)
    return True


def _changed(task: dict[str, Any], fields: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> dict[str, Any]:
    changed = {k: v for k, v in fields.items() if task.get(k) != v}
    if "claimed_by" in changed:
        changed["claim_generation"] = task.get("claim_generation", 0) + 1
    if "rank" in fields and ledger_rank.author(ctx, f"{op['item']}/rank") != op["by"]:
        changed["rank"] = fields["rank"]
    if fields.get("state") == "blocked" and _block_author(op["by"]):
        changed["state"] = "blocked"
    return changed


def _relay_refusal(task, op, meta, rank, words):
    if task is None:
        return UNRELAYED_TASK
    if meta["members"].get(op["by"], {}).get("role") != "orchestrator":
        return UNRELAYED_ROLE.format(by=op["by"])
    if not words:
        return UNRELAYED_WORDS
    if not ledger_rank.quoted(rank, words):
        return UNRELAYED_RANK.format(rank=rank)
    return ""


def _move_plan(doc: dict, task: dict, fields: dict, phase: dict) -> None:
    if "phase" not in fields or fields["phase"] == task.get("phase"):
        return
    fields["plan_lines"] = ""
    source = next((p for p in doc["phases"] if p["id"] == task.get("phase")), {})
    if "plan_url" not in fields and (fields.get("plan_slice") or task.get("plan_url") == source.get("plan_url")):
        fields["plan_url"] = phase.get("plan_url", "") if fields.get("plan_slice") else ""
    if fields.get("plan_slice") or fields.get("slice"):
        fields.setdefault("follow_up", False)
    elif phase.get("plan_ref") or phase.get("plan_url"):
        fields.setdefault("follow_up", True)
    fields.setdefault("plan_slice", "")
    if task.get("slice"):
        fields.setdefault("slice", "")


def _leave_phase_plan(doc: dict[str, Any], task: dict[str, Any], fields: dict[str, Any], phase: dict[str, Any]) -> None:
    """Drop the slice record of the phase's plan when the write links the task to another published plan."""
    if not fields.get("slice", task.get("slice")) or not phase.get("plan"):
        return
    if ledger_plans.names_other_plan(doc, phase["plan"], fields.get("plan_url", "")):
        fields["slice"] = ""


def _name_held_slice(doc: dict[str, Any], task: dict[str, Any], fields: dict[str, Any]) -> bool:
    """Name the slice the write names, else the one the task holds, when the write links another plan, with the slice
    record of the phase's plan when that is the plan."""
    from scripts.swarm_ledger import plan_read

    held = fields.get("plan_slice", task.get("plan_slice"))
    if "plan_url" not in fields or not held:
        return False
    if not plan_read.moves_plan(doc, task, {**task, **fields}):
        return False
    fields["plan_slice"] = held
    if record := ledger_plans.with_slice(doc, {"phase": task.get("phase"), **fields}).get("slice"):
        fields["slice"] = record
    return True


def _follow_up(op: dict, ctx: OpContext) -> bool:
    fields = op["fields"]
    if fields.get("plan_slice") or fields.get("slice"):
        task_id = op["item"].split("/")[1]
        ctx.refused.append(f"task {task_id} is a follow up and names no slice: drop plan_slice or follow_up")
        return False
    fields.update(plan_slice="", plan_lines="", slice="")
    return True


def _set_slice(doc: dict, op: dict, ctx: OpContext) -> bool:
    fields = op["fields"]
    supplied_slice = "plan_slice" in fields
    task_id = op["item"].split("/")[1]
    task = next((t for t in doc.get("tasks", []) if t["id"] == task_id), None)
    if task is None or (op.get("if_state") and task.get("state", "open") not in op["if_state"]):
        return True
    target = fields.get("phase", task.get("phase"))
    phase = next((p for p in doc.get("phases", []) if p["id"] == target), {})
    _move_plan(doc, task, fields, phase)
    _leave_phase_plan(doc, task, fields, phase)
    if fields.get("follow_up"):
        return _follow_up(op, ctx)
    relinked = _name_held_slice(doc, task, fields)
    if not supplied_slice and not relinked:
        return True
    from scripts.swarm_ledger import plan_ranges, plan_read

    link = fields.get("plan_url", task.get("plan_url", ""))
    if not supplied_slice:
        link = plan_read.published_link(doc, link)
    try:
        fields["plan_lines"] = plan_ranges.task_slice(doc, phase, fields["plan_slice"], link)
    except ValueError as exc:
        ctx.refused.append(str(exc))
        return False
    moved = relinked or fields["plan_slice"] != task.get("plan_slice")
    if moved and (refusal := shared_refusal(doc, {**task, **fields})):
        ctx.refused.append(refusal)
        return False
    return True


def shared_refusal(doc: dict, task: dict) -> str:
    from scripts.swarm_ledger import plan_read

    if not task.get("plan_slice") or not (others := plan_read.sharers(doc, task)):
        return ""
    return (
        f"plan slice {task['plan_slice']} already belongs to open task {', '.join(others)}: give each task its own "
        "slice anchor, a <!-- slice: name --> line above its own row or section"
    )


def apply(doc: dict[str, Any], op: dict[str, Any], ctx: OpContext) -> bool:
    if op["op"] == "task_add":
        return _add(doc, op, ctx)
    if "quote" in op:
        return _relay_rank(doc, op, ctx)
    if op.get("if_plan_lines_missing") and any(
        t["id"] == op["item"].split("/")[1] and t.get("plan_lines") for t in doc.get("tasks", [])
    ):
        return True
    op = {**op, "fields": ledger_plans.with_plan_slice(doc, op["fields"])}
    if "plan_slice" not in op["fields"]:
        op = {**op, "fields": dict(op["fields"])}
    if not _set_slice(doc, op, ctx):
        return False
    if refusal := _parent_refusal(doc, op):
        ctx.refused.append(refusal)
        return False
    return _update(doc, op, ctx)


def _parent_refusal(doc: dict, op: dict) -> str:
    task = next((t for t in doc["tasks"] if t["id"] == op["item"].split("/")[1]), None)
    if task is None or not PARENT_FIELDS & set(op["fields"]):
        return ""
    return ledger_plans.task_refusal(doc, {**task, **op["fields"]})
