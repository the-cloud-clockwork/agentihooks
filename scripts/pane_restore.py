"""The last command of each herdr pane: the journal its pane shell writes, the command a restore runs again and the
``agentihooks pane`` command."""

import contextlib
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

ENABLED = "AGENTIHOOKS_PANE_RESTORE"
APPROVED = "AGENTIHOOKS_PANE_RESTORE_AUTO"
MARKER = "AGENTIHOOKS_PANE_SHELL"
LAUNCHED = "AGENTIHOOKS_TERMINAL_LAUNCH"
HOOK = Path(__file__).parent / "shell" / "pane_restore.bash"
DEFAULT_APPROVED = "ssh,mosh,watch,tail,journalctl,htop,top,btop,k9s"
OFF = frozenset({"false", "0", "no", "off"})
RESUME = {"claude": ("--resume",), "codex": ("resume",)}
DROPPED = {
    "claude": frozenset(
        {"--resume", "-r", "--continue", "-c", "--session-id", "--fork-session", "--from-pr", "--teleport"}
    ),
    "codex": frozenset[str](),
}
ONE_SHOT = {"claude": frozenset({"-p", "--print"}), "codex": frozenset[str]()}
SELECTORS = frozenset({"resume", "fork"})
ROUTE = "--route"
SLOT = "--slot"
VALUED = frozenset({ROUTE, SLOT, "--agentihooks-exclude", "--agentihooks-report"})
CARRIED = "AGENTIHOOKS_PANE_RESUME"
AGE = "AGENTIHOOKS_PANE_AGE"
SAVED_AFTER_S = 5
RESTORED = "restored"
RERUN = frozenset({"typed", RESTORED})
HELP_TIMEOUT_S = 10.0
OPTION = re.compile(r"^ {2,8}(?:(-\w), )?(--[\w-]+)(?:[ =](<[^>]+>|\[[^\]]+\]))?(?: {2}.*)?$")
COMMAND = re.compile(r"^ {2,4}([a-z][\w|-]*)(?: .*)?$")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
WORD = re.compile(r"""(?:[^\s'"\\;&|()<>`$]|\\.|'[^']*'|"(?:[^"\\$`]|\\.)*")+""")
SEPARATOR = re.compile(r"(?:&&|;)\s*")
OPTION_NAME = re.compile(r"--?[A-Za-z][\w-]{0,40}")
PLAIN_WORD = re.compile(r"[a-z]{1,20}(?:-[a-z]{1,20}){0,3}")
NO_RECORD = "agentihooks: pane {pane} has no recorded command"
UNREAD = "the typed line cannot be read safely and the session stored no command for it"
UNRECORDED = {
    "private": "the last command was kept out of the shell history, so it was not recorded",
    "managed": "a launcher started the last command, and herdr brings its session back",
}
NO_COMMAND = "no command was recorded"
NO_SESSION = "a route moves an agent session, and the last command of this pane started none"
NOT_CARRIED = "conversation {conversation} cannot be handed to this line, so it starts a new session"
AGAIN = "run it again with: agentihooks pane restore"
NOT_SAVED = "herdr's saved session does not show this pane from before the restart"
HERDR_DIGITS = "123456789ABCDEFGHJKMNPQRSTVWXYZ0"
NO_TRANSCRIPT = "agentihooks: conversation {conversation} left no transcript; starting a new session"

Runner = Callable[..., "subprocess.CompletedProcess[str]"]
Launcher = Callable[[str, str, Mapping[str, str]], int]


@dataclass(frozen=True)
class Run:
    """One command of a pane, from its start line to its end line, with the agent session it started. ``launcher`` is
    the harness the agentihooks launcher started for it, ``launched`` the outline of the arguments that launcher got
    and ``resumed`` whether a launch of this run already took the conversation a restore carried."""

    command: str = ""
    cwd: str = ""
    kind: str = ""
    life: str = ""
    alias: str = ""
    running: bool = False
    status: int | None = None
    agent: str = ""
    conversation: str = ""
    transcript: str = ""
    resume: tuple[str, ...] = ()
    launcher: str = ""
    launched: tuple[str, ...] = ()
    resumed: bool = False


@dataclass(frozen=True)
class Shapes:
    """What a harness says about its command line: the shape of each option and its subcommands."""

    options: Mapping[str, str]
    commands: frozenset[str]


@dataclass(frozen=True)
class Word:
    """One word of a typed line: as typed, as the shell reads it, and whether quoting changed it."""

    raw: str
    value: str
    quoted: bool = False

    @property
    def option(self) -> bool:
        return not self.quoted and len(self.value) > 1 and self.value.startswith("-")


