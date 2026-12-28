"""Task-scoped sub-agent budgets with separate mandated recon and review allowances."""

import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, cast

from scripts.gates import lift, log, recon
from scripts.gates.base import Call, Decision, Who
from scripts.gates.budget import Budget
from scripts.swarm_ledger import ledger_workspace

if TYPE_CHECKING:
    from scripts.gates.verdicts import Verdicts

LAUNCH_TOOLS = frozenset({"Agent", "Task"})
CONTINUE_TOOLS = frozenset({"SendMessage"})
READERS = ("standards-reader", "spec-reader")
SCOUTER = "scouter"
RECON_SCOUTS = "recon-scouters"
RECON_CAP = 8
LAUNCHES = 8
CONTINUATIONS = 8
REVIEW_READERS = 2
REVIEWS = "reviews"
REVIEWER = re.compile(r"reader|critic")
REVIEW_HELPER = "code-reviewer"


def refusal(slug: str, task: str, counter: str, cap: int) -> str:
    reader_hint = (
        "One review reader, named standards-reader or spec-reader, may still launch if it has not run. "
        if counter == "continuations"
        else ""
    )
    return (
        f"the sub-agent budget for task {task} is spent: {cap} of {cap} {counter}. {reader_hint}"
        "Go on without more sub-agents, "
        f'file each open finding as a follow-up, or block with agentihooks swarm {slug} block "<why>"'
    )


def mandated_continuation(call: Call, who: Who) -> str:
    if call.tool not in CONTINUE_TOOLS:
        return ""
    arguments = cast("dict[str, object]", call.tool_input)
    recipient = next(
        (arguments[field] for field in ("recipient", "target", "to", "name", "subagent_type") if field in arguments), ""
    )
    if not isinstance(recipient, str):
        return ""
    recipient = recipient.rsplit("/", 1)[-1].replace("_", "-")
    if recipient in READERS:
        return recipient
    if recipient == SCOUTER and not recon.valid(ledger_workspace.folder(who.swarm, who.task)):
        return recipient
    return ""


def review_refusal(slug: str, task: str, cap: int) -> str:
    """The refusal of a reader or critic launch past the task's review limit."""
    return (
        f"the review limit for task {task} is spent: {cap} of {cap} reader or critic launches "
        f"(AGENTIHOOKS_REVIEW_READERS). Go on without another reader, file each open finding as a follow-up, "
        f'or block with agentihooks swarm {slug} block "<why>"'
    )


def reviewing(call: Call) -> bool:
    """Whether a launch names a reader or critic sub agent by its type or its name."""
    named = (call.tool_input.get("subagent_type"), call.tool_input.get("name"))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return call.tool in LAUNCH_TOOLS and any(isinstance(n, str) and REVIEWER.search(n) for n in named)


def unlisted_reader(call: Call) -> list[str]:
    """The name of a launched reader, critic or code reviewer helper that is not one of the two in READERS."""
    if call.tool not in LAUNCH_TOOLS:
        return []
    arguments = cast("dict[str, object]", call.tool_input)
    named = [name for name in (arguments.get("name"), arguments.get("subagent_type")) if isinstance(name, str)]
    if any(name in READERS for name in named):
        return []
    return [name for name in named if name == REVIEW_HELPER or REVIEWER.search(name)][:1]


def _count(environ: Mapping[str, str], name: str, default: int) -> int:
    try:
        return max(0, int(environ.get(name) or default))
    except ValueError:
        return default


def from_environ(environ: Mapping[str, str]) -> "SubagentBudget":
    """The budget with its launch, continuation and review reader counts read from the environment."""
    return SubagentBudget(
        _count(environ, "AGENTIHOOKS_SUBAGENT_LAUNCHES", LAUNCHES),
        _count(environ, "AGENTIHOOKS_SUBAGENT_CONTINUATIONS", CONTINUATIONS),
        _count(environ, "AGENTIHOOKS_REVIEW_READERS", REVIEW_READERS),
    )


