import json
import os
import re
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hooks.config import AGENTIHOOKS_HOME, COMPACT_LIMIT, HANDOFF_MARGIN
from hooks.context import keep_going, master_coding
from hooks.context._strip import shell_texts
from hooks.context.context_usage import left_pct, used_tokens
from scripts import shell_text
from scripts.aicode_tokens import atomic_write
from scripts.codex_context import codex_context
from scripts.gates.identity import program_index, simple_commands
from scripts.handoff import check as handoff_check
from scripts.quick import grace as quick_grace
from scripts.quick import handoff as quick_handoff
from scripts.quick import paths as quick_paths
from scripts.quick.layout import MASTER
from scripts.quick.member import Member
from scripts.quick.member import find as find_member
from scripts.quick.registry import PENDING
from scripts.swarm import expert_launch, naming

_INSTRUCTIONS = (
    "in Handoff v2 form: the line # Handoff v2, then ## Intent, ## Done, ## Stopped at, ## Decisions and promises, "
    "## Next and ## Read first, each once and in that order, None under a heading with nothing to say, and "
    "<!-- handoff complete --> as the last line. Every Done bullet carries its evidence or the word hypothesis; "
    "Read first lists addresses (an issue or pull request link, ledger:<slug>/<kind>/<id>, workspace:<task>/progress, "
    "recap:<seat>, inbox:<id>), each with the question it answers; no file paths, line numbers or credential values. "
    "Write it and a recap (what you did, where you stopped, what you "
    "promised) to files under ~/scratchpad, record any lesson for your seat with "
    '`agentihooks swarm {slug} learned "<lesson>"`, then run `agentihooks swarm {slug} handoff <doc> --recap <recap>` '
    "and stop. A successor continues the task from them."
)
_EXPERT_INSTRUCTIONS = (
    "in expert handoff form, as the expert-handoff skill lays it out: the line # Expert handoff, then ## Mission, "
    "## Done, ## Pending, ## Assumptions, ## Tests, ## Validation, ## Stopped at, ## Decisions and promises, ## Next "
    "and ## Read first, each once and in that order, None under a heading with nothing to say, and "
    "<!-- handoff complete --> as the last line. Mission opens with the mission line that "
    "`agentihooks swarm {slug} expert mission` prints. Every deliverable of the mission is named once, by a Done or "
    "a Pending bullet that starts D and its number. Every Done, Tests and Validation bullet carries its evidence or "
    "the word hypothesis; Read first lists addresses (an issue or pull request link, mission:<slug>/<sha256>, "
    "recap:<seat>, inbox:<id>), each with the question it answers; no file paths, line numbers or credential "
    "values. Write it to a file under ~/scratchpad, record any lesson for your seat with "
    '`agentihooks swarm {slug} learned "<lesson>"`, then run `agentihooks swarm {slug} handoff <doc>` and stop. '
    "The next expert of your lineage continues the mission from it."
)
_HEAD = "CONTEXT RECYCLE — this session holds {used}k tokens, at or over the {limit}k limit. Write a handoff document "
_DIRECTIVE = _HEAD + _INSTRUCTIONS
_ORDERED = (
    "HANDOFF ORDERED — the operator typed it in this pane and the context limit is back. Take no further work and hand "
    "off now, whatever the size of this session. Write a handoff document "
)
_COUNTS_AGAIN = (
    " A handoff his keep going took back counts again from now on, so your seat passes on even without a new one: "
    "write the new one before you end this turn."
)
WINDOW_LEFT_PCT = 5
_QUICK_INSTRUCTIONS = (
    "in Handoff v2 form: the line # Handoff v2, then ## Intent, ## Done, ## Stopped at, ## Decisions and promises, "
    "## Next and ## Read first, each once and in that order, None under a heading with nothing to say, and "
    "<!-- handoff complete --> as the last line. Every Done bullet carries its evidence or the word hypothesis; "
    "Read first lists addresses (an issue or pull request link, seat:<seat>), each with the question it answers; "
    "no file paths, line numbers or credential values. Write it to {handoff}, put any lesson for your seat in "
    "{learned}, then run `agentihooks quick handoff{reason}` and stop. Your successor starts in this same pane from it."
)
_QUICK_ALLOWED = (
    " Until the handoff every tool call is denied except reading files (cat, head, tail, ls, wc, grep and git status, "
    "log, diff, show in the shell), writing under ~/scratchpad and `agentihooks quick handoff`, each as one command."
)

