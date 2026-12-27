import os
import re
import sys
from collections.abc import Mapping
from importlib import import_module
from typing import Any

from hooks.context import worker_mode

WORKERS = frozenset({"eng", "ci"})
WAITERS = WORKERS | {"expert", "slave"}
WAIT_TOOLS = frozenset({"Bash", "Monitor"})
NATIVE_WAITS = frozenset({"sleep", "wait"})
NARROW_VIEWS = frozenset({"--json", "--log", "--log-failed", "--job", "-j", "--web", "-w"})
SHELL_WAIT_RE = re.compile(
    r"(?:^|[;&|({\n])\s*(?:(?:do|then|else|nohup|timeout\s+\S+)\s+)*(?:sleep\s+\S|(?:until|while)\s[^;\n]*[;\n]\s*do\b"
    r"|gh\s+run\s+watch\b|gh\s+pr\s+checks\b[^;&|\n]*--watch)"
)
LOOP_RE = re.compile(
    r"(?:^|[;&|({\n'\"`])\s*(?:(?:do|then|else|nohup|timeout\s+\S+)\s+)*((?:until|while)\s.*?\bdone\b)", re.S
)
LOOP_WORD_RE = re.compile(
    r"(?:^|[;&|({\n'\"`])\s*(?:(?:do|then|else)\s+)*"
    r"(?:(?P<for>for)\s+(?P<counting>\(\(\s*)?(?P<variable>\w*)(?(counting)|\s+in\b)"
    r"|(?P<other>while|until)\s)|[;&)}\n]\s*(?P<done>done)\b"
)
READ_ITEM_RE = re.compile(
    r"""\s*(?:IFS=(?:\$?'[^']*'|"[^"]*"|[^\s;'"]*)\s+)?read\s+(?:-r\s+)?"""
    r"([A-Za-z_]\w*(?:[ \t]+[A-Za-z_]\w*)*)[ \t]*[;\n]"
)
CHECK_PATH_RE = re.compile(r"/(?:check-runs|check-suites|actions/runs)\b|/commits/[^/\s]+/status\b")
RUN_PATH_RE = re.compile(r"/actions/runs/([0-9]+)")
LOG_VIEWS = frozenset({"--log", "--log-failed"})
LOG_PATH_RE = re.compile(r"/(?:jobs|runs|attempts)/[^/\s]+/logs\b")
JOB_NUMBER_RE = re.compile(r"/jobs\b.*\.id\b|\.jobs\b.*\bdatabaseId\b", re.S)
WORKFLOW_RUNS_RE = re.compile(r"/actions/workflows/[^/\s]+/runs\b")
WAITED_READ = "waited-run-read"
NESTED_LOOP = "nested-check-loop"


def is_wait(tool_name: str | None, tool_input: dict[str, Any]) -> bool:
    from hooks.context._strip import without_unrun_waits

    if tool_name in NATIVE_WAITS:
        return True
    if tool_name == "write_stdin":
        return not tool_input.get("chars")
    if tool_name not in WAIT_TOOLS:
        return False
    command = str(tool_input.get("command"))
    return any(SHELL_WAIT_RE.search(without_unrun_waits(text)) for text in (command, *_nested_commands(command)))


def _nested_commands(program: str) -> list[str]:
    from hooks.targets.normalizer import exec_calls

    return [call["cmd"] for call in exec_calls(program) if call.get("cmd")]


def declared_wait(slug: str, name: str) -> dict[str, Any] | None:
    from scripts.swarm import idle
    from scripts.swarm.store import connect

    return idle.wait(connect().redis, slug, name)


