"""Launch and step the operator's troubleshooting crew on one swarm ledger.

The launch-troubleshooting-crew skill runs this through its entry point, with one stage per call; every stage takes
--dry-run, which prints the commands and writes nothing. A stage whose task title the ledger would refuse stops
before its first write, dry run or not.

plan     prints the whole crew plan for the given counts, models and efforts and runs nothing.
scout    saves the earlier focus, eng lane and working agents, sets the eng lane to the scout model and effort, adds
         one eng troubleshoot task per scout, focuses only the crew, records the order as a canon seat note, asks
         every agent on another task to hand off, and prints the thirty minute intent cron and the restore command.
fix      refuses until every scout task is done, then adds the fixer tasks for the proven causes and focuses them.
critics  prints the critic sub agents the master launches over the fixers' pull requests.
harden   adds the hardening task and focuses it.
restore  puts the eng lane back, unfocuses the crew and focuses the earlier targets still open, in their order.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, astuple, dataclass, field
from pathlib import Path
from typing import Any

from scripts.swarm_ledger import ledger_comments

ORDER = (
    "You will send 5 scouts agents running opus effort xhigh each to trouble shoot. You will continue this until the "
    "cause is proven. Once the cause is proven you will send 5 engineers working together to fix the issues running "
    "opus effort xhigh and complete the priorities. Then you will send 3 qa agenrs critics running fable effort xhigh "
    "to critic everything and the engineers will fix it again. Once the old fallback is removed and we know our tick "
    "and controller is working fine we going to blind it with feature map testing, semgrep, unit test, smoke test and "
    "anti regression. This is the verbatin intent that the cron should remember the master every 30 mins so never "
    "drift. This is the only priority. Only this and follow ups real resulting from the troubleshooting priority "
    "medium, high and critical."
)
LAUNCH_QUOTE = (
    "when we face for lets say 2 hours max a problem that cannot solve we stop all work and launch that skill so the "
    "master gets a bruteforce crew"
)
HARDENING = ("feature map tests", "Semgrep rules", "unit tests", "smoke tests", "anti regression tests")
CRON = "*/30 * * * *"
EFFORT_RANK = ("low", "medium", "high", "xhigh")
CEILING = "high"
STATE_NAME = "troubleshooting-crew.json"
ARCHIVE_NAME = "troubleshooting-crew-{crew}.json"
ROLES = ("scouts", "fixers", "critics")
SPARE = "open: find a cause no other scout's hypothesis names"
FOCUS_REASON = "troubleshooting crew"
RESTORE_REASON = "troubleshooting crew ended"
ENTRY = '"${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/skills/launch-troubleshooting-crew/scripts/crew.py'
SCOUT_TEXT = (
    "Problem: {problem}\nHypothesis to prove or refute: {hypothesis}\nScouting mode: read live data and the code, "
    "write no code and commit nothing. Mark every claim confirmed, refuted or unproven with its evidence. Close with "
    "done and the root cause, the evidence and the filed follow up. A refuted hypothesis closes with done --refuted and "
    "--evidence, one link to what refutes it, once a master or slave agreed; an unproven one is not refuted."
)
SCOUT_CONTRACT = (
    "--must",
    "the hypothesis is confirmed, refuted or unproven with evidence",
    "--check",
    "the evidence cited on the task",
    "--judge",
    "master",
)
FIXER_TEXT = (
    "Proven causes:\n{proven}\nFix only what these causes name, working together with the fixer tasks {peers} "
    "through the inbox, and complete the priorities. Every fix ships its regression test."
)
HARDEN_TEXT = "Lock the fixed behaviour once the fixes are merged and proven live: {locks}. Causes fixed: {causes}"
DISTINCT = {
    "scout": "one scout of the troubleshooting crew, each with its own hypothesis",
    "fix": "one fixer of the troubleshooting crew working with its peers",
    "harden": "the hardening task of one troubleshooting crew",
}
CANON_TEXT = (
    'Troubleshooting crew order of the operator, at xhigh since nobody runs at max: "{order}" This run\'s layout: '
    "{layout}. Follow it until "
    "the crew ends because the operator made this crew the only priority while it runs"
)
CRON_TEXT = "Troubleshooting crew on {slug}, the operator's order: {order} This run's layout: {layout}."
CRITIC_TEXT = (
    "Critic for the troubleshooting crew on: {problem}. Proven causes: {causes}. Review every change of the "
    "tasks {fixers}. Edit nothing; send every finding with its evidence to the fixer that owns it."
)
STOP_TEXT = (
    "The operator's troubleshooting crew {crew} stopped all other work on {slug}. At your next stop write your "
    "Handoff v2 and run agentihooks swarm {slug} handoff with it, then stop."
)
LANE_KEYS = {"agent": "eng-agent", "model": "eng-model", "effort": "eng-effort", "effort_max": "effort-max"}
NO_CREW = "no troubleshooting crew on {slug}: run the scout stage first"
NO_CAUSE = "name every proven cause with --cause; a hypothesis is never a cause"
OPEN_SCOUTS = "the scouts {scouts} are not done: keep scouting until every cause is proven"
NO_FIXERS = "no fixer tasks yet: run the fix stage once every cause is proven"
NO_HARDEN = "this crew was launched with --no-harden"
NO_AGENTS = "every crew stage needs at least one agent"
NO_WORDS = "a crew stage above high needs the operator's own words in --effort-words; nothing was written"
NO_PROBLEM = "state the problem with --problem"
NO_NAME = "name this session with --as or AGENTIHOOKS_AGENT_NAME"
REFUSED_TITLE = "the ledger would refuse the title of crew task {task}: {reasons}; nothing was written"
HIS_FOCUS = (
    "the earlier focus {targets} is operator ordered: pass his words for this crew with --quote; nothing was written"
)

Runner = Callable[[list[str]], str]


class CommandFailed(Exception):
    """An agentihooks command the crew ran exited with an error."""


@dataclass(frozen=True)
class Stage:
    """One crew stage: how many agents, on which model and effort."""

    count: int
    model: str
    effort: str


@dataclass(frozen=True)
class Crew:
    """The crew layout: every stage at high unless the operator's words raise one."""

    scouts: Stage = Stage(5, "opus", "high")
    fixers: Stage = Stage(5, "opus", "high")
    critics: Stage = Stage(3, "fable", "high")
    harden: bool = True
    effort_words: str = ""


