"""Task kinds and their proof contracts: what a task of each kind must carry before it can be marked done."""

import re
from typing import Any

KINDS = ("code", "ci", "ops", "troubleshoot", "tune", "research", "plan", "workflow", "review")
BRANCHED = ("code", "ci")
WORKFLOW_FIELDS = ("workflow", "case")
WORKFLOW_PROOF = {"workflow": "passed", "verdict": "pass"}
CONTRACT_KEYS = ("must", "check", "judge")
CONTRACT_TIMES = ("after_at",)
CONTRACT_FLAGS = ("push", "after", "feature", "regression")
REGRESSION_PHASE = re.compile(r"\bregressions?\b", re.IGNORECASE)
FLAG_VALUES = ("yes", "no")
REFUTED = "refuted"
FRESH = "fresh"
PROOF_KEYS = (
    "command",
    "output",
    "root_cause",
    "evidence",
    "fix",
    "filed",
    REFUTED,
    "judged_by",
    "finding",
    "slice",
    "feature",
    *WORKFLOW_PROOF,
)
LINK_RE = re.compile(r"^https?://[^\s]+$")
COMMIT_LINK = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/commit/([0-9a-f]{40})")
ON_DEV = (
    "Work landed on dev also gives --commit <full GitHub link of the commit on dev>, "
    "whose message names the task or its issue."
)
NEEDS = {
    "plan": ("slice",),
    "ops": ("command", "output"),
    "tune": ("command", "output"),
    "troubleshoot": ("root_cause", "evidence"),
    "research": ("finding",),
    "workflow": tuple(WORKFLOW_PROOF),
}


def kind(task: dict[str, Any]) -> str:
    return task.get("kind") or "code"


def after(task):
    return kind(task) in BRANCHED and (task.get("contract") or {}).get("after") == "yes"


def landed_commit(task: dict[str, Any]) -> str:
    """The commit link the close of a code or ci task recorded, alone or beside the worker's evidence text, or ''.
    A split task has none: its pull requests close it."""
    if kind(task) not in BRANCHED or task.get("split"):
        return ""
    proof: dict[str, str] = task.get("proof") or {}
    found = COMMIT_LINK.search(f"{task.get('pr_url') or ''} {proof.get('evidence', '')}")
    return found[0] if found else ""


def phase_contract(contract: dict[str, str], phase: dict[str, Any]) -> dict[str, dict[str, str]]:
    """The task's contract field, flagged regression when its phase title names regressions and the add left it unset."""
    named = REGRESSION_PHASE.search(str(phase.get("title")))
    flagged = {**contract, "regression": "yes"} if named and "regression" not in contract else contract
    return {"contract": flagged} if flagged else {}


def read_only(task):
    return kind(task) not in BRANCHED


def check(fields):
    if fields.get("kind", "code") not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    for key, allowed in (("contract", CONTRACT_KEYS + CONTRACT_TIMES + CONTRACT_FLAGS), ("proof", PROOF_KEYS)):
        value = fields.get(key, {})
        if (
            not isinstance(value, dict)
            or set(value) - set(allowed)
            or not all(isinstance(v, str) for v in value.values())
        ):
            raise ValueError(f"{key} must be an object of strings with keys among {allowed}")
    at = fields.get("contract", {}).get("after_at")
    if at and (not at.isascii() or not at.isdigit()):
        raise ValueError("contract after_at must be Unix milliseconds or empty")
    for flag in CONTRACT_FLAGS:
        if fields.get("contract", {}).get(flag, "no") not in FLAG_VALUES:
            raise ValueError(f"contract {flag} must be yes or no")
    check_workflow(fields)


def check_workflow(fields):
    named = {key: fields[key] for key in WORKFLOW_FIELDS if key in fields}
    if not all(isinstance(value, str) for value in named.values()):
        raise ValueError(f"{' and '.join(WORKFLOW_FIELDS)} must be strings")
    workflow = fields.get("kind") == "workflow"
    if workflow != bool(named.get("workflow", "").strip()):
        raise ValueError("a workflow task names its workflow, and only a workflow task takes one")
    if workflow and fields.get("lane", "eng") != "eng":
        raise ValueError("workflow tasks use the eng lane")


def refuted(task: dict[str, Any]) -> bool:
    """Whether the proof of a task says its cause was refuted."""
    return bool(str((task.get("proof") or {}).get(REFUTED, "")).strip())


def needs(task: dict[str, Any]) -> tuple[str, ...]:
    """The proof fields the close of a task of this kind and contract takes."""
    return ("command", "output") if after(task) else NEEDS.get(kind(task), ())


def proves_running(task: dict[str, Any]) -> bool:
    """Whether the proof of a task is a command run on the running services."""
    return "command" in needs(task)


def unmet(task: dict[str, Any]) -> list[str]:
    """The proof fields a task still lacks before it may be marked done; empty when its contract is met."""
    proof = task.get("proof") or {}
    if kind(task) == "troubleshoot" and refuted(task):
        return [] if LINK_RE.match(str(proof.get("evidence", "")).strip()) else ["evidence"]
    missing = [key for key in needs(task) if not str(proof.get(key, "")).strip()]
    if kind(task) == "troubleshoot" and not any(str(proof.get(k, "")).strip() for k in ("fix", "filed")):
        missing.append("fix or filed")
    if kind(task) == "research" and "finding" not in missing and not LINK_RE.match(proof["finding"].strip()):
        missing.append("finding")
    if kind(task) == "workflow":
        missing = [key for key, value in WORKFLOW_PROOF.items() if str(proof.get(key)).strip() != value]
    return missing