def nudge(payload: dict[str, Any], environ: Mapping[str, str] | None = None) -> str:
    from scripts.swarm.naming import lane_of

    env = os.environ if environ is None else environ
    slug, task, name = (env.get(k) for k in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_AGENT_NAME"))
    if not (slug and task and name) or worker_mode.active(env) or lane_of(name) not in WORKERS:
        return ""
    if not is_wait(payload.get("tool_name"), payload.get("tool_input") or {}) or declared_wait(slug, name):
        return _covered_notice(slug, name, payload)
    return (
        f"=== SWARM WAIT ===\nYou hold task {task} and are starting a wait with no declared wait, which the health "
        f"check reads as a stale claim. Declare it first: agentihooks swarm {slug} wait --on checks <pr url> | reply "
        f'<inbox item> | task <id> when the tick can end it, else agentihooks swarm {slug} wait <minutes> --reason "<what '
        f'you wait on>" (at most 60) and agentihooks swarm {slug} progress --doing "<what>" --ends-when "<what>" at '
        "least every 30 minutes, because a bare wait alone still counts as quiet."
    )


def _gh_args(tokens: list[str]) -> list[str]:
    from pathlib import Path

    if not tokens or Path(tokens[0]).name != "gh":
        return []
    args = tokens[1:]
    while args and args[0].startswith("-"):
        args = args[2:] if args[0] in ("-R", "--repo", "--hostname") else args[1:]
    return args


def _github_watch(tokens: list[str]) -> bool:
    args = _gh_args(tokens)
    return args[:2] == ["run", "watch"] or (
        args[:2] == ["pr", "checks"] and any(flag in ("--watch", "--watch=true") for flag in args[2:])
    )


def _full_run_view(tokens: list[str]) -> bool:
    args = _gh_args(tokens)
    return args[:2] == ["run", "view"] and not any(
        arg.split("=")[0] in NARROW_VIEWS or arg[:2] == "-j" for arg in args[2:]
    )


def _check_read(tokens: list[str]) -> bool:
    from pathlib import Path

    if tokens and Path(tokens[0]).name == "agentihooks":
        return tokens[1:2] == ["swarm"] and tokens[3:5] == ["merge", "state"]
    args = _gh_args(tokens)
    if args[:2] == ["pr", "checks"]:
        return True
    if args[:2] == ["pr", "view"]:
        return any("statusCheckRollup" in arg for arg in args[2:])
    if args[:2] in (["run", "view"], ["run", "list"]):
        return not any(arg.split("=")[0] in LOG_VIEWS for arg in args[2:])
    return args[:1] == ["api"] and any(CHECK_PATH_RE.search(arg) for arg in args[1:])


def _loop_commands(loop: str) -> list[list[str]]:
    from hooks.context.shell_commands import commands

    try:
        return commands(loop)
    except ValueError:
        return []


def _check_loop(command: str) -> bool:
    looped = any(_check_read(tokens) for loop in LOOP_RE.finditer(command) for tokens in _loop_commands(loop.group(1)))
    return looped and not _reads_once(command)


def _reads_once(command: str) -> bool:
    """Whether the loops of the command are one pass over different items: nothing sleeps, a gh command names the item
    of each loop around a check read, each read names an item and no loop holds the same read twice."""
    if re.search(r"\bsleep\b", command):
        return False
    around: list[tuple[list[str], list[list[str]], list[list[str]]]] = []
    for _, names, loop in _loops(command):
        plain = _loop_commands(loop)
        found = plain + _quoted_commands(loop)
        if any(map(_check_read, found)):
            around.append((names, [tokens for tokens in plain if _check_read(tokens)], found))
    items = [name for names, _, _ in around for name in names]
    return bool(around) and all(
        any(_gh_args(tokens) and _names(tokens, name) for tokens in found for name in names)
        and all(any(_names(tokens, name) for name in items) for tokens in found if _check_read(tokens))
        and all(reads.count(tokens) == 1 for tokens in reads)
        for names, reads, found in around
    )


def _loops(command: str) -> list[tuple[str, list[str], str]]:
    """Each closed loop of the command, inner ones included, as its keyword, the names it gives each item, and its whole
    text. A ``while`` loop names items only when its whole condition is a ``read`` with no time limit."""
    opened: list[tuple[str, list[str], int]] = []
    loops: list[tuple[str, list[str], str]] = []
    for word in LOOP_WORD_RE.finditer(command):
        if word["for"]:
            opened.append(("for", [word["variable"]] if word["variable"] else [], word.start("for")))
        elif word["other"]:
            given = READ_ITEM_RE.match(command, word.end()) if word["other"] == "while" else None
            opened.append((word["other"], given[1].split() if given else [], word.start("other")))
        elif opened:
            keyword, names, start = opened.pop()
            loops.append((keyword, names, command[start : word.end()]))
    return loops


def _for_loops(command: str) -> list[tuple[str, str]]:
    """Each closed ``for`` loop of the command, inner ones included, as its variable and its whole text."""
    return [("".join(names), loop) for keyword, names, loop in _loops(command) if keyword == "for"]


def _names(tokens: list[str], variable: str) -> bool:
    """Whether the command names the loop's variable, so each round reads something else."""
    return bool(variable) and any(re.search(rf"\$\{{?{variable}(?!\w)", arg) for arg in tokens)


def _lists_runs(tokens: list[str]) -> bool:
    args = _gh_args(tokens)
    return args[:2] == ["run", "list"] or (
        args[:1] == ["api"] and any(WORKFLOW_RUNS_RE.search(arg) for arg in args[1:])
    )


def _repeats_read(tokens: list[str], variable: str) -> bool:
    """Whether a command of a ``for`` loop reads the same check status each round: a read that names the loop's variable
    reads another run each time, and a run list has a refusal of its own."""
    if not _check_read(tokens) or _gh_args(tokens)[:2] == ["run", "list"] or LOG_PATH_RE.search(" ".join(tokens)):
        return False
    return not _names(tokens, variable)


def _looped_commands(command: str) -> list[tuple[str, list[str]]]:
    """Each command a ``for`` loop of the command that sleeps runs every round, with the loop's variable. What stands
    before ``do`` runs once and is left out."""
    from pathlib import Path

    looped: list[tuple[str, list[str]]] = []
    for variable, loop in _for_loops(command):
        if variable:
            loop = re.sub(rf"\$\(\([^()]*\b{variable}\b[^()]*\)\)", f"${variable}", loop)
        body = re.split(r"[;\n]\s*do\b", loop, maxsplit=1)[-1]
        found = _loop_commands(body)
        if any(Path(tokens[0]).name == "sleep" for tokens in found):
            looped += [(variable, tokens) for tokens in found + _quoted_commands(body)]
    return looped


def _quoted_commands(loop: str) -> list[list[str]]:
    """The commands of each ``$(...)`` of the loop; the splitter misses a quoted one that holds a parenthesis."""
    found: list[list[str]] = []
    for opening in re.finditer(r"\$\((?!\()", loop):
        inner, depth = loop[opening.end() :], 1
        for bracket in re.finditer(r"[()]", inner):
            depth += 1 if bracket.group() == "(" else -1
            if not depth:
                found += _loop_commands(inner[: bracket.start()])
                break
    return found


def _loop_text(slug: str) -> str:
    """What a worker reads about its loop over GitHub check status: the wait that replaces it."""
    return (
        "A loop over GitHub check status polls what the swarm already waits on. "
        f"Run agentihooks swarm {slug} wait --on checks <pr url> or <run url> and end the turn; "
        "the swarm ends the wait when the checks finish or turn red and tells you through the inbox. "
        "Single reads such as gh pr checks <pr> or gh run view <id> --log-failed stay allowed."
    )


def _nested_check_loop(command: str) -> bool:
    """Whether a ``while`` or ``until`` loop repeats a check read ``_check_loop`` misses: the loop holds a loop of its
    own, or the read stands in a quoted ``$(...)`` with a parenthesis in it."""
    from hooks.context._strip import without_unrun_loops

    command = without_unrun_loops(command)
    looped = any(
        _check_read(tokens) and not LOG_PATH_RE.search(" ".join(tokens))
        for keyword, _, loop in _loops(command)
        if keyword != "for"
        for tokens in _loop_commands(loop) + _quoted_commands(loop)
    )
    return looped and not _reads_once(command)


def _log_nested_loop(slug: str, name: str, tool: str, command: str) -> None:
    """Leave one observe row in the gate log for a nested check loop, which still runs."""
    from scripts.gates.base import Who

    if not _nested_check_loop(command):
        return
    log: Any = import_module("scripts.gates.log")
    who = Who(name=name, task=os.environ.get("AGENTIHOOKS_SWARM_TASK", ""))
    try:
        log.append(slug, log.Row.of(NESTED_LOOP, "observe", who, tool, _loop_text(slug)))
    except OSError as error:
        print(f"nested loop over GitHub not logged: {error}", file=sys.stderr)


def _loop_refusal(slug: str, command: str) -> str:
    """Why a worker's loop over GitHub is refused and the wait that replaces it, or an empty string."""
    from hooks.context._strip import without_unrun_loops

    command = without_unrun_loops(command)
    counted = _looped_commands(command)
    if _check_loop(command) or any(_repeats_read(tokens, variable) for variable, tokens in counted):
        return _loop_text(slug)
    if any(_lists_runs(tokens) and not _names(tokens, variable) for variable, tokens in counted):
        return (
            "A loop that lists runs asks GitHub again and again for one run. gh workflow run prints the link of the "
            "run it starts; after a push, read the link with a single gh run list. Then run agentihooks swarm "
            f"{slug} wait --on checks <run url> and end the turn; the swarm ends the wait when the run finishes and "
            "tells you through the inbox."
        )
    return ""


def _watch_text(slug: str) -> str:
    """What a worker reads about its GitHub watch: the wait that replaces it."""
    return (
        "Independent GitHub watches spend the shared GitHub hourly quota. "
        f"Use agentihooks swarm {slug} wait --on checks <pr url> or <run url>. "
        "The swarm tick resolves these waits centrally."
    )


def _loop_lists(found: list[list[str]]) -> dict[str, list[str]]:
    """The words each ``for`` loop of the commands gives its variable."""
    loops = [tokens for tokens in found if tokens[:1] == ["for"] and tokens[2:3] == ["in"]]
    return {name: words for _, name, _, *words in loops if name.isidentifier()}


def _spelled(arg: str, lists: dict[str, list[str]]) -> list[str]:
    """``arg`` once per word of the loop whose variable it names, or alone when it names none."""
    for name, words in lists.items():
        pieces = re.split(rf"\$(?:\{{{name}\}}|{name}(?!\w))", arg)
        if len(pieces) > 1:
            return [word.join(pieces) for word in words]
    return [arg]


def _runs_read(tokens: list[str], lists: dict[str, list[str]]) -> set[str]:
    """The numbers of the Actions runs whose status one gh command reads, loop variables spelled out."""
    if not _check_read(tokens):
        return set()
    args = _gh_args(tokens)
    spelled = [word for arg in args[1:] for word in _spelled(arg, lists)]
    if args[:2] == ["run", "view"]:
        return {word for word in spelled if word.isdigit()}
    return {number for word in spelled for number in RUN_PATH_RE.findall(word)}


def _seeks_log(found: list[list[str]]) -> bool:
    """Whether the commands read a log, or the job numbers a log is fetched with, which no wait notice replaces."""
    for args in map(_gh_args, found):
        text = " ".join(args)
        if (
            any(arg.split("=")[0] in LOG_VIEWS for arg in args)
            or LOG_PATH_RE.search(text)
            or JOB_NUMBER_RE.search(text)
        ):
            return True
    return False


def _status_runs(found: list[list[str]]) -> set[str]:
    """The runs whose status the commands read for its own sake."""
    lists = _loop_lists(found)
    return set() if _seeks_log(found) else {number for tokens in found for number in _runs_read(tokens, lists)}


def _covered(slug: str, name: str) -> set[str]:
    """The numbers of the Actions runs the agent's own open wait covers."""
    from scripts.swarm import run_wait

    wait: Any = declared_wait(slug, name)
    on: dict[str, Any] = (wait or {}).get("on") or {}
    urls = run_wait.targets(on) if on else []
    return {number for url in urls for _, number in run_wait.RUN_URL.findall(url)}


def _covered_notice(slug: str, name: str, payload: dict[str, Any]) -> str:
    """What a worker is told that reads the status of a run its own open wait covers."""
    tool_input: dict[str, Any] = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or tool_input.get("cmd"))
    if payload.get("tool_name") not in WAIT_TOOLS or "gh" not in command:
        return ""
    read = _status_runs(_loop_commands(command))
    covered = sorted(read & _covered(slug, name)) if read else []
    if not covered:
        return ""
    return (
        f"=== SWARM WAIT ===\nYour open checks wait already covers run {', '.join(covered)}. It ends by itself when "
        "the run finishes or turns red, and your inbox then names the result and the failed jobs, so read no status "
        "of it meanwhile: do other work of your task or end the turn."
    )


