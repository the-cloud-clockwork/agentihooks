"""The interface every gate implements, and the call, identity and decision it works on."""

import os
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class Call:
    tool: str
    tool_input: dict = field(default_factory=dict)
    cwd: str = ""
    session: str = ""
    agent: str = ""
    tool_use_id: str = ""

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "Call":
        return cls(
            tool=str(payload.get("tool_name") or ""),
            tool_input=payload.get("tool_input") or {},
            cwd=str(payload.get("cwd") or ""),
            session=str(payload.get("session_id") or ""),
            agent=str(payload.get("agent_id") or ""),
            tool_use_id=str(payload.get("tool_use_id") or ""),
        )

    @property
    def command(self):
        return str(self.tool_input.get("command") or "")


@dataclass(frozen=True)
class Who:
    name: str = ""
    swarm: str = ""
    lane: str = ""
    task: str = ""
    profile: str = ""

    @classmethod
    def from_env(cls, environ=None):
        from hooks.context.account_sessions import agent_pid
        from hooks.context.broadcast import session_name, session_swarm
        from scripts.swarm_ledger.ledger_link import remote

        env = os.environ if environ is None else environ
        pid = agent_pid() if env is os.environ else 0
        name = session_name(pid) if pid else ""
        swarm = env.get("AGENTIHOOKS_SWARM", "") or (session_swarm(pid) if pid and remote(env) else "")
        return cls(
            name=name or env.get("AGENTIHOOKS_AGENT_NAME", ""),
            swarm=swarm,
            lane=env.get("AGENTIHOOKS_SWARM_LANE", ""),
            task=env.get("AGENTIHOOKS_SWARM_TASK", ""),
            profile=env.get("AGENTIHOOKS_PROFILE", ""),
        )

    @property
    def pinned(self):
        return bool(self.swarm and self.name)


@dataclass(frozen=True)
class Decision:
    allowed: bool = True
    reason: str = ""

    @classmethod
    def deny(cls, reason):
        return cls(allowed=False, reason=reason)


@runtime_checkable
class Gate(Protocol):
    name: str
    default_mode: str

    def matches(self, call: Call) -> bool: ...

    def decide(self, call: Call, who: Who, state: object) -> Decision: ...


class LedgerGate(Protocol):
    """A gate on the ledger server's op path: it decides on a write, then sees which writes the ledger refused."""

    def apply(
        self,
        doc: dict[str, Any],
        op: dict[str, Any],
        ctx: Any,
        apply: Callable[[dict[str, Any], dict[str, Any], Any], bool],
    ) -> bool: ...

    def publish(self, rejected: Collection[str]) -> None: ...
