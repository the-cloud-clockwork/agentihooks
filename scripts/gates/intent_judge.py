"""The rounds and the judge of a direct landing whose plan verdict stands.

A direct landing has no pull request whose head could count a fix round, so the intent gate notes each new commit link
a refused close gives. `swarm trace-plan` counts the noted commits that are on dev and name the task. The first is the
landing itself and counts no round, and neither does a commit the judge was already shown. After ROUNDS rounds it sends
the finding and the agent's own answer to the judge, and only a later comment of that judge closes the task or sends it
back to new rounds. Rounds alone never pass a task.
"""

import re
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath
from typing import Any

from scripts.gates import identity, plan_verdicts
from scripts.gates.base import Who
from scripts.gates.verdicts import Verdicts
from scripts.swarm import naming, trace_plan
from scripts.swarm_ledger import ledger_kinds

GATE = "intent"
ROUNDS = 2
MET, UNMET, ANSWER = "intent met:", "intent unmet:", "answer:"
CARRIED = ("landed", "spent", "judge", "asked", "word")
VERDICT_FIELDS = ("verdict", "reason", "at")
MASTER = "master"
MASTER_SEAT = re.compile(rf"{MASTER}(?:-\d+)?")
SHA_LENGTH = 40
_identity: Any = identity
_naming: Any = naming