@dataclass
class State:
    """What a launch saved so later stages and the restore can run."""

    crew_id: str
    problem: str
    crew: dict[str, Any]
    earlier_focus: list[dict[str, Any]] = field(default_factory=list)
    earlier_lane: dict[str, str] = field(default_factory=dict)
    scout_tasks: list[str] = field(default_factory=list)
    fixer_tasks: list[str] = field(default_factory=list)
    harden_task: str = ""
    causes: list[str] = field(default_factory=list)
    launched: bool = False
    stopped_agents: list[dict[str, str]] = field(default_factory=list)


def crew_id(now: float) -> str:
    """Name a crew from the UTC second it launched, as its date and its time of day in two groups of six digits."""
    return "crew-" + time.strftime("%y%m%d-%H%M%S", time.gmtime(now))


def numbered(cid: str, kind: str, count: int, start: int = 0) -> list[str]:
    """Task ids of crew ``cid`` of one kind, numbered after the ``start`` it already has."""
    return [f"{cid}-{kind}-{n}" for n in range(start + 1, start + count + 1)]


def hypotheses_for(count: int, given: Sequence[str]) -> list[str]:
    """One hypothesis per scout; scouts past the given ones hunt for a cause no other scout holds."""
    return [*given[:count], *[SPARE] * (count - len(given))]


def swarm(slug: str, *rest: str) -> list[str]:
    """An agentihooks swarm command on ``slug``."""
    return ["agentihooks", "swarm", slug, *rest]


def ledger(slug: str, who: str, *rest: str) -> list[str]:
    """An agentihooks ledger command on ``slug`` as ``who``."""
    return ["agentihooks", "ledger", "--slug", slug, "--as", who, *rest]


def ledger_get(slug: str, item: str) -> list[str]:
    """Read one ledger item or collection."""
    return ["agentihooks", "ledger", "--slug", slug, "get", item]


def held(stage: Stage) -> Stage:
    """The stage with an effort above xhigh, such as max from the operator's order or a saved crew, held at xhigh."""
    return stage if stage.effort in EFFORT_RANK else Stage(stage.count, stage.model, EFFORT_RANK[-1])


def lane_commands(slug: str, stage: Stage) -> list[list[str]]:
    """Set the eng lane to the stage's model and effort, raising the swarm effort ceiling for a stage above high."""
    stage = held(stage)
    above = EFFORT_RANK.index(stage.effort) > EFFORT_RANK.index(CEILING)
    ceiling = [f"effort-max={stage.effort}"] if above else []
    return [swarm(slug, "set", f"eng-model={stage.model}", f"eng-effort={stage.effort}", *ceiling)]


