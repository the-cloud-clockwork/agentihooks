"""Agents on an account whose token the provider revoked or rejects: no turn can run there, so the tick retires each
one at once and hands its seat on with a runtime handoff; the successor routes to an open account."""

from functools import partial

from scripts import claude_quota_balancer as balancer
from scripts.handoff import transfers
from scripts.inbox.seats import seat_address
from scripts.swarm import idle, master_stall, seat_classes
from scripts.swarm.store import MASTER as MASTER_LANE
from scripts.swarm.store import SLAVE, AgentRecord, RedisStore

REASON = "revoked"
CAUSE = "the provider revoked the token of {harness} account {account}"
WORKER = """## Intent
Continue task {task}; {cause}.

## Done
Observed: the quota probe of account {account} was refused by the provider, so the tick retired {name}.

## Stopped at
unknown: {name} could not run a turn on the revoked account and left no handoff.

## Decisions and promises
Account {account} takes no launch until its token works again; this task continues on an open account.

## Next
Read the task progress and proof, then continue the task from its last verified step.

## Read first
workspace:{task}/progress
workspace:{task}/proof

<!-- handoff complete -->
"""
MASTER = """## Intent
Continue as the master of {slug}; {cause}.

## Done
Observed: the quota probe of account {account} was refused by the provider, so the swarm recycled {name}.

## Stopped at
unknown: {name} could not run a turn on the revoked account and left no handoff.

## Decisions and promises
unknown: none recorded outside the ledger and the master inbox.

## Next
Re-read the ledger and the master inbox, then continue as master.

## Read first
- inbox:master

<!-- handoff complete -->
"""

REFUSED = "refused-login"
REFUSED_CAUSE = "the service refused the login of master login slot {slot}, which {name} ran on"
FIRST = "Answer the operator's words quoted under Stopped at before anything else.\n\n"
WAITING = "\n\nObserved: the operator wrote this to {name} as its login died, with no answer seen:\n\n{quoted}"
SEATED = """## Intent
Continue as the {lane} of {slug}; {cause}.

## Done
Observed: the record of master login slot {slot} carries the mark of a refused login and another stored login answers, so
the swarm ended {name}.

## Stopped at
unknown: {name} left no handoff.{waiting}

## Decisions and promises
unknown: none recorded outside the ledger and the {lane} inbox.

## Next
{first}Re-read the ledger and the {lane} inbox, then continue as {lane}.

## Read first
- inbox:{lane}

<!-- handoff complete -->
"""
TASKED = """## Intent
Continue task {task}; {cause}.

## Done
Observed: the record of master login slot {slot} carries the mark of a refused login and another stored login answers, so
the swarm ended {name}.

## Stopped at
unknown: {name} left no handoff.{waiting}

## Decisions and promises
unknown: none recorded outside the task folder.

## Next
{first}Read the task progress and proof, then continue the task from its last verified step.

## Read first
workspace:{task}/progress
workspace:{task}/proof

<!-- handoff complete -->
"""


def refused_login(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> idle.RefusedLogin | None:
    """What the hive of a seat on a claude ai login says of its refused login, None for any other agent."""
    on_login = seat_classes.on_login(agent, partial(store.config, slug))
    return idle.refused_login(store.redis, slug, agent.name, now_ms) if on_login else None


def refused_master(store: RedisStore, slug: str, slave: AgentRecord, now_ms: int) -> AgentRecord | None:
    """The master beside ``slave`` while it still works on a refused login itself."""
    from scripts.swarm_v2.slave_seats import master_of_slave

    seat = seat_address(slug, master_of_slave(slave.seat.partition("@")[0]))
    records: list[AgentRecord] = store.agents(slug)  # pyright: ignore[reportUnknownMemberType]
    beside = (one for one in records if (one.lane, one.seat) == (MASTER_LANE, seat) and one.state != "finished")
    return next((one for one in beside if refused_login(store, slug, one, now_ms)), None)


def seated_handoff(slug: str, agent: AgentRecord, found: idle.RefusedLogin) -> str:
    """The runtime handoff of a seat on a refused login, of its lane for a master or slave and of its task for any
    other, with every line of the operator's words quoted, so none of them reads as a heading."""
    quoted = "\n\n".join("\n".join(f"> {line}" for line in words.splitlines()) for words in found["words"])
    return (SEATED if agent.lane in (MASTER_LANE, SLAVE) else TASKED).format(
        lane=agent.lane,
        task=agent.task,
        slug=slug,
        slot=found["slot"],
        name=agent.name,
        cause=REFUSED_CAUSE.format(slot=found["slot"], name=agent.name),
        waiting=WAITING.format(name=agent.name, quoted=quoted) if quoted else "",
        first=FIRST if quoted else "",
    )


def accounts() -> set[tuple[str, str]]:
    return {
        (balancer.HARNESS, result.account)
        for _, result in balancer.cached_observations()
        if result.provider_status == balancer.REVOKED
    }


def on_revoked(agent: AgentRecord) -> bool:
    return bool(agent.account) and (agent.harness, agent.account) in accounts()


def _cause(agent: AgentRecord) -> str:
    return CAUSE.format(harness=agent.harness, account=agent.account)


def worker_handoff(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> dict:
    text = store.handoff(slug, agent.task) or WORKER.format(
        task=agent.task, cause=_cause(agent), account=agent.account, name=agent.name
    )
    return transfers.record(store, slug, agent, REASON, text, now_ms)


def recycle_master(slug: str, store: RedisStore, ledger, agent: AgentRecord, now_ms: int) -> None:
    text = MASTER.format(slug=slug, cause=_cause(agent), account=agent.account, name=agent.name)
    master_stall.recycle(slug, store, ledger, agent, text, now_ms, REASON)
