"""The time limits the operator typed in a master pane, one file each beside the checkpoints: caught from his words
when he types, told to the master, refused past the deadline until an expert runs, closed only on a commit on dev."""

import json
import re
from argparse import Namespace
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from subprocess import DEVNULL, Popen, run

from scripts import owned_launches
from scripts.swarm import checkpoints, order_limits
from scripts.swarm.store import RedisStore, SwarmError

OPEN, CLOSED, DROPPED = "open", "closed", "dropped"
DEV = "origin/dev"
COMMAND = "agentihooks seat limits"
CAUGHT = (
    "TIME LIMIT CAUGHT in the operator's words just now and kept by code. Start your answer to him with this line, "
    "so he sees it was caught:"
)
STATUS = (
    "OPERATOR TIME LIMITS open in this seat. Only words he types move one. Close one with "
    f'{COMMAND} close ID --commit SHA --seen "<one line on what was seen live>", the commit on dev; '
    f'drop a wrong catch with {COMMAND} drop ID "<reason>":'
)
STILL = f" Skip this when {COMMAND} no longer lists it or shows an expert on it."
HALF = "HALF THE TIME of an operator time limit is gone. "
PASSED = "An operator time limit has PASSED and is not closed. Start an expert on that order now. "
REFUSAL = (
    "BLOCKED: an operator time limit has passed and is not closed. Start an expert on that order before any other "
    "builder (agentihooks swarm {slug} expert start MISSION, or agentihooks init-agent with the expert profile); "
    f"close it with {COMMAND} close, or drop a wrong catch with {COMMAND} drop."
)
QUICK_REFUSAL = (
    "BLOCKED: a time limit has passed or a task is held, and nobody is on it. Put somebody on it before any other "
    'builder: hand it to an engineer with agentihooks quick send SEAT "ID and what to do", or start a sub agent with '
    f'expert in its name. A wrong one ends with {COMMAND} drop ID "<reason>" --slug {{folder}}'
)
CLOSING = (
    "a limit closes with --commit SHA, a commit on dev made after the limit was set, "
    'and --seen "<one line on what was seen live>"'
)


@dataclass(frozen=True)
class Kept:
    """One limit: his words, when he set it, when it is due, since when an expert is on it and which one, and how it
    ended."""

    id: str
    words: str
    phrase: str
    set_at: str
    due: str
    state: str = OPEN
    expert: str = ""
    commit: str = ""
    note: str = ""
    who: str = ""


def quick(slug: str) -> bool:
    """Whether the slug is the folder of a quick swarm, which keeps its limits itself and has no scheduler."""
    return Path(slug).is_absolute()


def directory(slug: str) -> Path:
    """The limits beside the swarm's checkpoints; for the absolute folder of a quick swarm, inside that folder."""
    return checkpoints.directory(slug).parent / "limits"


def save(slug: str, limit: Kept) -> Kept:
    root = directory(slug)
    root.mkdir(parents=True, exist_ok=True)
    partial = root / f".{limit.id}.partial"
    partial.write_text(json.dumps(asdict(limit)))
    partial.replace(root / f"{limit.id}.json")
    return limit


def kept(slug: str) -> list[Kept]:
    """Every limit of the swarm's master pane, oldest first; a file that cannot be read, or whose fields are no
    text or whose times carry no zone, is left out."""
    found: list[Kept] = []
    for path in directory(slug).glob("*.json"):
        try:
            limit = Kept(**json.loads(path.read_bytes()))
            text = all(isinstance(value, str) for value in asdict(limit).values())
            zoned = all(datetime.fromisoformat(stamp).utcoffset() is not None for stamp in (limit.set_at, limit.due))
        except (OSError, ValueError, TypeError):
            continue
        found += [limit] if text and zoned else []
    return sorted(found, key=lambda limit: (limit.set_at, len(limit.id), limit.id))


def opened(slug: str) -> list[Kept]:
    return [limit for limit in kept(slug) if limit.state == OPEN]


def span(seconds: float) -> str:
    minutes = int(abs(seconds)) // 60
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def line(limit: Kept, now: datetime) -> str:
    """One limit in one line: its id, when it is due, how long it has left or how late it is, since when an expert
    is on it, and his words."""
    due = datetime.fromisoformat(limit.due)
    left = (due - now).total_seconds()
    when = f"{span(left)} left" if left > 0 else f"{span(left)} LATE"
    if limit.expert:
        since = datetime.fromisoformat(limit.expert).astimezone(UTC)
        when += f", {limit.who or 'an expert'} is on it since {since:%Y-%m-%d %H:%M} UTC"
    return f'{limit.id}: due {due:%Y-%m-%d %H:%M} UTC, {when}. His words: "{limit.words}"'