def focus_commands(slug: str, tasks: Sequence[str], quote: str, lead: str) -> list[list[str]]:
    """Focus ``tasks`` in order, the first with ``lead``: --only drops every other focus, --bottom queues it."""
    return [
        swarm(slug, "focus", f"tasks/{task}", "--bottom" if n else lead, "--reason", FOCUS_REASON, "--quote", quote)
        for n, task in enumerate(tasks)
    ]


def add_task(slug: str, who: str, task: str, kind: str, *rest: str) -> list[str]:
    """Add one urgent eng lane crew task named by its id, refusing a title the ledger would refuse."""
    title = f"Troubleshooting crew {task}"
    if found := ledger_comments.problems(title, "item"):
        sys.exit(REFUSED_TITLE.format(task=task, reasons="; ".join(found)))
    lane = ("--lane", "eng", "--kind", "troubleshoot" if kind == "scout" else "code", "--rank", "urgent")
    distinct = ("--not-duplicate", DISTINCT[kind])
    return ledger(slug, who, "task", "add", task, title, *distinct, *lane, *rest)


def scout_task(slug: str, who: str, task: str, problem: str, hypothesis: str) -> list[str]:
    """Add one scout as an eng lane troubleshoot task: an engineer in scouting mode, no code."""
    text = SCOUT_TEXT.format(problem=problem, hypothesis=hypothesis)
    return add_task(slug, who, task, "scout", "--description", text, *SCOUT_CONTRACT)


def fixer_task(slug: str, who: str, task: str, causes: Sequence[str], peers: Sequence[str]) -> list[str]:
    """Add one fixer as an eng lane code task over the proven causes."""
    proven = "\n".join(f"- {cause}" for cause in causes)
    text = FIXER_TEXT.format(proven=proven, peers=", ".join(peers))
    return add_task(slug, who, task, "fix", "--description", text)


def harden_task(slug: str, who: str, task: str, causes: Sequence[str]) -> list[str]:
    """Add the hardening task that locks the fixed behaviour."""
    text = HARDEN_TEXT.format(locks=", ".join(HARDENING), causes="; ".join(causes))
    return add_task(slug, who, task, "harden", "--description", text)


def layout(crew: Crew) -> str:
    """This run's crew layout in plain words, with the operator's words when they raise a stage above high."""
    stages = zip(ROLES, (crew.scouts, crew.fixers, crew.critics))
    text = ", ".join(f"{role} {stage.count} at {stage.model} {stage.effort}" for role, stage in stages)
    return f"{text}, above high on the operator's words: {crew.effort_words}" if crew.effort_words else text


def canon_note(slug: str, crew: Crew, quote: str) -> list[str]:
    """Record the crew order and this run's layout as a canon seat note warranted by the operator's words."""
    text = CANON_TEXT.format(order=ORDER, layout=layout(crew))
    return swarm(slug, "learned", text, "--maturity", "canon", "--warrant", quote)


def cron(slug: str, crew: Crew) -> dict[str, Any]:
    """The seat cron the master sets on the scheduler: the crew order every thirty minutes and this run's layout."""
    prompt = CRON_TEXT.format(slug=slug, order=ORDER, layout=layout(crew))
    return {"cron": CRON, "recurring": True, "prompt": prompt}


def critic_agents(crew: Crew, state: State) -> list[dict[str, Any]]:
    """The critic sub agents the master launches; each reviews every fixer pull request and edits nothing."""
    causes, fixers = "; ".join(state.causes), ", ".join(state.fixer_tasks)
    brief = CRITIC_TEXT.format(problem=state.problem, causes=causes, fixers=fixers)
    stage = held(crew.critics)
    return [
        {"name": f"critic-{n}", "model": stage.model, "effort": stage.effort, "prompt": brief}
        for n in range(1, stage.count + 1)
    ]


def stop_commands(slug: str, state: State) -> list[list[str]]:
    """Ask every agent working on another task to hand off at its next stop, so its task waits for the restore."""
    text = STOP_TEXT.format(crew=state.crew_id, slug=slug)
    return [["agentihooks", "msg", "send", agent["name"], text] for agent in state.stopped_agents]