_ALLOWED_UNTIL = (
    " Until the handoff every tool call is denied except reading files (cat, head, tail, ls, wc, grep and git status, "
    "log, diff, show in the shell), writing the handoff document"
)
_ALLOWED_ALSO = (
    "`agentihooks swarm {slug} learned` and `agentihooks api` comment, say, leave and ack, each as one command."
)
_ALLOWED = (
    _ALLOWED_UNTIL + " under ~/scratchpad, `agentihooks swarm {slug} handoff <doc> [--recap <recap>]`, " + _ALLOWED_ALSO
)
_EXPERT_ALLOWED = (
    _ALLOWED_UNTIL
    + " or the mission proof under ~/scratchpad, `agentihooks swarm {slug} expert mission`, "
    + "`agentihooks swarm {slug} handoff <doc>`, `agentihooks swarm {slug} expert complete <proof>`, "
    + _ALLOWED_ALSO
)

_READ_TOOLS = frozenset({"Read", "Glob", "Grep", "LS", "NotebookRead"})
_WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit"})
_LEDGER_STEPS = frozenset({"comment", "say", "leave", "ack"})
_READ_COMMANDS = frozenset({"cat", "head", "tail", "ls", "wc", "grep"})
_READ_GIT = frozenset({"status", "log", "diff", "show"})
_SUBSTITUTION = ("`", "$(", "<(", ">(", "\n")
_PATCH_TARGET = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.MULTILINE)


def _used(session_id: str) -> int | None:
    used = used_tokens(session_id)
    if used is None:
        codex = codex_context(session_id)
        used = codex.used if codex else None
    return used


def _overrun(session_id: str, environ) -> tuple[str, int] | None:
    slug = _swarm_of(os.environ if environ is None else environ, session_id)
    used = _used(session_id) if slug and session_id else None
    if used is None or used < _gate_limit(_limit(session_id)) * 1000 or keep_going.held(session_id):
        return None
    return slug, used


def _gate_limit(compact_limit: int | None = None) -> int:
    return (COMPACT_LIMIT if compact_limit is None else compact_limit) + HANDOFF_MARGIN


def _marker(session_id: str, stage: str) -> Path:
    return AGENTIHOOKS_HOME / "context_usage" / f"{session_id}.{stage}"


def _swarm_of(environ, session_id: str = "") -> str:
    if environ.get("AGENTIHOOKS_SWARM_LANE") == naming.OPERATOR:
        return ""
    name = environ.get("AGENTIHOOKS_AGENT_NAME")
    slug = (naming.legacy_slug(name) or environ.get("AGENTIHOOKS_SWARM")) if naming.lane_of(name) else ""
    if not session_id:
        return slug
    if not slug:
        return _pinned_swarm(session_id).get("swarm")
    if _used(session_id) is not None:
        pin_swarm(session_id, slug)
    return slug


def _pinned_swarm(session_id: str) -> dict:
    try:
        return json.loads(_marker(session_id, "swarm").read_bytes())
    except (OSError, ValueError):
        return {}


def _write_pin(session_id: str, slug: str, limit: int) -> None:
    pin = _marker(session_id, "swarm")
    pin.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(pin, json.dumps({"swarm": slug, "compact_limit": limit}).encode(), 0o600)


def pin_swarm(session_id: str, slug: str) -> None:
    if not _marker(session_id, "swarm").exists():
        _write_pin(session_id, slug, COMPACT_LIMIT)