@dataclass(frozen=True)
class Typed:
    """A line that starts a harness: its assignments, the words naming the harness and the words after them. ``real``
    says the words are the arguments of a launch, not a typed line."""

    prefix: tuple[str, ...]
    head: tuple[str, ...]
    agent: str
    rest: tuple[Word, ...]
    real: bool = False


@dataclass(frozen=True)
class Sorted:
    """The words of a typed launch that a restore keeps, or why it is no session, or that a word could not be told."""

    kept: tuple[str, ...] = ()
    refusal: str = ""
    unsure: bool = False


@dataclass(frozen=True)
class Changes:
    """What the person asking for a restore changes: the route and the arguments added before the conversation."""

    route: str = ""
    extra: tuple[str, ...] = ()


@dataclass(frozen=True)
class Plan:
    """The command line a restore runs, or the reason it runs none. ``carried`` is what the launcher inside that line
    reads from the environment: the conversation, the route and the arguments to go on with."""

    line: str = ""
    reason: str = ""
    carried: str = ""


@dataclass(frozen=True)
class Ask:
    """One ``agentihooks pane`` call."""

    action: str
    pane: str = ""
    as_json: bool = False
    auto: bool = False
    command: bool = False
    dry_run: bool = False
    changes: Changes = Changes()
    agent: str = ""
    conversation: str = ""


def enabled(environ: Mapping[str, str]) -> bool:
    """Whether pane restore runs: always, unless the switch says off."""
    return environ.get(ENABLED, "").strip().lower() not in OFF


def shell_line() -> str:
    """The line of the managed shell block that sources the hook file in an interactive bash of a herdr pane; an if
    statement, so a shell that sources the block under errexit keeps going."""
    hook = shlex.quote(str(HOOK))
    wanted = f'-n "${{BASH_VERSION:-}}" && $- == *i* && -n "${{HERDR_PANE_ID:-}}" && -r {hook}'
    return f"if [[ {wanted} ]]; then . {hook}; fi\n"


def journal(environ: Mapping[str, str], pane: str = "") -> Path:
    """The run file of a pane: under the agentihooks home, named by the socket of its herdr server and its address."""
    home = environ.get("AGENTIHOOKS_HOME") or str(Path.home() / ".agentihooks")
    name = f"{environ.get('HERDR_SOCKET_PATH', '')}|{pane or environ.get('HERDR_PANE_ID', '')}"
    return Path(home) / "herdr" / "pane-commands" / f"{re.sub(r'[^A-Za-z0-9]', '_', name)}.run"