def restore_commands(slug: str, state: State, quote: str) -> list[list[str]]:
    """Put the eng lane back, unfocus the crew and focus the earlier targets in their order with their earlier lock."""
    settings = [f"{LANE_KEYS[key]}={value}" for key, value in state.earlier_lane.items() if key in LANE_KEYS]
    commands = [swarm(slug, "set", *settings)] if settings else []
    crew_tasks = [*state.scout_tasks, *state.fixer_tasks, *[t for t in [state.harden_task] if t]]
    words = ("--reason", RESTORE_REASON, "--quote", quote)
    commands += [swarm(slug, "unfreeze", f"tasks/{task}", *words) for task in crew_tasks]
    return commands + [restore_focus(slug, row, quote) for row in state.earlier_focus]


def restore_focus(slug: str, row: dict[str, Any], quote: str) -> list[str]:
    """Restore one earlier focus row with the fresh restore words, locked only when it was locked before."""
    lock = "on" if row.get("locked") else "off"
    return swarm(slug, "focus", row["target"], "--bottom", "--reason", RESTORE_REASON, "--quote", quote, "--lock", lock)


def plan(slug: str, crew: Crew, problem: str, hypotheses: Sequence[str], now: float) -> dict[str, Any]:
    """The whole crew plan in stage order, for a dry run."""
    cid = crew_id(now)
    scouts = numbered(cid, "scout", crew.scouts.count)
    stages: list[dict[str, Any]] = [
        {"stage": "scout", **asdict(crew.scouts), "tasks": dict(zip(scouts, hypotheses_for(len(scouts), hypotheses)))},
        {"stage": "fix", **asdict(crew.fixers), "tasks": numbered(cid, "fix", crew.fixers.count)},
        {"stage": "critics", **asdict(crew.critics), "as": "master sub agents"},
    ]
    stages += [{"stage": "harden", "task": f"{cid}-harden", "locks": list(HARDENING)}] if crew.harden else []
    return {
        "slug": slug,
        "crew": cid,
        "problem": problem,
        "stages": stages,
        "cron": cron(slug, crew),
        "effort_words": crew.effort_words,
    }


def state_path(slug: str) -> Path:
    """Where the crew state of ``slug`` lives."""
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "swarm" / slug / STATE_NAME


def load_state(slug: str) -> State:
    """Read the saved crew state, refusing when no crew was launched."""
    path = state_path(slug)
    if not path.exists():
        sys.exit(NO_CREW.format(slug=slug))
    data = json.loads(path.read_text())
    data["earlier_focus"] = [row if isinstance(row, dict) else {"target": row} for row in data.get("earlier_focus", [])]
    return State(**data)


def save_state(slug: str, state: State) -> None:
    """Write the crew state of ``slug``."""
    path = state_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(state), indent=2) + "\n")


def run(command: list[str]) -> str:
    """Run one agentihooks command and return its output, raising CommandFailed on a failure."""
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode:
        raise CommandFailed(f"{' '.join(command[:4])} failed: {(result.stderr or result.stdout).strip()}")
    return result.stdout


def alive(slug: str, target: str, runner: Runner) -> bool:
    """Whether a focus target still exists on the ledger and is not done."""
    try:
        row: dict[str, Any] = json.loads(runner(ledger_get(slug, target)))
    except CommandFailed:
        return False
    return not row.get("done") and row.get("state") != "done"


def earlier(slug: str, runner: Runner) -> tuple[list[dict[str, Any]], dict[str, str], list[dict[str, str]]]:
    """The focus rows in their order, the eng lane settings and the working agents before the crew."""
    rows: list[dict[str, Any]] = json.loads(runner(ledger_get(slug, "freezes")))
    status: dict[str, Any] = json.loads(runner(swarm(slug, "status", "--json")))
    config: dict[str, Any] = status["config"]
    eng: dict[str, str] = config["lanes"]["eng"]
    lane = {key: eng[key] for key in ("agent", "model", "effort") if key in eng}
    agents: list[dict[str, str]] = status["agents"]
    working = [{"name": a["name"], "task": a["task"]} for a in agents if a.get("task") and a.get("lane") != "master"]
    focus = [row for row in rows if row["verb"] == "focus"]
    return focus, {**lane, "effort_max": config["effort_max"]}, working


def task_done(slug: str, task: str, runner: Runner) -> bool:
    """Whether ``task`` is done on the ledger."""
    row: dict[str, Any] = json.loads(runner(ledger_get(slug, f"tasks/{task}")))
    return bool(row.get("done")) or row.get("state") == "done"


def execute(
    commands: Sequence[list[str]], runner: Runner, dry: bool, landed: Callable[[list[str]], None] | None = None
) -> None:
    """Print each command; unless this is a dry run, run it and report it to ``landed`` once it succeeded."""
    for command in commands:
        print(json.dumps(command))
        if dry:
            continue
        runner(command)
        if landed:
            landed(command)