class SubagentBudget:
    name = "subagents"
    default_mode = "enforce"

    def __init__(
        self, launches: int = LAUNCHES, continuations: int = CONTINUATIONS, readers: int = REVIEW_READERS
    ) -> None:
        self.launches, self.continuations, self.readers = launches, continuations, readers

    def matches(self, call: Call) -> bool:
        return call.tool in LAUNCH_TOOLS or call.tool in CONTINUE_TOOLS

    def decide(self, call: Call, who: Who, state: "Verdicts") -> Decision:
        if not (who.pinned and who.task):
            return Decision()
        continued = mandated_continuation(call, who)
        if continued:
            reason = f"mandated {continued} continuation for task {who.task}, not counted"
            log.append(state.slug, log.Row.of(self.name, "count", who, call.tool, reason), state.home)
            return Decision()
        budget = Budget(state.slug, self.name, state.home)
        reviewed = reviewing(call)
        named = {call.tool_input.get("name"), call.tool_input.get("subagent_type")}
        readers = [reader for reader in READERS if reader in named] if call.tool in LAUNCH_TOOLS else []
        spent_reviews = reviewed and budget.spent(who.task, REVIEWS) >= self.readers  # pyright: ignore[reportUnknownMemberType]
        if spent_reviews and not still_owed(who, budget, readers):
            return Decision.deny(review_refusal(who.swarm, who.task, self.readers))
        kind = call.tool_input.get("subagent_type")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        scouting = call.tool in LAUNCH_TOOLS and kind == SCOUTER
        if scouting and not recon.valid(ledger_workspace.folder(who.swarm, who.task)):
            free, used = budget.spend(who.task, RECON_SCOUTS, RECON_CAP, call.tool_use_id)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if free:
                reason = f"recon scouter {used} of {RECON_CAP} for task {who.task}, not counted before its recon plan is valid"
                row = log.Row.of(self.name, "count", who, call.tool, reason)  # pyright: ignore[reportUnknownMemberType]
                log.append(state.slug, row, state.home)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
                return Decision()
        counter, cap = (
            ("launches", self.launches) if call.tool in LAUNCH_TOOLS else ("continuations", self.continuations)
        )
        allowed, spent = budget.spend(who.task, counter, cap, call.tool_use_id)
        owed: list[str] = [] if allowed else owed_readers(who, budget, readers, call.tool_use_id)
        if readers and (allowed or owed or lift.head_lifted(state.slug, who.task, self.name, state.home)):
            for reader in readers:
                budget.spend(who.task, reader, 1, call.tool_use_id)
            record_on_ledger(who, readers, call.tool_use_id, state.home)
        if not (allowed or owed):
            return Decision.deny(refusal(who.swarm, who.task, counter, cap))
        record_on_ledger(who, unlisted_reader(call), call.tool_use_id, state.home)
        if reviewed:
            budget.spend(who.task, REVIEWS, self.readers, call.tool_use_id)
        reason = owed_reason(who.task, owed) or f"sub-agent {counter} {spent} of {cap} for task {who.task}"
        log.append(state.slug, log.Row.of(self.name, "count", who, call.tool, reason), state.home)
        return Decision()


def owed_readers(who: Who, budget: Budget, readers: list[str], tool_use_id: str) -> list[str]:
    """The review reader a launch past the spent budget still owes the ready check. Only a launch naming one reader can
    be owed, and only while neither this machine's counter nor the ledger task records that reader; it is then claimed
    once on its own counter."""
    if not still_owed(who, budget, readers):
        return []
    return [reader for reader in readers if budget.spend(who.task, reader, 1, tool_use_id)[0]]


def still_owed(who: Who, budget: Budget, readers: list[str]) -> bool:
    """Whether a launch names exactly one review reader that neither this machine's counter nor the ledger task records
    as launched, so neither the review limit nor a spent launch budget refuses it."""
    if len(readers) != 1 or budget.spent(who.task, readers[0]):  # pyright: ignore[reportUnknownMemberType]
        return False
    return readers[0] not in ledger_readers(who)


def owed_reason(task: str, owed: list[str]) -> str:
    """The count row reason for a launch past the spent budget that owed readers let through, empty when none did."""
    return f"review reader {owed[0]} for task {task}, launched past the spent budget" if owed else ""


def ledger_readers(who: Who) -> list[str]:
    """The review readers the ledger task records as launched, or none when the ledger cannot be read."""
    from scripts.swarm import review_rounds
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import SwarmError

    try:
        return review_rounds.readers(review_rounds.held_row(who.swarm, who.task, LedgerClient()))
    except (SwarmError, OSError):
        return []


def record_on_ledger(who: Who, readers: list[str], tool_use_id: str = "", home: Path | None = None) -> None:
    from scripts.gates.verdicts import Verdicts
    from scripts.swarm import review_rounds
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import SwarmError

    if not readers:
        return
    ledger = LedgerClient()
    added: list[str] = []
    for reader in readers:
        try:
            if review_rounds.record_reader(who.swarm, who.task, reader, ledger, who.name, launch=tool_use_id):
                added.append(reader)
        except (SwarmError, OSError) as exc:
            print(
                f"reader launch counted on this machine only, the ledger task did not take it: {exc}", file=sys.stderr
            )
        if added and tool_use_id:
            Verdicts(who.swarm, "reader-launches", home).write(tool_use_id, "added", "", task=who.task, readers=added)


def release_readers(who: Who, tool_use_id: str, home: Path | None = None) -> None:
    from scripts.gates.verdicts import Verdicts
    from scripts.swarm import review_rounds
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm.store import SwarmError

    if not tool_use_id:
        return
    receipts = Verdicts(who.swarm, "reader-launches", home)
    record = receipts.read(tool_use_id)
    if not record:
        return
    receipts.clear(tool_use_id)
    ledger = LedgerClient()
    for reader in record["readers"]:
        try:
            review_rounds.remove_reader(who.swarm, record["task"], reader, ledger, who.name, launch=tool_use_id)
        except (SwarmError, OSError) as exc:
            print(f"refused reader launch record not taken back: {exc}", file=sys.stderr)