def _log_waited_reads(slug: str, name: str, tool: str, found: list[list[str]]) -> None:
    """Leave one observe row in the gate log for each run the commands read while the agent's own wait covers it, and
    one fail-open row for each run read while that wait cannot be read."""
    from scripts.gates.base import Who

    log: Any = import_module("scripts.gates.log")
    read = _status_runs(found)
    if not read:
        return
    from scripts.swarm.store import SwarmError
    from scripts.swarm.store_faults import StoreError

    who = Who(name=name, task=os.environ.get("AGENTIHOOKS_SWARM_TASK", ""))
    try:
        kind, runs, why = "observe", read & _covered(slug, name), ", which its own declared wait covers"
    except (SwarmError, StoreError, OSError, ValueError) as error:
        kind, runs, why = "fail-open", read, f" while its own declared wait could not be read: {error}"
    try:
        for number in sorted(runs):
            log.append(slug, log.Row.of(WAITED_READ, kind, who, tool, f"read the status of run {number}{why}"))
    except OSError as error:
        print(f"waited run read not logged: {error}", file=sys.stderr)


def check_github_watch(payload: dict[str, Any]) -> None:
    from hooks.context.shell_commands import commands
    from hooks.hook_manager import BlockAction
    from scripts.swarm.naming import lane_of

    slug, name = (os.environ.get(key) for key in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME"))
    if not slug or not name or payload.get("tool_name") not in WAIT_TOOLS:
        return
    tool_input: dict[str, Any] = payload.get("tool_input") or {}
    command = tool_input.get("command") or tool_input.get("cmd")
    found = commands(command) if command else []
    if lane_of(name) in WAITERS and any(_github_watch(tokens) for tokens in found):
        raise BlockAction(_watch_text(slug))
    refusal = _loop_refusal(slug, command) if lane_of(name) in WAITERS and command else ""
    if refusal:
        raise BlockAction(refusal)
    if any(_full_run_view(tokens) for tokens in found):
        raise BlockAction(
            "gh run view without --json, --log, --log-failed or --job reads the annotations of every job, "
            "one REST call per job, from the shared GitHub hourly quota. "
            "Ask for what you need: gh run view <id> --json status,conclusion,jobs, --log-failed, or --job <job id>."
        )
    if lane_of(name) in WAITERS and command:
        _log_nested_loop(slug, name, str(payload["tool_name"]), command)
    if lane_of(name) in WORKERS:
        _log_waited_reads(slug, name, str(payload["tool_name"]), found)