def launched(args: argparse.Namespace, crew: Crew, runner: Runner) -> State:
    """The running crew's state, or a new one holding the focus, eng lane and working agents from before it."""
    if state_path(args.slug).exists():
        return load_state(args.slug)
    state = State(crew_id(args.now), args.problem, asdict(crew))
    if not args.dry_run:
        state.earlier_focus, state.earlier_lane, state.stopped_agents = earlier(args.slug, runner)
    return state


def recorder(slug: str, state: State) -> Callable[[list[str]], None]:
    """Record each scout task in the crew state once its add landed."""

    def landed(command: list[str]) -> None:
        if command[6:8] == ["task", "add"]:
            state.scout_tasks = [*state.scout_tasks, command[8]]
            save_state(slug, state)

    return landed


def stage_scout(args: argparse.Namespace, crew: Crew, runner: Runner) -> dict[str, Any]:
    """Launch the crew, finish a launch that failed partway, or add scouts to the running crew.

    The earlier focus and lane are saved before any write, and each scout is recorded only once its add landed.
    """
    state = launched(args, crew, runner)
    first = not state.launched
    held = [row["target"] for row in state.earlier_focus if row.get("locked")]
    if first and held and args.quote == LAUNCH_QUOTE:
        sys.exit(HIS_FOCUS.format(targets=", ".join(held)))
    scouts = numbered(state.crew_id, "scout", crew.scouts.count, 0 if first else len(state.scout_tasks))
    hypotheses = zip(scouts, hypotheses_for(len(scouts), args.hypothesis))
    commands = lane_commands(args.slug, crew.scouts)
    commands += [
        scout_task(args.slug, args.who, t, args.problem, h) for t, h in hypotheses if t not in state.scout_tasks
    ]
    commands += focus_commands(args.slug, scouts, args.quote, "--only" if first else "--bottom")
    commands += [canon_note(args.slug, crew, args.quote), *stop_commands(args.slug, state)] if first else []
    if not args.dry_run:
        save_state(args.slug, state)
    execute(commands, runner, args.dry_run, recorder(args.slug, state))
    if not args.dry_run:
        state.launched = True
        save_state(args.slug, state)
    restore = f"python3 {ENTRY} restore {args.slug}"
    focus = [row["target"] for row in state.earlier_focus]
    return {
        "crew": state.crew_id,
        "scouts": scouts,
        "earlier_focus": focus,
        "cron": cron(args.slug, crew),
        "restore": restore,
    }


def stage_fix(args: argparse.Namespace, crew: Crew, runner: Runner) -> dict[str, Any]:
    """Add the fixers once every scout is done and the master names the proven causes."""
    if not args.cause:
        sys.exit(NO_CAUSE)
    state = load_state(args.slug)
    open_scouts = [t for t in state.scout_tasks if not task_done(args.slug, t, runner)]
    if open_scouts:
        sys.exit(OPEN_SCOUTS.format(scouts=", ".join(open_scouts)))
    fixers = numbered(state.crew_id, "fix", crew.fixers.count)
    commands = lane_commands(args.slug, crew.fixers)
    commands += [fixer_task(args.slug, args.who, t, args.cause, [p for p in fixers if p != t]) for t in fixers]
    commands += focus_commands(args.slug, fixers, args.quote, "--bottom")
    execute(commands, runner, args.dry_run)
    if not args.dry_run:
        state.fixer_tasks, state.causes = fixers, list(args.cause)
        save_state(args.slug, state)
    return {"crew": state.crew_id, "fixers": fixers, "causes": list(args.cause)}


def stage_critics(args: argparse.Namespace, crew: Crew, runner: Runner) -> dict[str, Any]:
    """Print the critic sub agents for the master to launch, once the fixers exist."""
    state = load_state(args.slug)
    if not state.fixer_tasks:
        sys.exit(NO_FIXERS)
    return {"crew": state.crew_id, "critics": critic_agents(crew, state)}


def stage_harden(args: argparse.Namespace, crew: Crew, runner: Runner) -> dict[str, Any]:
    """Add and focus the hardening task."""
    state = load_state(args.slug)
    if not crew.harden:
        sys.exit(NO_HARDEN)
    if not state.fixer_tasks:
        sys.exit(NO_FIXERS)
    task = f"{state.crew_id}-harden"
    commands = [harden_task(args.slug, args.who, task, state.causes)]
    commands += focus_commands(args.slug, [task], args.quote, "--bottom")
    execute(commands, runner, args.dry_run)
    if not args.dry_run:
        state.harden_task = task
        save_state(args.slug, state)
    return {"crew": state.crew_id, "harden": task}