def follow_limit(session_id: str, slug: str, configured: int) -> None:
    """Pin the limit the session's swarm is set to, 0 where it has none and the computer's own holds. A changed limit
    forgets the directives told under the old one, so the session is told again at the new."""
    pinned: dict[str, Any] = _pinned_swarm(session_id)
    if pinned.get("compact_limit") == configured:
        return
    before = _limit(session_id)
    _write_pin(session_id, pinned.get("swarm") or slug, configured)
    if _limit(session_id) != before:
        forget_told(session_id)


def forget_told(session_id: str) -> None:
    """Forget the directives this session was told, so each comes again when its size calls for it."""
    for stage in ("prepare", "recycle"):
        _marker(session_id, stage).unlink(missing_ok=True)


def pinned_slug(environ: Mapping[str, str], session_id: str) -> str:
    """The swarm this session is pinned to, pinning it first when its environment names one; empty when it has none."""
    if not session_id or not _swarm_of(environ, session_id):
        return ""
    pinned: dict[str, Any] = _pinned_swarm(session_id)
    return pinned.get("swarm", "")


def _limit(session_id: str) -> int:
    pinned: dict[str, Any] = _pinned_swarm(session_id)
    return pinned.get("compact_limit") or COMPACT_LIMIT


def over_limit(session_id: str, environ=None) -> str | None:
    overrun = _overrun(session_id, environ)
    return overrun[0] if overrun else None


