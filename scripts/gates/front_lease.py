"""The front door lease gate: a front door whose hive lost its beat, or that another master stands in for, stops its
duties by itself, and so does its slave. It needs no store while the hive keeps the lease on disk."""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, cast

from scripts.gates import identity
from scripts.gates.base import Call, Decision, Who
from scripts.swarm.naming import MASTER_KINDS, lane_of

SHELL = cast(Any, identity)
NAME = "front-lease"
MAIL_TOOL = "send_email"
PAIR = MASTER_KINDS
TOLD = (
    "You do not act as front door now: {why}. Answer him here; send no mail, write no page chat and run no front door "
    "command until your hive beats again and no other master acts."
)
CHAT = frozenset({"say", "question", "priority"})
DUTIES = {
    "progress-email": frozenset({"due", "lock", "renew"}),
    "duty-state": frozenset({"claim"}),
    "ledger": CHAT,
    "api": CHAT,
}


def environ(session_id: str) -> Mapping[str, str]:
    """This session's environment, with the seat of a master seated by hand, whose launch named no swarm."""
    from hooks.context import master_coding

    if os.environ.get("AGENTIHOOKS_SWARM"):
        return os.environ
    slug, name = master_coding.bound(session_id)
    if not slug:
        return os.environ
    taken = {"SWARM": slug, "AGENT_NAME": name, "SWARM_LANE": "master", "SWARM_TASK": "master"}
    return {**os.environ, **{f"AGENTIHOOKS_{key}": value for key, value in taken.items()}}


def in_front(who: Who) -> bool:
    """Whether the session sits in the front door seat or in its slave's; its launch task names the seat."""
    return bool(who.swarm) and (who.lane or lane_of(who.name)) in PAIR and who.task in ("", *PAIR)


@dataclass(frozen=True)
class FrontLease:
    """duties names, for each agentihooks command, the actions only a front door that acts may run."""

    mail_tool: str
    duties: Mapping[str, frozenset[str]]
    name = NAME
    default_mode = "enforce"

    def matches(self, call: Call) -> bool:
        if call.tool.startswith("mcp__"):
            return call.tool.endswith(self.mail_tool)
        if call.tool != "Bash" or "agentihooks" not in call.command:
            return False
        commands: list[list[str]] = SHELL.simple_commands(call.command)
        return any(map(self._duty, commands))

    def _duty(self, words: Sequence[str]) -> bool:
        at: int | None = SHELL.program_index(words)
        if at is None or PurePosixPath(words[at]).name != "agentihooks" or len(words) < at + 2:
            return False
        rest = iter(words[at + 2 :])
        for word in rest:
            if not word.startswith("-"):
                return word in self.duties.get(words[at + 1], ())
            if "=" not in word:
                next(rest, "")
        return False

    def decide(self, call: Call, who: Who, state: Any) -> Decision:
        from scripts.swarm_v2 import stand_in

        if not in_front(who):
            return Decision()
        here = stand_in.may_act_here(who.swarm)
        return Decision() if here.may else Decision(False, f"{here.why}. This call is a duty of the front door.")


GATE = FrontLease(MAIL_TOOL, DUTIES)


def line(session_id: str) -> str:
    """What a front door that may not act now is told beside the operator's text, once the gate enforces."""
    from scripts.gates import modes
    from scripts.swarm_v2 import stand_in

    env = environ(session_id)
    who: Who = cast(Any, Who).from_env(env)
    if not in_front(who) or (here := stand_in.may_act_here(who.swarm)).may:
        return ""
    mode = cast(Any, modes).mode(GATE, env, modes.swarm_gates(who.swarm, {**env}))
    return TOLD.format(why=here.why) if mode == "enforce" else ""