def stage_restore(args: argparse.Namespace, crew: Crew, runner: Runner) -> dict[str, Any]:
    """Put the eng lane and the earlier focus back, skipping targets done or gone since, then set the state aside."""
    state = load_state(args.slug)
    gone = [row for row in state.earlier_focus if not alive(args.slug, row["target"], runner)]
    state.earlier_focus = [row for row in state.earlier_focus if row not in gone]
    execute(restore_commands(args.slug, state, args.quote), runner, args.dry_run)
    if not args.dry_run:
        path = state_path(args.slug)
        path.rename(path.with_name(ARCHIVE_NAME.format(crew=state.crew_id)))
    restored = {
        "restored_focus": [row["target"] for row in state.earlier_focus],
        "skipped_focus": [row["target"] for row in gone],
        "restored_lane": state.earlier_lane,
    }
    return {"crew": state.crew_id, **restored, "stopped_agents": state.stopped_agents}


def stage_plan(args: argparse.Namespace, crew: Crew, runner: Runner) -> dict[str, Any]:
    """The dry run plan of every stage."""
    return plan(args.slug, crew, args.problem, args.hypothesis, args.now)


STAGES = {
    "plan": stage_plan,
    "scout": stage_scout,
    "fix": stage_fix,
    "critics": stage_critics,
    "harden": stage_harden,
    "restore": stage_restore,
}


def parser() -> argparse.ArgumentParser:
    """The command line of every stage."""
    parse = argparse.ArgumentParser(prog="crew.py", description="the operator's troubleshooting crew")
    parse.add_argument("stage", choices=list(STAGES))
    parse.add_argument("slug")
    parse.add_argument("--problem", default="")
    parse.add_argument("--hypothesis", action="append", default=[])
    parse.add_argument("--cause", action="append", default=[])
    parse.add_argument("--quote", default=LAUNCH_QUOTE)
    parse.add_argument("--effort-words", default="")
    parse.add_argument("--as", dest="who", default=os.environ.get("AGENTIHOOKS_AGENT_NAME", ""))
    parse.add_argument("--dry-run", action="store_true")
    parse.add_argument("--no-harden", action="store_true")
    for role in ROLES:
        parse.add_argument(f"--{role}", type=int)
        parse.add_argument(f"--{role}-model")
        parse.add_argument(f"--{role}-effort", choices=EFFORT_RANK)
    return parse


def crew_from(args: argparse.Namespace, saved: dict[str, Any] | None) -> Crew:
    """The crew layout: the running crew's saved layout or the default, with the call's flags on top.

    A stage above high needs the operator's words in --effort-words, kept with the crew.
    """
    base = (
        Crew()
        if saved is None
        else Crew(
            **{r: Stage(**saved[r]) for r in ROLES}, harden=saved["harden"], effort_words=saved.get("effort_words", "")
        )
    )
    stages: dict[str, Stage] = {}
    for role in ROLES:
        given = (getattr(args, role), getattr(args, f"{role}_model"), getattr(args, f"{role}_effort"))
        stages[role] = held(
            Stage(*(old if new is None else new for new, old in zip(given, astuple(getattr(base, role)))))
        )
    if min(stage.count for stage in stages.values()) < 1:
        sys.exit(NO_AGENTS)
    words = args.effort_words or base.effort_words
    if not words and any(EFFORT_RANK.index(s.effort) > EFFORT_RANK.index(CEILING) for s in stages.values()):
        sys.exit(NO_WORDS)
    return Crew(**stages, harden=base.harden and not args.no_harden, effort_words=words)


def main(argv: Sequence[str] | None = None, runner: Runner = run, now: float | None = None) -> int:
    """Run one crew stage and print its result as JSON."""
    args = parser().parse_args(argv)
    args.now = time.time() if now is None else now
    if args.stage in ("plan", "scout") and not args.problem:
        sys.exit(NO_PROBLEM)
    if args.stage in ("scout", "fix", "harden") and not args.who and not args.dry_run:
        sys.exit(NO_NAME)
    path = state_path(args.slug)
    saved = json.loads(path.read_text())["crew"] if args.stage != "plan" and path.exists() else None
    try:
        result = STAGES[args.stage](args, crew_from(args, saved), runner)
    except CommandFailed as failed:
        sys.exit(str(failed))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