def carried(record: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    """Return what a new refusal of the same task text keeps of ``record``: the rounds, the question and the judge,
    which is the one the contract of ``task`` named at the first refusal."""
    kept = {key: record[key] for key in CARRIED if key in record}
    contract: dict[str, str] = task.get("contract") or {}
    return {"judge": contract.get("judge", "").strip(), **kept}


def held(record: dict[str, Any], covered: dict[str, Any] | None) -> bool:
    """Return whether ``record`` waits for its judge, so nothing but a coverage ruling of that judge, given after the
    question, has the plan judged again."""
    asked = record.get("asked")
    if not asked:
        return False
    return covered is None or covered["at"] <= asked["at"] or not speaks(covered["by"], asked["judge"], "")


def speaks(by: str, judge: str, claimant: str) -> bool:
    """Return whether a comment of ``by`` is the word of ``judge``: the agent itself, any master for a master seat, or
    the operator, and never the agent that holds the task."""
    if by == claimant:
        return False
    return by in (judge, naming.OPERATOR) or (_master_seat(judge) and trace_plan.rules(by))


def _master_seat(address: str) -> bool:
    return bool(MASTER_SEAT.fullmatch(address.partition("@")[0])) and _naming.parse(address) is None


def note(state: Any, who: Who, record: dict[str, Any], command: str) -> dict[str, Any]:
    """Keep each new commit link a refused close gives in ``record``, unless its judge was asked. The links are proven
    at the plan trace: a gate that waited for GitHub past its time limit would let the close through. Links the shared
    store does not take stay on this machine."""
    links: list[str] = list(record.get("landed") or [])
    if record.get("asked"):
        return record
    known = {link[-SHA_LENGTH:] for link in [*record.get("spent", []), *links]}
    fresh = [link for link in dict.fromkeys(_given(command)) if link[-SHA_LENGTH:] not in known]
    if not fresh:
        return record
    try:
        noted = _write(state, who, record, landed=[*links, *fresh])
    except OSError:
        return record
    plan_verdicts.put(state.slug, who.task, noted, state.home)
    return noted


def _free(record: dict[str, Any]) -> int:
    """Return how many commits of ``record`` count no round: the landing itself, until a judge was shown it."""
    return 0 if "spent" in record else 1


def _rounds(record: dict[str, Any]) -> int:
    return max(len(record.get("landed") or []) - _free(record), 0)


def _given(command: str) -> Iterator[str]:
    """The commit links the `swarm done --commit` calls of ``command`` name."""
    commands: list[list[str]] = list(_identity.simple_commands(command))
    for words in commands:
        index: int | None = _identity.program_index(words)
        if index is None or PurePosixPath(words[index]).name != "agentihooks":
            continue
        rest = words[index + 1 :]
        if rest[:1] != ["swarm"] or rest[2:3] != ["done"]:
            continue
        for at, word in enumerate(rest):
            value = rest[at + 1] if word == "--commit" and at + 1 < len(rest) else word.removeprefix("--commit=")
            if ledger_kinds.COMMIT_LINK.fullmatch(value) and word.startswith("--commit"):
                yield value


def _write(state: Any, who: Who, record: dict[str, Any], **changed: Any) -> dict[str, Any]:
    """Write ``record`` with its ``changed`` fields on this machine; a None drops its field."""
    merged = {**record, **changed}
    fields = {key: value for key, value in merged.items() if key not in VERDICT_FIELDS and value is not None}
    return state.write(who.task, merged["verdict"], merged["reason"], merged["at"], **fields)


def _keep(state: Any, who: Who, record: dict[str, Any], **changed: Any) -> dict[str, Any]:
    """Write ``record`` with its ``changed`` fields here and for the other machines."""
    kept = _write(state, who, record, **changed)
    plan_verdicts.share(state.slug, who, kept, state.home)
    return kept


def next_step(slug: str, record: dict[str, Any]) -> str:
    """Return what a refused close says about the rounds of ``record``."""
    retrace = f"agentihooks swarm {slug} trace-plan"
    if asked := record.get("asked"):
        return f"The finding is with its judge {asked['judge']}. Once the judge answered, run {retrace}, then close."
    rounds = _rounds(record)
    links: list[str] = list(record.get("landed") or [])
    excluded = f"The first recorded commit {links[0]} counts no fix round. " if links and _free(record) else ""
    accounting = (
        f"Recorded commit links: {', '.join(links) or 'none'}. {excluded}"
        f"{rounds} of {ROUNDS} recorded fix rounds, pending verification. "
        "Only distinct links supplied to refused done --commit calls are recorded; "
        "repairs already on dev, including those before the first refusal, are not discovered automatically. "
        f"Run {retrace} to verify that recorded commits are on dev and name the task. "
        "Fix rounds alone do not clear this finding."
    )
    if rounds < ROUNDS:
        return f"Run fix round {rounds + 1} of {ROUNDS}. {accounting}"
    return f"Both fix rounds are used. {_answer_step(slug)} {accounting}"


def _answer_step(slug: str) -> str:
    return (
        "Write your own answer to the finding as a comment on the task that starts with Answer: and then run "
        f"agentihooks swarm {slug} trace-plan, which sends both to the judge."
    )


def settle(
    store: Any, doc: dict[str, Any], who: Who, checked: dict[str, str] | None, now_ms: int
) -> dict[str, str] | None:
    """Return the plan verdict ``checked`` after the rounds of a direct landing: unchanged while they run, with the
    next step once they are used, and the judge's word once it is given."""
    if checked is None:
        return None
    state: Any = Verdicts(who.swarm, GATE)
    record: dict[str, Any] | None = state.read(who.task)
    if not record or record["verdict"] != trace_plan.FAIL or not record.get("planned"):
        return checked
    task: dict[str, Any] = next(row for row in doc["tasks"] if row["id"] == who.task)
    if record.get("asked"):
        return _heard(store, task, state, who, record, now_ms)
    if not record.get("landed"):
        return checked
    landed, unread = _on_dev(task, record["landed"], _free(record) + ROUNDS)
    if unread:
        return _refused(record, f"GitHub did not answer for {unread}; run trace-plan again.")
    if landed != record["landed"]:
        record = _keep(state, who, record, landed=landed)
    rounds = _rounds(record)
    if rounds < ROUNDS:
        return _refused(record, f"{rounds} of {ROUNDS} fix rounds are on dev and name the task.")
    word: dict[str, Any] = record.get("word") or {}
    since = max(record["at"], word.get("at", 0))
    answer = _newest(task, ANSWER, lambda by: by == who.name, since)
    if answer is None:
        return _refused(record, _answer_step(who.swarm))
    return _ask(store, state, who, record, answer)


def _refused(record: dict[str, Any], step: str) -> dict[str, str]:
    return {"verdict": record["verdict"], "reason": record["reason"], "next": step}


def _on_dev(task: dict[str, Any], links: list[str], most: int) -> tuple[list[str], str]:
    """Return the first ``most`` of ``links`` that dev holds under the name of ``task``, and a link GitHub did not
    answer for, if any."""
    from scripts.swarm import done_gate, ledger_events

    found: list[str] = []
    for link in links:
        message = ledger_events.landed(link)
        if message is None:
            return links, link
        if message and done_gate.names_task(task, message, link.partition("/commit/")[0]):
            found.append(link)
        if len(found) == most:
            break
    return found, ""


def _newest(task: dict[str, Any], mark: str, by: Callable[[str], bool], since: int) -> dict[str, Any] | None:
    """Return the newest comment on ``task`` after ``since`` whose text starts with ``mark`` and gives a reason, of an
    author ``by`` accepts. An edited one does not count: another hand may have changed it under the same name."""
    comments: list[dict[str, Any]] = task.get("comments") or []
    found: list[dict[str, Any]] = []
    for comment in comments:
        text: str = comment["text"].strip()
        reason = text[len(mark) :].strip()
        stands = not comment.get("deleted") and not comment.get("edited_at") and (comment.get("at") or 0) > since
        if stands and reason and text.lower().startswith(mark) and by(comment["by"]):
            found.append({"id": comment["id"], "by": comment["by"], "at": comment["at"], "text": reason})
    return max(found, key=_at, default=None)


def _at(comment: dict[str, Any]) -> int:
    return comment["at"]


def _judge(store: Any, who: Who, named: str) -> str:
    """Return who is asked: the live agent or the master seat of this swarm ``named``, else the lead master seat."""
    from scripts.inbox.seats import seat_address

    if _master_seat(named) and named.endswith(f"@{who.swarm}"):
        return named
    if _naming.parse(named) and named != who.name:
        if any(agent.state != "finished" for agent in store.agents_named(who.swarm, [named])):
            return named
    return seat_address(who.swarm, MASTER)


def _ask(store: Any, state: Any, who: Who, record: dict[str, Any], answer: dict[str, Any]) -> dict[str, str]:
    """Send the finding and ``answer`` to the judge, then keep whom ``record`` waits for."""
    from scripts.inbox import outbox
    from scripts.inbox.store import InboxStore

    judge = _judge(store, who, record.get("judge", ""))
    item = outbox.stable_id("intent-judge", who.swarm, who.task, judge, answer["id"])
    text = (
        f"You judge task {who.task}: it landed {ROUNDS} fix rounds on dev and its intent finding still stands. "
        f"Finding and shortfall: {record['reason']} Landed: {', '.join(record['landed'])}. "
        f"Answer of {who.name}: {answer['text']} Only your word closes it. Write it as a comment on the task with "
        f'agentihooks api --slug {who.swarm} --as <your name> comment tasks/{who.task} "Intent met: <why>" to close '
        'it, or "Intent unmet: <what is missing>" to send it back, then answer this message.'
    )
    message = outbox.Post(who.name, judge, text, ref=f"tasks/{who.task}", task=who.task, item=item)
    outbox.post(InboxStore(store.redis), message)
    asked = {"judge": judge, "at": answer["at"], "answer": answer, "item": item}
    return _refused(_keep(state, who, record, asked=asked), _wait_step(who.swarm, asked))


def _wait_step(slug: str, asked: dict[str, Any]) -> str:
    return (
        f"The finding and your answer are with the judge {asked['judge']}: run agentihooks swarm {slug} wait --on "
        f"reply {asked['item']}, then trace-plan again."
    )


def _heard(
    store: Any, task: dict[str, Any], state: Any, who: Who, record: dict[str, Any], now_ms: int
) -> dict[str, str]:
    """Write the word of the judge ``record`` waits for, or ask the master seat once that judge has ended."""
    asked = record["asked"]

    def judge(by: str) -> bool:
        return speaks(by, asked["judge"], who.name)

    words = [(mark, _newest(task, mark, judge, asked["at"])) for mark in (MET, UNMET)]
    given = [(mark, word) for mark, word in words if word is not None]
    if not given:
        if _judge(store, who, asked["judge"]) != asked["judge"]:
            return _ask(store, state, who, record, asked["answer"])
        return _refused(record, _wait_step(who.swarm, asked))
    mark, word = max(given, key=lambda pair: pair[1]["at"])
    finding = record.get("finding") or record["reason"]
    met = mark == MET
    ruled = f"{word['by']} ruled that the work {'meets' if met else 'does not meet'} its intent: {word['text']}"
    kept = _keep(
        state,
        who,
        record,
        verdict=trace_plan.PASS if met else trace_plan.FAIL,
        reason=ruled if met else f"{finding}; {ruled}",
        at=now_ms,
        landed=None,
        spent=None if met else [*record.get("spent", []), *record["landed"]],
        asked=None,
        word=word,
        finding=finding,
    )
    return {"verdict": kept["verdict"], "reason": kept["reason"]}