def wake(slug: str, at: datetime, message: str) -> None:
    """A durable timer to the master seat through the scheduler; a timer that cannot start changes nothing else."""
    command = ["agentihooks", "timer", "add", "--at", at.isoformat(timespec="seconds"), "--seat", f"master@{slug}"]
    try:
        owned_launches.job(
            lambda: Popen([*command, message], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, start_new_session=True)
        )
    except OSError:
        return


def fresh(slug: str, start: datetime) -> str:
    """An id no limit of the swarm holds yet: the month, day and time it was set, numbered when two share a second."""
    taken = {limit.id for limit in kept(slug)}
    base = f"{start:%m%d-%H%M%S}"
    return next(name for name in (base, *(f"{base}-{count}" for count in range(2, 1000))) if name not in taken)


def hold(slug: str, words: str, due: datetime, now: datetime, phrase: str = "") -> Kept:
    """Keep a limit on the given words and wake the master seat at half its time and at its deadline; the quick tick
    tells a quick master instead."""
    start, end = now.astimezone(UTC), due.astimezone(UTC)
    stamps = (start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds"))
    limit = save(slug, Kept(fresh(slug, start), words, phrase, *stamps))
    if end > start and not quick(slug):
        wake(slug, start + (end - start) / 2, HALF + line(limit, start + (end - start) / 2) + STILL)
        wake(slug, end, PASSED + line(limit, end) + STILL)
    return limit


def notices(slug: str, now: datetime) -> list[str]:
    """The half time and deadline messages of the open limits that were not given yet, in one when the deadline came
    before the half time was told; a limit due at once and a limit an expert is on have none."""
    found: list[str] = []
    for limit in opened(slug):
        start, end = datetime.fromisoformat(limit.set_at), datetime.fromisoformat(limit.due)
        if limit.expert or end <= start or now < start + (end - start) / 2:
            continue
        stage, text = ("passed", PASSED) if now >= end else ("half", HALF)
        given = directory(slug) / f"{limit.id}.{stage}"
        if not given.exists():
            if text == PASSED and not given.with_suffix(".half").exists():
                text = HALF + PASSED
            given.touch()
            found.append(text + line(limit, now) + STILL)
    return found


def assign(slug: str, words: str, now: datetime) -> None:
    """Mark each passed limit whose id the words name as worked on, which opens the builders."""
    for limit in late(slug, now):
        if limit.id in re.findall(r"[\w-]+", words):
            save(slug, replace(limit, expert=now.isoformat(timespec="seconds")))


def quotes(text: str, limit: Kept) -> bool:
    """Whether the text names the limit's id or repeats all his words in order, whatever its line breaks, quote marks
    and punctuation."""
    said, told = (
        " ".join(order_limits.plain(word) for word in part.split() if any(char.isalnum() for char in word))
        for part in (limit.words, text)
    )
    return limit.id in re.findall(r"[\w-]+", text) or (bool(said) and f" {said} " in f" {told} ")


def staff(slug: str, text: str, who: str, started: datetime) -> None:
    """Name the expert on each open limit that its order text quotes, before the deadline or after it. A limit that has
    a name keeps it, and an expert that started before he set the limit is not on it."""
    for limit in opened(slug):
        if not limit.who and started >= datetime.fromisoformat(limit.set_at) and quotes(text, limit):
            since = limit.expert or started.isoformat(timespec="seconds")
            save(slug, replace(limit, expert=since, who=who))


def leave(slug: str, who: str) -> None:
    """Take a stopped expert off its open limits: past the deadline they refuse the builders again."""
    for limit in opened(slug):
        if limit.who == who:
            save(slug, replace(limit, expert="", who=""))


def catch(slug: str, words: str, now: datetime) -> Kept | None:
    """The limit the operator's words set, kept at once; None when they set none."""
    found = order_limits.caught(words, now)
    if found is None:
        return None
    return hold(slug, order_limits.typed_only(words).strip(), found.at, now, found.phrase)


def late(slug: str, now: datetime) -> list[Kept]:
    return [limit for limit in opened(slug) if not limit.expert and datetime.fromisoformat(limit.due) <= now]


def refusal(slug: str, now: datetime, expert: bool = False) -> str:
    """Why a master may start no builder now: his words and how late each passed limit is; empty when none is.
    A call that starts an expert marks every passed limit as worked by one, which opens the builders, and passes."""
    found = late(slug, now)
    if expert:
        for limit in found:
            save(slug, replace(limit, expert=now.isoformat(timespec="seconds")))
        return ""
    head = QUICK_REFUSAL.format(folder=slug) if quick(slug) else REFUSAL.format(slug=slug)
    return "\n".join((head, *(line(limit, now) for limit in found))) if found else ""


def live_refusal(store: RedisStore, slug: str, now: datetime) -> str:
    from scripts.handoff import check
    from scripts.swarm import expert_lineage, expert_mission, hold_expiry

    if not hold_expiry.live(store.redis, "order-expert"):
        return ""
    found = [limit for limit in opened(slug) if datetime.fromisoformat(limit.due) <= now]
    active = [row for row in expert_lineage.running(store, slug) if row.state == expert_lineage.RUNNING]
    orders: dict[str, str] = {}
    for row in active:
        try:
            orders[row.id] = check.section(expert_lineage.mission(store, slug, row), expert_mission.HEADINGS[0])
        except SwarmError:
            continue
    refused: list[Kept] = []
    for limit in found:
        matching = [
            row
            for row in active
            if row.started_at >= int(datetime.fromisoformat(limit.set_at).timestamp() * 1000)
            and row.id in orders
            and quotes(orders[row.id], limit)
        ]
        named = next((row for row in matching if row.id == limit.who), None)
        if named is None and not any(row.id == limit.who for row in active):
            named = next(iter(matching), None)
            if named is not None:
                save(
                    slug,
                    replace(
                        limit,
                        who=named.id,
                        expert=datetime.fromtimestamp(named.started_at / 1000, UTC).isoformat(timespec="seconds"),
                    ),
                )
        if named is None:
            refused.append(limit)
    return "\n".join((REFUSAL.format(slug=slug), *(line(limit, now) for limit in refused))) if refused else ""


def status(slug: str, now: datetime) -> str:
    """The open limits of the seat with how late each is, under the line that says how one is closed or dropped."""
    lines = [line(limit, now) for limit in opened(slug)]
    return "\n".join((STATUS, *lines)) if lines else ""


def told(slug: str, caught: Kept | None, now: datetime) -> str:
    """What the master reads when the operator types: the catch of this message, then every open limit."""
    parts = [status(slug, now)]
    if caught:
        due = datetime.fromisoformat(caught.due)
        shown = f'Time limit caught: due {due:%Y-%m-%d %H:%M} UTC ("{caught.phrase}").'
        parts.insert(0, f'{CAUGHT}\n{shown} Wrong catch: {COMMAND} drop {caught.id} "<reason>".')
    return "\n".join(part for part in parts if part)


def block(slug: str) -> str:
    """What a new master of the seat reads first: the open limits, then the operator's words of the last day."""
    held = status(slug, datetime.now(UTC))
    return (f"{held}\n\n" if held else "") + checkpoints.spoken(slug)


def one(slug: str, ident: str) -> Kept:
    found = [limit for limit in opened(slug) if limit.id == ident]
    if not found:
        raise ValueError(f"no open time limit {ident or '(no id given)'}; {COMMAND} lists them")
    return found[0]


def landing(slug: str, git: list[str]) -> str:
    """The branch a commit must be on: dev, or for a quick swarm in a repository without dev its default branch."""
    has_dev = run([*git, "rev-parse", "--verify", "--quiet", DEV], capture_output=True).returncode == 0
    return DEV if has_dev or not quick(slug) else "origin/HEAD"


def close(slug: str, ident: str, commit: str, seen: str, repo: Path) -> Kept:
    """Close a limit on a commit on dev that was made after the limit was set and one line on what was seen live;
    anything less is refused."""
    limit = one(slug, ident)
    if not (commit and seen.strip()):
        raise ValueError(CLOSING)
    git = ["git", "-C", str(repo)]
    branch = landing(slug, git)
    on_dev = run([*git, "merge-base", "--is-ancestor", commit, branch], capture_output=True).returncode == 0
    made = run([*git, "show", "-s", "--format=%cI", commit], capture_output=True, text=True).stdout.strip()
    if not (on_dev and made and datetime.fromisoformat(made) >= datetime.fromisoformat(limit.set_at)):
        raise ValueError(f"commit {commit} is not on {branch} in {repo} or is older than the limit; {CLOSING}")
    return save(slug, replace(limit, state=CLOSED, commit=commit, note=seen.strip()))


def drop(slug: str, ident: str, reason: str) -> Kept:
    """Drop a wrong catch and keep the reason."""
    limit = one(slug, ident)
    if not reason.strip():
        raise ValueError(f'{COMMAND} drop {ident} "<reason>" needs the reason')
    return save(slug, replace(limit, state=DROPPED, note=reason.strip()))


def command(args: Namespace, slug: str, cwd: Path) -> str:
    """The seat limits command: list the open limits, close one, drop one, or hold one that is due at once."""
    now = datetime.now(UTC)
    if args.action == "hold":
        return f"held {hold(slug, args.id or '', now, now).id}"
    if args.action == "close":
        return f"closed {close(slug, args.id or '', args.commit, args.seen, cwd).id}"
    if args.action == "drop":
        return f"dropped {drop(slug, args.id or '', args.reason).id}"
    return status(slug, now) or "none"