def directive(
    session_id: str,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
    *,
    agent_id: str = "",
) -> str | None:
    if agent_id:
        return None
    if keep_going.closed(session_id):
        return limit_back(session_id)
    if keep_going.held(session_id):
        return _window_warning(session_id)
    env = os.environ if environ is None else environ
    slug = _swarm_of(env, session_id)
    found = None if slug else _quick(env)
    if grace := _grace_withdrawal(session_id, slug, found, env):
        return grace
    used = _used(session_id) if (slug or found) and session_id else None
    limit = _limit(session_id)
    if used is None or used < limit * 1000:
        return None
    hard = used >= _gate_limit(limit) * 1000
    marker = _marker(session_id, "recycle" if hard else "prepare")
    if marker.exists():
        return None
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    form = quick_instructions(found) if found else instructions(slug, env)
    if hard:
        return _HEAD.format(used=used // 1000, limit=_gate_limit(limit)) + form
    deadline = (now or datetime.now(timezone.utc)) + timedelta(minutes=25)
    return (
        f"HANDOFF PREPARATION — this session holds {used // 1000}k tokens. Write your handoff now. "
        f"Deadline: {deadline:%Y-%m-%d %H:%M UTC}, or before the {_gate_limit(limit)}k hard gate, whichever comes first. "
        + form
    )


def _window_left(session_id: str) -> float | None:
    """The percent of the model's own window the harness reports as left."""
    left = left_pct(session_id)
    if left is None and (codex := codex_context(session_id)) and codex.window:
        left = 100 - 100 * codex.used / codex.window
    return left


def _window_warning(session_id: str) -> str | None:
    """One line, once, for a session past its lifted limit whose model window is nearly full."""
    left = _window_left(session_id)
    marker = _marker(session_id, "window")
    if left is None or left >= WINDOW_LEFT_PCT:
        marker.unlink(missing_ok=True)
        return None
    if marker.exists():
        return None
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    return f"MODEL WINDOW: {left:.1f} percent of this model's own context window is left. Nothing is blocked."


def ordered(slug: str) -> str:
    """The directive for a handoff the operator ordered, whatever the size of the session."""
    return _ORDERED + _INSTRUCTIONS.format(slug=slug) + _COUNTS_AGAIN


def ordered_quick(folder: Path) -> str:
    """``ordered`` for the master of the quick swarm kept in ``folder``."""
    return _ORDERED + _quick_text(folder, MASTER, reason="") + _COUNTS_AGAIN


def limit_back(session_id: str) -> str:
    """The line a master gets when the compaction of its session has closed the keep going window."""
    limit = _limit(session_id)
    return (
        "KEEP GOING HAS ENDED: this session was compacted, so its context limit is back and only the operator can open "
        f"it again, by typing keep going. The handoff preparation comes at {limit}k and at {_gate_limit(limit)}k every "
        "tool call is blocked, those of your sub agents too: start no new ones, let each running one finish its piece "
        "and write its handoff before that. Tell him in one line that the window has closed."
    )


def _grace_withdrawal(session_id: str, slug: str, found: Member | None, environ: Mapping[str, str]) -> str | None:
    """The one line to tell a master whose own real compaction just withdrew the held handoff it asked for the
    context limit, or None: when neither a swarm nor a quick swarm master, when nothing was held, or when the
    held handoff was asked for another reason, such as quota, the operator's own word or a seat's retirement."""
    if not keep_going.grace_closed(session_id):
        return None
    if slug:
        from scripts.swarm import operator_grace

        name = environ.get("AGENTIHOOKS_AGENT_NAME", "")
        return operator_grace.note_compaction(slug, name, int(time.time() * 1000)) if name else None
    return quick_grace.note_compaction(found.folder) if found else None


def _expert(environ: Mapping[str, str]) -> bool:
    return naming.lane_of(environ.get("AGENTIHOOKS_AGENT_NAME")) == expert_launch.LANE


def _instructions(environ: Mapping[str, str]) -> str:
    return _EXPERT_INSTRUCTIONS if _expert(environ) else _INSTRUCTIONS


def instructions(slug: str, environ: Mapping[str, str]) -> str:
    """How this agent of swarm ``slug`` writes its handoff and hands it over, for any order that asks for one."""
    return _instructions(environ).format(slug=slug)


def _quick(environ: Mapping[str, str]) -> Member | None:
    return find_member(environ)


def quick_instructions(found: Member, reason: str = " --reason recycle") -> str:
    return _quick_text(found.folder, found.seat.seat, reason=reason)


def _quick_text(folder: Path, seat: str, reason: str = " --reason recycle") -> str:
    return _QUICK_INSTRUCTIONS.format(
        handoff=quick_paths.handoff(folder, seat), learned=quick_paths.learned(folder, seat), reason=reason
    )


def unmarked_overrun(session_id: str, compact_limit: int) -> int | None:
    used = _used(session_id)
    limit = _pinned_swarm(session_id).get("compact_limit") or compact_limit
    if used is None or used < _gate_limit(limit) * 1000 or keep_going.held(session_id):
        return None
    return None if any(_marker(session_id, stage).exists() for stage in ("prepare", "recycle")) else used


def _in_scratchpad(path: str) -> bool:
    root = os.path.realpath(Path.home() / "scratchpad")
    return os.path.realpath(os.path.expanduser(path)).startswith(root + os.sep)


def _handoff_write(tool_input: dict) -> bool:
    paths = [str(tool_input.get("file_path") or "")]
    paths += [added or moved for added, moved in _PATCH_TARGET.findall(str(tool_input.get("content") or ""))]
    return all(path and _in_scratchpad(path.strip()) for path in paths)


def _ledger_step(args: list[str]) -> str | None:
    rest = iter(args)
    for token in rest:
        if not token.startswith("--"):
            return token
        if "=" not in token:
            next(rest, None)
    return None


def _single_command(command: str) -> list[str] | None:
    if any(mark in command for mark in _SUBSTITUTION):
        return None
    try:
        lexer = shell_text.lexer(command)
        tokens = list(lexer)
    except ValueError:
        return None
    if not tokens or any(set(token) <= set(lexer.punctuation_chars) for token in tokens):
        return None
    return tokens


def _shell_read(tokens: list[str]) -> bool:
    if tokens[0] in _READ_COMMANDS:
        return True
    return (
        tokens[0] == "git"
        and len(tokens) > 1
        and tokens[1] in _READ_GIT
        and not any(token.startswith("--output") for token in tokens)
    )


def _allowed_command(command: str, slug: str, expert: bool) -> bool:
    tokens = _single_command(command)
    if tokens is None:
        return False
    if _shell_read(tokens):
        return True
    if len(tokens) < 3 or os.path.basename(tokens[0]) != "agentihooks":
        return False
    if tokens[1] == "swarm":
        return _swarm_step(tokens[2:], slug, expert)
    return tokens[1] == "ledger" and _ledger_step(tokens[2:]) in _LEDGER_STEPS


def learned_step(args: list[str]) -> bool:
    """Whether the words after `learned` are a note alone, with a maturity below canon, or as canon with its warrant."""
    flags = dict(zip(args[1::2], args[2::2]))
    if len(args) != 1 + 2 * len(flags) or not set(flags) <= {"--maturity", "--warrant"}:
        return False
    return ("--warrant" in flags) == (flags.get("--maturity") == "canon")


def _swarm_step(args: list[str], slug: str, expert: bool) -> bool:
    if args[:2] == [slug, "learned"]:
        return learned_step(args[2:])
    if args[:2] == [slug, "expert"]:
        return expert and (
            args[2:] == ["mission"]
            or (len(args) == 4 and args[2] == "complete")
            or (len(args) == 5 and args[2:4] == ["cannot", "--note"] and bool(args[4].strip()))
        )
    return args[:2] == [slug, "handoff"] and (len(args) == 3 or (len(args) == 5 and args[3] == "--recap"))


def _seat_command(command: str) -> bool:
    for text in (command, *shell_texts(command)):
        for words in simple_commands(text):
            index = program_index(words)
            if index is None or os.path.basename(words[index]) != "agentihooks":
                continue
            args = words[index + 1 :]
            if len(args) >= 3 and args[0] == "swarm" and args[2] in {"handoff", "confirm-handoff", "leave", "learned"}:
                return True
            if len(args) >= 2 and args[0] == "quick" and args[1] in {"handoff", "confirm-handoff", "leave", "learned"}:
                return True
            if (
                args
                and args[0] in {"api", "ledger"}
                and _ledger_step(args[1:]) in {"leave", "learned", "handoff", "confirm-handoff"}
            ):
                return True
    return False


def _child_limit(tool_name: str, tool_input: dict[str, Any]) -> str | None:
    if tool_name in _READ_TOOLS:
        return None
    tokens = _single_command(str(tool_input.get("command") or "")) if tool_name == "Bash" else None
    if tokens and _shell_read(tokens):
        return None
    return (
        "BLOCKED: This session is at its limit. Stop now and give your parent what you have, "
        "keeping confirmed and open points separate."
    )


def gate(
    tool_name: str,
    tool_input: dict[str, Any],
    session_id: str,
    environ: Mapping[str, str] | None = None,
    *,
    agent_id: str = "",
) -> str | None:
    env = os.environ if environ is None else environ
    if agent_id and tool_name == "Bash" and _seat_command(str(tool_input.get("command") or "")):
        return "BLOCKED: Only the main conversation hands over the seat."
    overrun = _overrun(session_id, environ)
    if overrun is None:
        return _quick_gate(tool_name, tool_input, session_id, env, agent_id=agent_id)
    slug, used = overrun
    if agent_id:
        return _child_limit(tool_name, tool_input)
    if tool_name in _READ_TOOLS or _answers_him(slug, session_id, env):
        return None
    if tool_name in _WRITE_TOOLS and _handoff_write(tool_input):
        return None
    command = str(tool_input.get("command") or "")
    expert = _expert(env)
    if tool_name == "Bash" and _allowed_command(command, slug, expert):
        return _handoff_refusal(command, slug, env)
    told = _HEAD + _EXPERT_INSTRUCTIONS + _EXPERT_ALLOWED if expert else _DIRECTIVE + _ALLOWED
    return "BLOCKED: " + told.format(used=used // 1000, limit=_gate_limit(_limit(session_id)), slug=slug)


def _answers_him(slug: str, session_id: str, environ: Mapping[str, str]) -> bool:
    """Whether this session is a master that handed off and stays only to answer the operator."""
    from scripts.swarm import operator_grace

    name = master_coding.bound(session_id, environ)[1]
    return naming.lane_of(name) == MASTER and operator_grace.answering(slug, name, time.time_ns() // 1_000_000)


def _quick_gate(
    tool_name: str,
    tool_input: dict[str, Any],
    session_id: str,
    environ: Mapping[str, str],
    *,
    agent_id: str = "",
) -> str | None:
    found = _quick(environ) if session_id else None
    used = _used(session_id) if found else None
    if found is None or used is None or used < _gate_limit() * 1000 or tool_name in _READ_TOOLS:
        return None
    if keep_going.held(session_id):
        return None
    if agent_id:
        return _child_limit(tool_name, tool_input)
    if found.seat.state == PENDING and quick_grace.holds(found):
        return None
    if tool_name in _WRITE_TOOLS and _handoff_write(tool_input):
        return None
    tokens = _single_command(str(tool_input.get("command") or "")) if tool_name == "Bash" else None
    if tokens and _shell_read(tokens):
        return None
    if tokens and os.path.basename(tokens[0]) == "agentihooks" and tokens[1:3] == ["quick", "handoff"]:
        return _quick_refusal(tokens[3:], found)
    head = _HEAD.format(used=used // 1000, limit=_gate_limit())
    return "BLOCKED: " + head + quick_instructions(found) + _QUICK_ALLOWED


def _quick_refusal(rest: list[str], found: Member) -> str | None:
    args = list(rest)
    if "--reason" in args:
        at = args.index("--reason")
        del args[at : at + 2]
    document = Path(args[0]).expanduser() if args else quick_paths.handoff(found.folder, found.seat.seat)
    try:
        text = document.read_text(encoding="utf-8")
    except OSError:
        return None
    problems = handoff_check.problems(text, quick_handoff.resolver(found.folder))
    return "BLOCKED: " + handoff_check.refusal(problems) if problems else None


def _resolver(slug: str):
    from scripts.handoff.resolve import Resolver
    from scripts.swarm.store import SwarmError, connect

    try:
        redis = connect().redis
    except SwarmError:
        redis = None
    return Resolver(slug, redis)


def _handoff_refusal(command: str, slug: str, environ: Mapping[str, str]) -> str | None:
    from scripts.swarm.store import SwarmError

    tokens = _single_command(command) or []
    if tokens[1:2] != ["swarm"] or tokens[3:4] != ["handoff"]:
        return None
    try:
        text = Path(tokens[4]).expanduser().read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        found = _problems(text, slug, environ)
    except SwarmError as gone:
        return f"BLOCKED: {gone}"
    return "BLOCKED: " + handoff_check.refusal(found) if found else None


def _problems(text: str, slug: str, environ: Mapping[str, str]) -> list[str]:
    """The problems of the document under the contract its author is held to. An expert the swarm store cannot place,
    or a store that cannot be reached, is left to the handoff command, which checks it again; an expert whose lineage
    or saved mission is gone raises the refusal that names it."""
    if not _expert(environ):
        return handoff_check.problems(text, _resolver(slug))
    from scripts.handoff import contracts
    from scripts.handoff.resolve import Resolver
    from scripts.swarm.store import SwarmError, connect
    from scripts.swarm.store_faults import StoreError

    try:
        store = connect()
        name = store.names.resolve(environ["AGENTIHOOKS_AGENT_NAME"])
        agent = next((found for found in store.agents(slug) if found.name == name), None)
    except (SwarmError, StoreError):
        return []
    if agent is None:
        return []
    try:
        return contracts.problems(text, Resolver(slug, store.redis), store, slug, agent)
    except StoreError:
        return []