def _events(path: Path) -> Iterator[Mapping[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def _text(event: Mapping[str, Any], key: str) -> str:
    value = event.get(key)
    return value if isinstance(value, str) else ""


def _listed(event: Mapping[str, Any], key: str) -> tuple[str, ...]:
    listed = event.get(key)
    words = cast("list[object]", listed) if isinstance(listed, list) else []
    return tuple(word for word in words if isinstance(word, str))


def _named(run: Run, event: Mapping[str, Any]) -> Run:
    return replace(
        run,
        agent=_text(event, "agent"),
        conversation=_text(event, "conversation"),
        transcript=_text(event, "transcript"),
        resume=_listed(event, "resume"),
    )


def read(path: Path) -> Run | None:
    """The last run a journal holds: its start line, the last agent line after it and whether it ended."""
    run: Run | None = None
    for event in _events(path):
        kind = event.get("event")
        if kind == "start":
            run = Run(
                command=_text(event, "command"),
                cwd=_text(event, "cwd"),
                kind=_text(event, "kind"),
                life=_text(event, "shell"),
                alias=_text(event, "alias"),
                running=True,
            )
        elif run is not None and kind == "agent":
            run = _named(run, event)
        elif run is not None and kind == "launch":
            took = run.resumed or event.get("carried") is True
            run = replace(run, launcher=_text(event, "agent"), launched=_listed(event, "args"), resumed=took)
        elif run is not None and kind == "end":
            status = event.get("status")
            run = replace(run, running=False, status=status if isinstance(status, int) else None)
    return run


def _line(event: Mapping[str, object]) -> str:
    return json.dumps(event, separators=(",", ":")) + "\n"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        out.write(text)
    os.replace(name, path)


def _life(environ: Mapping[str, str]) -> str:
    """The life of the pane shell this process descends from; empty when its marker names another pane or none."""
    pane, _, life = environ.get(MARKER, "").rpartition("|")
    here = f"{environ.get('HERDR_SOCKET_PATH', '')}|{environ.get('HERDR_PANE_ID', '')}"
    return life if environ.get("HERDR_PANE_ID") and pane == here else ""


def typed_pane(environ: Mapping[str, str]) -> bool:
    """Whether this session sits in a pane whose shell records its commands and no launcher started it."""
    return enabled(environ) and not environ.get(LAUNCHED) and bool(_life(environ))


def shell_pid(environ: Mapping[str, str]) -> int:
    """The process id of the pane shell this process descends from by its marker; 0 without one."""
    pid = _life(environ).partition(".")[0]
    return int(pid) if pid.isdigit() else 0


def _add(environ: Mapping[str, str], event: Mapping[str, object], hidden: str = "") -> bool:
    """Add a line to the run that is open in the pane shell this process descends from. ``hidden`` names the entry
    left out of a run whose command was kept out of the shell history."""
    life = _life(environ)
    if not enabled(environ) or not life:
        return False
    path = journal(environ)
    run = read(path)
    if run is None or run.life != life or not run.running:
        return False
    kept = {name: value for name, value in event.items() if name != hidden or run.kind != "private"}
    with path.open("a", encoding="utf-8") as out:
        out.write(_line(kept))
    return True


def note_agent(
    payload: Mapping[str, object], environ: Mapping[str, str], agent: str, resume: Sequence[str] | None
) -> bool:
    """Add the agent of a session, its conversation and the command reported before to the run of its own shell.
    The transcript path is kept with its links resolved: a session's home can be a folder of links that is removed
    with its process, while the transcript stays where the links pointed."""
    conversation = payload.get("session_id")
    if not isinstance(conversation, str) or not conversation:
        return False
    transcript = payload.get("transcript_path")
    event = {
        "event": "agent",
        "at": int(time.time()),
        "agent": agent,
        "conversation": conversation,
        "transcript": os.path.realpath(transcript) if isinstance(transcript, str) and transcript else "",
        "resume": [] if not resume or resume[0] == "echo" else list(resume),
    }
    return _add(environ, event)


def one_shot(agent: str, words: Sequence[str]) -> bool:
    """Whether the command line of a harness asks for one answer, so it is no session to bring back."""
    return not ONE_SHOT[agent].isdisjoint(words)


def _outline(args: Sequence[str]) -> list[str]:
    """What the journal keeps of the arguments of a launch: the names of the options and the plain words outside an
    option, enough to tell a session from a one shot run or a subcommand. Every value is left empty, because a
    function can put a secret there that the typed line never showed."""
    kept: list[str] = []
    for one in args:
        name, equals, _ = one.partition("=")
        behind = bool(kept) and kept[-1].startswith("-") and not kept[-1].endswith("=")
        if OPTION_NAME.fullmatch(name):
            kept.append(name + equals)
        else:
            kept.append(one if PLAIN_WORD.fullmatch(one) and not behind else "")
    return kept


def _note_launch(agent: str, args: Sequence[str], environ: Mapping[str, str], carried: bool) -> None:
    """Leave in the journal of this pane that its last command started a harness through the agentihooks launcher."""
    from hooks.context.account_sessions import started_by

    shell = shell_pid(environ)
    if shell and typed_pane(environ) and started_by(shell, os.getpid()):
        event = {"event": "launch", "at": int(time.time()), "agent": agent, "args": _outline(args), "carried": carried}
        _add(environ, event, hidden="args")


def _shape(argument: str | None) -> str:
    if argument is None:
        return "flag"
    if argument.startswith("["):
        return "optional"
    return "many" if argument.endswith("...>") else "value"


def shapes(help_text: str) -> Shapes:
    """The shape of every option and the subcommands a harness names in its help text."""
    options: dict[str, str] = {}
    commands: set[str] = set()
    listing = False
    for line in help_text.splitlines():
        if line[:1].strip():
            listing = line.strip().lower() == "commands:"
            continue
        option = OPTION.match(line)
        command = COMMAND.match(line) if listing else None
        if option:
            options.update({name: _shape(option.group(3)) for name in (option.group(1), option.group(2)) if name})
        elif command:
            commands.update(command.group(1).split("|"))
    return Shapes(options, frozenset(commands))


def _split(line: str) -> list[Word] | None:
    """The words of one simple command; None when the line is more than that or the shell would expand a word."""
    words: list[Word] = []
    at = 0
    while at < len(line):
        if line[at] in " \t":
            at += 1
            continue
        found = WORD.match(line, at)
        if found is None or found.group().startswith("#"):
            return None
        raw = found.group()
        try:
            value = "".join(shlex.split(raw))
        except ValueError:
            return None
        words.append(Word(raw, value, raw != value))
        at = found.end()
    return words


def _cut(line: str) -> tuple[str, str]:
    """A line of several commands cut before its last one; the whole line as the last when that one cannot be read.
    A separator inside quotes leaves half a quote behind it, so the cut moves on to the one before."""
    for found in reversed(list(SEPARATOR.finditer(line))):
        if _split(line[found.end() :]):
            return line[: found.end()], line[found.end() :]
    return "", line


def _body(words: Sequence[Word]) -> int:
    """Where the command starts: after the assignments typed in front of it, and after ``env`` with assignments."""
    start = next((at for at, word in enumerate(words) if not ASSIGNMENT.match(word.value)), len(words))
    after = start + 1
    if words[start:after] and words[start].value == "env" and words[after : after + 1]:
        if ASSIGNMENT.match(words[after].value):
            return after + _body(words[after:])
    return start


def _alias(run: Run, first: str) -> list[str]:
    """The words the first word of a run stands for: its alias as the pane shell recorded it, else the word itself."""
    try:
        return shlex.split(run.alias) or [first]
    except ValueError:
        return [first]


def _typed(run: Run) -> Typed | None:
    """The typed line of a run as a harness launch; None when it is not one simple command that starts a harness."""
    words = _split(run.command) or []
    start = _body(words)
    body = words[start:]
    if not body:
        return None
    added = _alias(run, body[0].value)
    names = [*added, *(word.value for word in body[1:])]
    used = 2 if Path(names[0]).name == "agentihooks" and names[1:2] and names[1] in RESUME else 1
    agent = names[1] if used == 2 else Path(names[0]).name
    if agent not in RESUME:
        return None
    typed = max(1, used - len(added) + 1)
    behind = tuple(Word("", value) for value in added[used:])
    return Typed(
        tuple(word.raw for word in words[:start]),
        tuple(word.raw for word in body[:typed]),
        agent,
        (*behind, *body[typed:]),
    )


def _taken(shape: str | None, word: Word, after: Sequence[Word]) -> int:
    """How many of the words after an option are its values."""
    if shape in (None, "flag") or "=" in word.value or not after:
        return 0
    if shape == "value":
        return 1
    if shape == "optional":
        return 0 if after[0].option else 1
    return next((at for at, one in enumerate(after) if one.option), len(after))


def _positional(word: Word, typed: Typed, known: Shapes) -> str:
    """What a word that is no option means: the end of the launch, a subcommand, or a prompt to leave out."""
    plain = not word.quoted
    if plain and (word.value == "--" or (typed.agent == "codex" and word.value in SELECTORS)):
        return "end"
    return "subcommand" if plain and word.value in known.commands else "prompt"


def _sort(typed: Typed, known: Shapes, rerouted: bool) -> Sorted:
    """Walk the words after the harness: keep its options, leave out the prompt, the session selectors and a route
    that is being replaced, with its slot. An option the help text does not name keeps the word after it in the
    arguments of a launch; in a typed line it makes the line unsure."""
    kept: list[str] = []
    rest = typed.rest
    at = 0
    while at < len(rest):
        word = rest[at]
        name = word.value.partition("=")[0]
        if not word.option or word.value == "--":
            meaning = _positional(word, typed, known)
            if meaning == "subcommand":
                return Sorted(refusal=f"{word.value} is a subcommand, not a session to bring back")
            if meaning == "end":
                break
            at += 1
            continue
        shape = "value" if name in VALUED else "flag" if name.startswith("--agentihooks-") else known.options.get(name)
        taken = _taken(shape, word, rest[at + 1 :])
        if name in ONE_SHOT[typed.agent]:
            return Sorted(refusal=f"{name} runs one answer and leaves no session to bring back")
        if shape is None and rest[at + 1 : at + 2] and not rest[at + 1].option:
            if not typed.real:
                return Sorted(unsure=True)
            taken = 0 if "=" in word.value or " " in rest[at + 1].value else 1
        if name not in DROPPED[typed.agent] and not (rerouted and name in (ROUTE, SLOT)):
            kept.extend(one.raw for one in rest[at : at + 1 + taken] if one.raw or typed.real)
        at += 1 + taken
    return Sorted(kept=tuple(kept))


def _launched(agent: str, args: Sequence[str], known: Shapes, rerouted: bool = False) -> Sorted:
    """The arguments the agentihooks launcher got, sorted as a typed launch is."""
    return _sort(Typed((), (), agent, tuple(Word(one, one) for one in args), real=True), known, rerouted)


def _carry(conversation: str, changes: Changes) -> str:
    return json.dumps({"conversation": conversation, "route": changes.route, "extra": list(changes.extra)})


def _uncarried(text: str) -> tuple[str, Changes] | None:
    try:
        event = json.loads(text)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    asked = cast("dict[str, Any]", event)
    return _text(asked, "conversation"), Changes(_text(asked, "route"), _listed(asked, "extra"))


def launching(
    agent: str, args: list[str], environ: MutableMapping[str, str], run: Runner = subprocess.run
) -> list[str]:
    """The arguments the agentihooks launcher of a harness goes on with. It first tells the journal of its pane that
    the last command started this harness, whatever that command was. When a restore runs the command again, the
    conversation it carries in the environment takes the place of the prompt and of an earlier session selector,
    once: a later launch of the same line starts as written. The carried value is taken out of the environment, so
    no session below this one reads it."""
    asked = _uncarried(environ.pop(CARRIED, ""))
    with contextlib.suppress(OSError):
        before = read(journal(environ)) if asked else None
        if before is not None and before.resumed and before.life == _life(environ):
            asked = None
        _note_launch(agent, args, environ, asked is not None)
    if asked is None:
        return args
    conversation, changes = asked
    found = _launched(agent, args, _known(agent, run), bool(changes.route))
    if found.refusal:
        return args
    route = [ROUTE, changes.route] if changes.route else []
    resume = [*RESUME[agent], conversation] if conversation else []
    return [*found.kept, *route, *changes.extra, *resume]


def _joined(words: Sequence[str], agent: str, conversation: str, changes: Changes) -> str:
    route = [ROUTE, shlex.quote(changes.route)] if changes.route else []
    resume = [*RESUME[agent], shlex.quote(conversation)] if conversation else []
    return " ".join([*words, *route, *map(shlex.quote, changes.extra), *resume])


def _stored(run: Run, conversation: str, changes: Changes, typed: Typed | None) -> Plan:
    """The command the session hook stored for a run, on the conversation and the route asked for; without one, the
    harness as it was typed with none of its options."""
    selector = RESUME[run.agent][0]
    if selector in run.resume:
        base = list(run.resume[: run.resume.index(selector)])
        if changes.route and ROUTE in base[:-1]:
            at = base.index(ROUTE)
            del base[at : at + 2]
        return Plan(line=_joined([shlex.quote(word) for word in base], run.agent, conversation, changes))
    if typed is None:
        return Plan(reason=UNREAD)
    return Plan(line=_joined([*typed.prefix, *typed.head], run.agent, conversation, changes))


def _wrapped(run: Run, conversation: str, known: Shapes, changes: Changes) -> Plan:
    """The line of a command that starts a harness on its own, such as a function or a script: as typed, without an
    earlier session selector, with the conversation behind it. In a line of several commands the last one gets the
    conversation when it is the harness; no other line can take one, so it runs as typed and starts a new session."""
    words = _split(run.command)
    if words is None:
        before, command = _cut(run.command)
        last = replace(run, command=command, alias="")
        typed = _typed(last)
        if typed is not None and typed.agent == run.agent:
            plan = compose(last, conversation, known, changes)
            return replace(plan, line=f"{before}{plan.line}") if plan.line else plan
        return Plan(line=run.command, reason=NOT_CARRIED.format(conversation=conversation) if conversation else "")
    kept: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        name = word.value.partition("=")[0]
        if at and not word.quoted and run.agent == "codex" and word.value in SELECTORS:
            break
        if word.option and name in DROPPED[run.agent]:
            at += _taken(known.options.get(name), word, words[at + 1 :])
        else:
            kept.append(word.raw)
        at += 1
    return Plan(line=_joined(kept, run.agent, conversation, changes))


def compose(run: Run, conversation: str, known: Shapes, changes: Changes = Changes()) -> Plan:
    """The command line that brings a run back. A command that started its agent through the agentihooks launcher
    runs exactly as typed, whatever it is, and the launcher reads the conversation from the environment. Any other
    agent launch is its typed line without a prompt or an earlier session selector, on the conversation given. When
    a word of the line cannot be told, the command the session hook stored takes its place, and without one the
    harness comes back as typed with none of its options. A command that started no agent comes back as typed, and
    one that was never recorded gives the reason."""
    if run.launcher in RESUME and run.command:
        refusal = _launched(run.launcher, run.launched, known).refusal
        if refusal:
            return Plan(reason=refusal)
        asked = run.agent in RESUME or changes != Changes()
        return Plan(line=run.command, carried=_carry(conversation, changes) if asked else "")
    if run.agent not in RESUME:
        if not run.command:
            return Plan(reason=UNRECORDED.get(run.kind, NO_COMMAND))
        return Plan(line=" ".join([run.command, *map(shlex.quote, changes.extra)]))
    typed = _typed(run)
    if typed is not None and typed.agent != run.agent:
        typed = None
    if typed is None and run.command and not run.resume:
        return _wrapped(run, conversation, known, changes)
    if typed is not None:
        found = _sort(typed, known, bool(changes.route))
        if found.refusal:
            return Plan(reason=found.refusal)
        if not found.unsure:
            return Plan(line=_joined([*typed.prefix, *typed.head, *found.kept], run.agent, conversation, changes))
    return _stored(run, conversation, changes, typed)


def _approved(run: Run, environ: Mapping[str, str]) -> bool:
    """Whether a command that started no agent may run again with nobody there to ask."""
    words = _split(run.command) or []
    body = [word.value for word in words[_body(words) :]]
    names = [*_alias(run, body[0]), *body[1:]] if body else []
    names[:1] = [Path(name).name for name in names[:1]]
    listed = [entry.split() for entry in environ.get(APPROVED, DEFAULT_APPROVED).split(",")]
    return any(entry == ["*"] or (bool(entry) and names[: len(entry)] == entry) for entry in listed)


@functools.cache
def _known(agent: str, run: Runner) -> Shapes:
    """What the help text of a harness says about its options and subcommands; nothing when it cannot be asked."""
    try:
        done = run([agent, "--help"], capture_output=True, text=True, timeout=HELP_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return Shapes({}, frozenset())
    return shapes(done.stdout or "")


def _plan(picked: Run, changes: Changes, run: Runner) -> Plan:
    """The plan for a picked run. A conversation whose transcript file is gone cannot be resumed: its launch starts a
    new session, and that is said."""
    harness = picked.agent or picked.launcher
    if harness not in RESUME:
        return compose(picked, "", Shapes({}, frozenset()), changes)
    gone = bool(picked.transcript) and not Path(picked.transcript).is_file()
    if gone:
        print(NO_TRANSCRIPT.format(conversation=picked.conversation), file=sys.stderr)
    return compose(picked, "" if gone else picked.conversation, _known(harness, run), changes)


def _begin(picked: Run, line: str, environ: Mapping[str, str]) -> None:
    """Open a new run in the journal of this pane for the command line a restore is about to start, keeping the
    last run that carried an agent beside it. The alias stays only while the line starts with the word it is for."""
    if not environ.get("HERDR_PANE_ID"):
        return
    path = journal(environ)
    now = int(time.time())
    try:
        old = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        old = ""
    if '"event":"agent"' in old:
        _write(path.with_suffix(".agent"), old)
    alias = picked.alias if line.split()[:1] == picked.command.split()[:1] else ""
    start: dict[str, object] = {"event": "start", "at": now, "shell": _life(environ), "hist": 0, "dup": False}
    start |= {"kind": RESTORED, "alias": alias, "cwd": picked.cwd or os.getcwd(), "command": line}
    launch: dict[str, object] = {"event": "launch", "at": now, "agent": picked.launcher, "args": list(picked.launched)}
    agent: dict[str, object] = {"event": "agent", "at": now, "agent": picked.agent}
    agent |= {"conversation": picked.conversation, "transcript": picked.transcript, "resume": list(picked.resume)}
    events = [start, *([launch] if picked.launcher else []), *([agent] if picked.agent else [])]
    _write(path, "".join(map(_line, events)))


def execute(line: str, cwd: str, environ: Mapping[str, str]) -> int:
    """Hand this process to the person's own shell for one command line, so its aliases and functions apply."""
    if cwd and Path(cwd).is_dir():
        os.chdir(cwd)
    shell = environ.get("SHELL") or "/bin/bash"
    os.execvpe(shell, [shell, "-ic", line], dict(environ))


def _ask(argv: list[str]) -> Ask:
    from scripts.cli_parser import ArgumentParser

    parser = ArgumentParser(prog="agentihooks pane", description="The last command of a herdr pane.")
    commands = parser.add_subparsers(dest="action", required=True)
    last = commands.add_parser("last", help="Show the last command of a pane and what a restore would run")
    last.add_argument("--pane", default="", help="Pane address; default: this pane")
    last.add_argument("--json", action="store_true", help="Print one JSON object")
    restore = commands.add_parser("restore", help="Run the last command of a pane again")
    restore.add_argument("--pane", default="", help="Pane address; default: this pane")
    restore.add_argument("--auto", action="store_true", help="Only a command that was still running; no question")
    restore.add_argument("--command", action="store_true", help="The last command, even after an agent launch")
    restore.add_argument("--dry-run", action="store_true", help="Print the command line and run nothing")
    restore.add_argument("--route", default="", help="Bring an agent launch back on this route")
    restore.add_argument("--agent", default="", choices=["", *RESUME], help="Harness of the conversation named")
    restore.add_argument("--conversation", default="", help="Conversation to bring back; herdr passes it")
    restore.add_argument("extra", nargs="*", help="Arguments added before the conversation, after --")
    given = vars(parser.parse_args(argv))
    changes = Changes(str(given.get("route") or ""), tuple(str(one) for one in given.get("extra") or ()))
    return Ask(
        action=str(given["action"]),
        pane=str(given.get("pane") or ""),
        as_json=bool(given.get("json")),
        auto=bool(given.get("auto")),
        command=bool(given.get("command")),
        dry_run=bool(given.get("dry_run")),
        changes=changes,
        agent=str(given.get("agent") or ""),
        conversation=str(given.get("conversation") or ""),
    )


def _starts_session(picked: Run, run: Runner) -> bool:
    """Whether the typed line of a run with no agent line starts a harness session: a launch whose session reported
    nothing yet, as a Codex session does until its first prompt. A one shot run and a subcommand start none."""
    typed = _typed(picked)
    return typed is not None and not _sort(typed, _known(typed.agent, run), False).refusal


def _public_number(digits: str) -> int:
    """The number herdr writes as the digits of a pane address; 0 when they are not its digits."""
    value = 0
    for digit in digits:
        at = HERDR_DIGITS.find(digit)
        if at < 0:
            return 0
        value = value * len(HERDR_DIGITS) + at + 1
    return value


def _brought_back(environ: Mapping[str, str]) -> bool:
    """Whether herdr brought this pane back from its saved session, so the journal under its address is its own.
    herdr numbers panes from one again when it starts without that file, and it writes a pane it just created to
    the file SAVED_AFTER_S seconds later at the earliest. So the file must already name the pane at a moment when
    herdr cannot have written it for a new pane: the copy the pane shell takes while it starts, or any file older
    than that shell."""
    workspace, _, digits = environ.get("HERDR_PANE_ID", "").partition(":p")
    copy = journal(environ).with_suffix(".saved")
    age = environ.get(AGE, "")
    seconds = int(age) if age.isdecimal() else 0
    copied = copy.is_file()
    saved = copy if copied else Path(environ.get("HERDR_SOCKET_PATH", "")).parent / "session.json"
    try:
        started = int(_life(environ).partition(".")[2]) / 1_000_000 - seconds
        if saved.stat().st_mtime >= started and not (copied and seconds < SAVED_AFTER_S):
            return False
        session: object = json.loads(saved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    listed = cast("dict[str, object]", session).get("workspaces") if isinstance(session, dict) else None
    for one in cast("list[object]", listed) if isinstance(listed, list) else []:
        numbers = cast("dict[str, object]", one).get("public_pane_numbers") if isinstance(one, dict) else None
        if isinstance(numbers, dict) and cast("dict[str, object]", one).get("id") == workspace:
            return _public_number(digits) in cast("dict[str, object]", numbers).values()
    return False


def _was_agent(picked: Run, run: Runner) -> bool:
    """Whether a run started an agent session: the agentihooks launcher or a session hook said so, or its typed line
    does while it was running. A one shot run and a subcommand of a harness are none."""
    if picked.launcher in RESUME:
        return not _launched(picked.launcher, picked.launched, _known(picked.launcher, run)).refusal
    if picked.agent in RESUME:
        typed = _typed(picked)
        return typed is None or not _sort(typed, _known(typed.agent, run), False).refusal
    return picked.running and _starts_session(picked, run)


def _held(picked: Run, environ: Mapping[str, str], agent: bool) -> str:
    """Why the last command does not come back by itself after a restart; empty when it does."""
    if not agent and not _approved(picked, environ):
        return AGAIN
    return "" if _brought_back(environ) else f"{NOT_SAVED}; {AGAIN}"


def _pick(ask: Ask, environ: Mapping[str, str]) -> Run | None:
    """The run an ask is about: the last one, or for a restore by hand the last agent launch when a plain command
    came after it."""
    path = journal(environ, ask.pane)
    current = read(path)
    if current is None or ask.auto or ask.command or current.running or current.agent:
        return current
    return read(path.with_suffix(".agent")) or current


def _typed_by_herdr(picked: Run | None, ask: Ask) -> Run:
    """The run for a conversation herdr kept: the recorded one when it is that harness, else a plain launch."""
    if picked is not None and picked.agent == ask.agent:
        transcript = picked.transcript if picked.conversation == ask.conversation else ""
        return replace(picked, conversation=ask.conversation, transcript=transcript)
    stored = ("agentihooks", ask.agent, *RESUME.get(ask.agent, ()), ask.conversation)
    return Run(kind=RESTORED, agent=ask.agent, conversation=ask.conversation, resume=stored)


def _say(plan: Plan) -> None:
    """Tell what the command line of a plan does not show: the conversation and the route it goes on with."""
    asked = _uncarried(plan.carried)
    if plan.reason:
        print(f"agentihooks: {plan.reason}", file=sys.stderr)
    elif asked and asked[0]:
        route = f" on route {asked[1].route}" if asked[1].route else ""
        print(f"agentihooks: going on with conversation {asked[0]}{route}", file=sys.stderr)


def _go(picked: Run, plan: Plan, environ: Mapping[str, str], launch: Launcher) -> int:
    _say(plan)
    _begin(picked, plan.line, environ)
    return launch(plan.line, picked.cwd, {**environ, CARRIED: plan.carried} if plan.carried else environ)


def _auto(picked: Run | None, ask: Ask, environ: Mapping[str, str], run: Runner, launch: Launcher) -> int:
    """After a restart: run the last command again when it started an agent, also one that had ended, or when it was
    still running and is on the approved list. Any other command that was still running is named."""
    if picked is None or not enabled(environ) or picked.kind not in RERUN or picked.life == _life(environ):
        return 0
    agent = _was_agent(picked, run)
    if not agent and not picked.running:
        return 0
    held = _held(picked, environ, agent)
    plan = Plan(reason=held) if held else _plan(picked, ask.changes, run)
    if not plan.line:
        print(f"agentihooks: the last command here: {picked.command}\nagentihooks: {plan.reason}", file=sys.stderr)
        return 0
    return _go(picked, plan, environ, launch)


def _restore(ask: Ask, environ: Mapping[str, str], run: Runner, launch: Launcher) -> int:
    picked = _pick(ask, environ)
    if ask.auto:
        return _auto(picked, ask, environ, run, launch)
    if ask.conversation and ask.agent:
        picked = _typed_by_herdr(picked, ask)
    if picked is None:
        print(NO_RECORD.format(pane=ask.pane or environ.get("HERDR_PANE_ID", "")), file=sys.stderr)
        return 1
    refused = ask.changes.route and not picked.agent and not picked.launcher
    plan = Plan(reason=NO_SESSION) if refused else _plan(picked, ask.changes, run)
    if not plan.line:
        print(f"agentihooks: {plan.reason}", file=sys.stderr)
        return 1
    if ask.dry_run:
        _say(plan)
        print(plan.line)
        return 0
    return _go(picked, plan, environ, launch)


def _last(ask: Ask, environ: Mapping[str, str], run: Runner) -> int:
    pane = ask.pane or environ.get("HERDR_PANE_ID", "")
    current = read(journal(environ, ask.pane))
    picked = _pick(ask, environ)
    if current is None or picked is None:
        print(NO_RECORD.format(pane=pane), file=sys.stderr)
        return 1
    plan = _plan(picked, ask.changes, run)
    shown: dict[str, object] = {"pane": pane, "command": current.command, "kind": current.kind, "cwd": current.cwd}
    shown |= {"running": current.running, "status": current.status, "agent": picked.agent}
    shown |= {"conversation": picked.conversation, "restore": plan.line, "reason": plan.reason}
    if ask.as_json:
        print(json.dumps(shown))
        return 0
    state = "running" if current.running else f"ended, status {current.status}"
    rows = {"pane": pane, "command": current.command or f"({current.kind})", "state": state, "folder": current.cwd}
    rows |= {"agent": f"{picked.agent} {picked.conversation}".strip() or "none"}
    rows |= {"restore": plan.line or f"nothing: {plan.reason}"}
    print("\n".join(f"{name:<9}{value}" for name, value in rows.items()))
    return 0


def main(
    argv: list[str], environ: Mapping[str, str] | None = None, run: Runner = subprocess.run, launch: Launcher = execute
) -> int:
    """``agentihooks pane last`` and ``agentihooks pane restore``."""
    active = os.environ if environ is None else environ
    ask = _ask(argv)
    if ask.action == "last":
        return _last(ask, active, run)
    return _restore(ask, active, run, launch)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
