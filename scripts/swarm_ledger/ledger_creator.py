"""Who may create a ledger or a swarm.

In the shared ledger folder only a master seat or the operator creates one, and only for at least three tasks unless
the operator asked. Any other folder takes any port, as the server allows; a swarm there needs its own store. No swarm
session, a master included, creates in another folder while its ledgers land in the shared database.
"""

from collections.abc import Mapping

MIN_TASKS = 3
CREATORS = ("master", "operator")
QUOTE_WORDS = 3
CALLER = (
    "only a master or the operator creates a ledger or a swarm in the shared ledger folder; run a proof on a "
    "scratch ledger folder (LEDGER_DIR)"
)
DATABASE = (
    "LEDGER_DIR names a scratch folder but AGENTIHOOKS_SWARM_DATABASE_URL names the shared database, where the ledger "
    "would land; unset LEDGER_DIR for the shared store, or set AGENTIHOOKS_SWARM_DATABASE_URL to empty for a scratch one"
)
REDIS = (
    "a swarm on a scratch ledger folder needs its own store: create it in a stack with agentihooks swarm init, or set "
    "AGENTIHOOKS_SWARM_REDIS_URL to a proof Redis"
)
FLOOR = (
    "a ledger or swarm in the shared ledger folder needs at least {need} tasks and this one has {have}; pass "
    "--operator-asked with the operator's words asking for it"
)


def caller(environ):
    if not environ.get("AGENTIHOOKS_SWARM"):
        return "operator"
    return environ.get("AGENTIHOOKS_SWARM_LANE")


def operator_asked(environ, quote) -> bool:
    if len(str(quote).split()) < QUOTE_WORDS:
        return False
    name = environ.get("AGENTIHOOKS_AGENT_NAME")
    if not name:
        return caller(environ) == "operator"
    from scripts.swarm_ledger import ports

    operator_words = ports.hooks().operator_words

    return bool(operator_words.matching(name, quote))


def shared(environ) -> bool:
    from scripts.swarm_ledger.ledger_link import shared_directory

    return shared_directory(environ=environ)


def creator_refusal(environ: Mapping[str, str]) -> str:
    """Why this session may not create a ledger here; an empty string when it may."""
    from scripts.swarm_ledger.repository import postgres

    if shared(environ):
        return "" if caller(environ) in CREATORS else CALLER
    return DATABASE if environ.get("AGENTIHOOKS_SWARM") and postgres.url(environ) else ""


def swarm_refusal(environ: Mapping[str, str]) -> str:
    """Why this session may not create a swarm here: a proof swarm also needs a store of its own, which a stack that
    creates its own store has."""
    from scripts.events.config import creates_store
    from scripts.swarm_ledger import ports

    DEFAULT_URL = ports.swarm().store.DEFAULT_URL

    refused = creator_refusal(environ)
    if refused or shared(environ) or creates_store(environ):
        return refused
    return REDIS if environ.get("AGENTIHOOKS_SWARM_REDIS_URL", "") in ("", DEFAULT_URL) else ""


def floor_refusal(environ, tasks, asked) -> str:
    """Why a ledger or swarm in the shared folder holds too few tasks; an empty string when it holds enough."""
    if tasks >= MIN_TASKS or not shared(environ) or operator_asked(environ, asked):
        return ""
    return FLOOR.format(need=MIN_TASKS, have=tasks)


def content_tasks(content) -> int:
    """A new ledger's least task count: its listed tasks, or one per phase when there are more phases."""
    return max(len(content.get("tasks", [])), len(content.get("phases", [])))


def swarm_tasks(doc: dict) -> int:
    """A swarm ledger's tasks, counting each phase that has no task yet as one."""
    tasks = doc.get("tasks", [])
    filled = {task.get("phase") for task in tasks}
    return len(tasks) + sum(phase.get("id") not in filled for phase in doc.get("phases", []))
