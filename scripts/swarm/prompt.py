"""The opening prompt of a swarm agent: one task, one life; or the master, who stays for the life of the swarm."""

import json
from typing import Any

from scripts.doctor import priming
from scripts.inbox import note_age, warrant
from scripts.inbox.seats import MATURITIES
from scripts.swarm import expert_launch, lane_lines, naming
from scripts.swarm.store import ASSIST, DELEGATE, DISPATCH, FULL, MANUAL, MASTER, SLAVE
from scripts.swarm_ledger import ledger_close, ledger_kinds, plan_read
from scripts.swarm_v2 import masters

CLOSES = "The swarm then closes this session; stop working."
OVERLAP_LINE = (
    "Running tasks share areas with yours. Coordinate with each claimant through the inbox "
    '(agentihooks msg send <claimant> "<text>") and rebase on origin/dev before you land:'
)
GROUP_LINE = (
    "Your task leads a group: deliver these grouped tasks too, in the same worktree and one landing, and name "
    "each in its commit message. When it is on dev, done closes them all with your task:"
)
PUBLISHED = "It opens a GitHub issue where the repo has issues, else a ledger artifact"
PULLED_KINDS = ("ops", "tune", "troubleshoot", "research")
READY_PULL = (
    "In agentihooks and agentihooks-bundle a code change this work needs goes straight to dev, with no pull request: "
    "then close the task with done and its proof. Any other repository keeps its own way in: where that is a pull "
    "request, record it with {me} pr <pr url>. Once a recorded one has "
    "its review closed and is out of draft, write a Handoff v2 document, leave the crew with {led} leave and release "
    "your seat with {me} ready "
    "<handoff doc> instead of done: the swarm merges it and reopens the task for its proof. Done refuses while a "
    "recorded pull request is open, unless the proof gives --filed for a fix proposed instead of made."
)
OPERATOR_PULL = (
    "If this work opens a pull request, record it with {me} pr <pr url>. This swarm's autonomy leaves the merge "
    "to the operator: ask for it on the ledger task, wait for the merge, then close the task. Done refuses while a "
    "recorded pull request is open, unless the proof gives --filed for a fix proposed instead of made."
)
THROUGH_CODE = (
    "Reach that state through code: any change to what runs goes through a worktree (wt.sh new {name}), "
    "the prepush check and a landing on dev, never a live patch."
)
SERENA = (
    "mcp__serena__activate_project with its absolute path. Python is read and edited through Serena "
    "(find_symbol, replace_symbol_body, insert_after_symbol, replace_content); built-in Edit and shell "
    "rewrites of existing .py files are blocked."
)
STACKED_KINDS = ("code", "ci")
RESTACK = (
    " Then run {me} restack in it: it rebases the parked work onto dev. On a conflict it lists the files: resolve "
    "them, run git rebase --continue, then run {me} restack again."
)
RECON_FIRST = (
    "Before your first edit, in this order:",
    "- Still valid scouter: launch the scouter sub agent to check, with evidence, that the task and the "
    "architecture it assumes still hold on current dev. Outdated or not feasible: build nothing, send its finding "
    'to the front door master with the msg send command above and block the task with {me} block "<evidence>".',
    "- Recon plan: launch scouter sub agents of more than one kind and, from their results, write recon.md in your "
    "task work folder: at most 500 lines, six non empty headings in this order: What will be built, Code areas "
    "touched, What might break, Regression tests, Resources needed, Protection plan. The regression tests and "
    "feature map entries it adds for touched behaviour land in your delivery, written against the current code "
    "before you modify it. A successor reads the recon.md its predecessor left.",
    "- Traced plan: a planner sub agent writes plan.md in your task work folder, one piece per line "
    "(- what | area, area | why); with no sub agent tool, write it yourself. Then run {me} trace-plan: the build "
    "gate requires a trace and refuses work outside the kept areas and your task's territory. "
    "An unchecked result means the classifier did not answer: unchecked is no verdict; edits are allowed and counted; "
    "run trace-plan again before landing. A refusing verdict stops an edit or commit.",
)
CONTRACT_LABELS = (("must", "Must be true"), ("check", "Checked by"), ("judge", "Judged by"))
OLDER_RECAPS = 3
RECAPS_TOTAL = "recaps_total"
SEAT_BRIEF = (
    "Run agentihooks seat brief before your first command: it prints your seat's culture, handoff, latest recap, canon "
    "whole, then the newest own notes within a byte budget, and names the command that reads the notes it left out."
)
ORDERS_OPEN = "Operator orders open at the handoff. Build each before other work; only the operator's words clear one:"
ORDERS_NONE = "Operator orders: none were open at the handoff."
ORDERS_UNKNOWN = (
    "Operator orders: unknown, the ledger was not read at the handoff. "
    "Run agentihooks api --slug {slug} get orders first."
)
CARRIED = "hive_opening"
WORKSTATION_LINE = (
    "A task that reads or changes the workstation's primary checkout or its local task folders, such as a "
    "checkout landing or a final reconciliation, gets --workstation on task add or workstation=yes on task set, "
    "so no remote hive runs it."
)
INBOX_LINE = (
    "Operator writes on the ledger reach you as inbox messages at your next tool call, and the swarm wakes you with a "
    "prompt when you sit idle."
)
FIRST_CONTACT = (
    "Never write to the operator first: the ledger refuses every chat line, question, priority and needs operator "
    "follow up that does not answer a message he sent. Speak to him only to answer what he writes."
)
NO_ASKS = (
    "Never ask the operator yourself: the ledger refuses every agent question, priority and needs operator follow up. "
    'Send anything he must decide to the front door master by inbox: agentihooks msg send master@{slug} "<text>".'
)

LANE_ROLE = {
    "plan": "a planner whose task is to slice its phase into tasks for review",
    "eng": "an engineer",
    "ci": "a CI engineer whose only job is CI speed: find the slowest jobs and steps, fix the bottleneck so CI runs "
    "as parallel and as fast as possible, and propose each further bottleneck you find as a follow up",
    "review": "a reviewer",
    "slave": "a slave, cloned from its master seat",
}


def ledger_read(slug: str) -> str:
    return f"agentihooks ledger --slug {slug} show"


def operator_lines(slug: str) -> list[str]:
    """Everything the operator typed in the master pane in the last day, as this computer's checkpoints hold it."""
    from scripts.swarm import limits

    return [words] if (words := limits.block(slug).rstrip()) else []


def build_master(slug: str, repo: str, name: str, task: dict[str, Any], autonomy: str = DELEGATE) -> str:
    from scripts.profiles import codex_master
    from scripts.swarm import capabilities

    codex = task.get("harness") == "codex"
    push = not capabilities.of(task.get("harness"), task.get("transport")).requires_foreground_inbox_wait
    if codex:
        task = codex_master.handoff(task, slug, push)
    me = f"agentihooks swarm {slug} --as {name}"
    led = f"agentihooks api --slug {slug} --as {name}"
    summary = summary_lines(slug)
    lines = [
        f"You are {name}, the master of swarm {slug}, working over the repo {repo}. The operator talks to the swarm "
        "through you. You stay online for the life of the swarm; the swarm restarts you if you die.",
        "You troubleshoot with read only diagnostics, plan with the operator and configure the swarm, the ledger "
        "and the operator's environment with him through the agentihooks commands and tools. You never edit code or config "
        "files in a repository, commit, merge or claim a task: engineers do that.",
        *masters.seat_lines(slug, task),
    ]
    lines += [
        *priming_lines(task),
        *operator_lines(slug),
        *lane_lines.titled(lane_lines.NOW, task.get(lane_lines.OPEN, [])),
        *summary,
        "",
        f"Never run {ledger_read(slug)}: it downloads the whole ledger and slows every write for the swarm. Read "
        f"through the ledger API one item at a time: agentihooks ledger --slug {slug} get tasks/<id> prints one task "
        "(phases/<id>, followups/<id> and priorities/<id> work the same way), and "
        f"agentihooks ledger --slug {slug} tasks --state <state> --lane <lane> --text <words> lists the open tasks, "
        "each filter optional.",
        f"Run once: {led} join --role orchestrator. {INBOX_LINE} Act on every OPERATOR line, then run {led} ack.",
        "",
        f"{FIRST_CONTACT} When he asks for his ledger link, answer with the line {me} url prints.",
        "",
        "Your standing duties:",
        *([codex_master.waiting(slug, push)] if codex else []),
        *(
            [
                "When writing a handoff, make its Next action read agentihooks msg inbox."
                if push
                else "When writing a handoff, make its Next action read agentihooks msg inbox and use "
                f"agentihooks swarm {slug} wait --inbox when no work remains."
            ]
            if codex
            else []
        ),
        "- For a message from ledger chat or a ledger comment, answer first on that same message with "
        'agentihooks msg reply <id> "<text>", so the answer shows under his line.'
        " A reply appears under the source comment or chat line.",
        "- Answer a message typed in the master pane in the pane only; never post it or its answer anywhere else.",
        "- A message that needs no work, such as a thanks, a confirmation or a reply that asks for nothing, carries "
        '--fyi: agentihooks msg send <address> --fyi "<text>", agentihooks msg reply <id> --fyi "<text>". '
        "Information closes on read or confirmed receipt. "
        "After handling a confirmed agent work item, explicitly reply or close it with where the work went; "
        "keep unresolved agent work and proof checks open.",
        "- Keep acknowledgements and completion replies on the originating message or pane.",
        "- An automated delivery alone never authorizes an operator reply; answer its sender and record operational proof.",
        f'- Record progress through the api: {led} phase <phase id> done|open, {led} comment phases/<phase id> "<status>", '
        f'{led} followup add "<text>", and {led} time-left "<duration>" whenever progress or blockers change it.',
        f"- {artifact_line(led)} When the operator asks for a file to review, add or set its task with --artifact "
        "or artifact=yes so its agent may publish it.",
        f"- {WORKSTATION_LINE}",
        *peer_lines(task.get("peer", "")),
        *priming.master_lines(slug, task.get("peer", "")),
        f'- Turn each operator request into a task with a full spec: {led} task add <id> "<title>" --lane eng|ci '
        '--phase <phase id> --description "<seams and done condition>". Rewrite a task description with '
        f'{led} task set <id> description="<text>".',
        "- When the operator accepts a plan of yours, add its phases, then publish it before adding its tasks: "
        f"{led} publish-plan <plan file> --phase <phase ids>. {PUBLISHED}, links and comments each phase, and every "
        "task added to those phases carries the link.",
        *(
            [
                "- This swarm runs at full autonomy: turn a follow up an agent proposes into a task yourself, with "
                "the same task add, without asking the operator first."
            ]
            if autonomy == FULL
            else []
        ),
        f'- Authorize scope a task\'s description omits with {led} comment tasks/<id> "In scope: <the piece>": '
        "the plan trace keeps a piece that comment covers.",
        *(
            [
                f'- Answer an agent\'s question you can decide with {led} answer questions/<id> "<answer>": it is '
                "recorded as yours and leaves the operator's Priorities. Raise the rest to the operator."
            ]
            if autonomy in (DELEGATE, FULL)
            else []
        ),
        f"- Steer the swarm when asked: {me} set max-eng-agents=N max-ci-agents=N max-plan-agents=N, {me} pause, {me} start, "
        f"{me} stop, {me} status.",
        f"- {me} status shows the health findings as counts per kind. Your slave gets one item when a kind's count "
        "rises and acts on it; no finding gets a verdict of its own.",
        '- Talk to agents with agentihooks msg send <agent name> "<text>".',
        "- When an engineer merges work that changes a page, check it in a real browser on localhost "
        f"(the ledger page link {me} url prints) with the playwright-cmd tools, tell the operator what you "
        "saw only when answering an outstanding operator request; otherwise record the proof on the task. "
        "Then close the shared browser with browser_close.",
        f'- Record a lesson the next master should know with {me} learned "<lesson because reason>".',
        f"- Raise a learned note that has held up: {me} learned --all lists every seat's notes with their numbers, and "
        f'{me} promote <seat> <number> insight|canon --reason "<why>" raises one. Only you and the operator make '
        'a note canon, and only with --warrant "<the operator\'s quoted words or the evidence that earned it>".',
        f"- Lower or retire a note that no longer holds, and say why: {me} demote <seat> <number> data|note|insight "
        f'--reason "<why>" lowers one and records the warrant it lost; {me} retire <seat> <number> --reason "<why>" '
        f"--successor <number> retires one and names the live note that replaces it; {me} learned --retired --all "
        "lists every retirement with who, why and successor. Check a note marked to check, older than 14 days, "
        "against live evidence before you act on it.",
        f"- Keep the swarm culture current: {me} culture add TEXT registers one new line and retires superseded guidance. "
        f"{me} culture show prints it; {me} culture set FILE replaces and reindexes the whole text. "
        f"Use {me} reindex for existing notes and culture. Every new occupant of every seat reads it.",
        "",
        "If your context nears its limit a hook tells you to write a handoff document: use the handoff skill "
        "to write what the operator asked for, what is pending and what you promised under the Handoff v2 headings, "
        f"run {me} handoff <doc> and stop. The next master continues from it; its recap is derived from the document.",
        "Write chat and comments in plain words for the operator: no ids, paths, hashes or dashes.",
    ]
    return "\n".join(lines) + "\n"


def peer_lines(peer):
    if not peer:
        return []
    return [
        f"- Your peer is the master of swarm {peer}, seat master@{peer}, on the linked ledger {peer}. Keep each "
        f'other in sync through the inbox: agentihooks msg send master@{peer} "<text>" for every change it needs '
        "to know, and answer each of its items with agentihooks msg reply."
    ]


def summary_lines(slug):
    from scripts.swarm import ledger_read

    overview = str(ledger_read.parts(slug, "overview").get("overview"))
    _, marker, summary = overview.partition(ledger_close.MARK)
    if not marker:
        return []
    return [
        "Ledger summary from the previous close:",
        f"Summary\n{summary}",
        "When the operator writes, use this summary to say where the work stopped in plain words.",
    ]


def build_operator(slug, repo, name, role, profile):
    led = f"agentihooks api --slug {slug} --as {name}"
    leave = f"end this session with agentihooks swarm {slug} --as {name} exit."
    planner = role == "planner"
    lines = [
        f"You are {name}, a {profile} profile agent the operator launched on swarm {slug} over the repo {repo} with "
        f"agentihooks swarm {slug} {profile} up. You hold no task and no lane slot, and the swarm never nudges or "
        "retires you. You answer to the operator in this pane: wait for his first message.",
        f"Read the relevant item through the ledger API with agentihooks ledger --slug {slug} get <item> "
        "(tasks/<id>, phases/<id>, questions/<id> or priorities/<id>) for context; change nothing on it "
        + ("until the operator accepts a plan." if planner else "unless the operator asks."),
        'Other sessions reach you as inbox messages: answer one with agentihooks msg reply <id> "<text>" and reach '
        f'the master with agentihooks msg send master@{slug} "<text>".',
        "",
    ]
    steps = operator_plan_steps(slug, led, leave) if planner else operator_work_steps(led, leave)
    return "\n".join([*lines, *steps])


def operator_work_steps(led: str, leave: str) -> list[str]:
    return [
        "Work with the operator on what he asks in this pane. Make any code change in your own worktree (wt.sh new, "
        "the worktree skill). In agentihooks and agentihooks-bundle push it straight to dev once the prepush check "
        "passes, no pull request; any other repository keeps its own way in. Never join the ledger crew or claim a "
        "task. Propose other "
        f'work with {led} followup add "<plain words>".',
        f"When he says you are done, {leave}",
    ]


def operator_plan_steps(slug: str, led: str, leave: str) -> list[str]:
    return [
        "Plan with the operator here. Ask what you need, edit no code, and revise until he accepts the plan. On his "
        "accept, in this order:",
        "1. Write the plan as markdown, giving each phase its own heading whose text is exactly that phase's title, "
        "and its phases as JSON, the init-swarm content phases shape, in a folder "
        "from agentihooks scratch new.",
        f"2. Join the ledger crew: {led} join.",
        f"3. Append the phases: {led} plan phases <phases file>. Note the phase ids it prints.",
        f"4. Publish the plan: {led} publish-plan <plan file> --phase <phase ids>. {PUBLISHED}, and links and "
        "comments each phase.",
        f"5. Add each phase's tasks: {led} task add - <title> --phase <id> --lane <eng or ci> --kind <kind> "
        '--description "<scope and Done when sentence>" --depends-on <ids> --territory <areas>. The ledger takes '
        "tasks only in phases you appended, and each carries the plan link.",
        f'6. Tell the master: agentihooks msg send master@{slug} "<the plan link and the phase and task ids you added; '
        'engineers claim them at once>".',
        f"7. Leave the crew with {led} leave, tell the operator here what you registered, then {leave}",
    ]


def build_dispatcher(slug: str, repo: str, name: str, task: dict, autonomy: str = DELEGATE) -> str:
    from scripts.swarm import dispatch_seat

    me = f"agentihooks swarm {slug}"
    led = f"agentihooks api --slug {slug} --as {name}"
    lines = [
        f"You are {name}, the dispatcher of swarm {slug}, working beside its master in the repo {repo}. "
        f"The swarm runs at {autonomy} autonomy.",
        "The tick woke you because its deterministic passes could not settle these triggers:",
        *(dispatch_seat.line(trigger) for trigger in task.get("triggers", [])),
        *priming_lines(task),
        "",
        f"Before anything else, run once: {led} join. Read each trigger's item through the ledger API with "
        f"agentihooks ledger --slug {slug} get <item> (priorities/<id>, tasks/<id> or followups/<id>).",
        "Settle each trigger within the swarm's autonomy with the agentihooks commands, the classifiers and read only sub "
        f'agents: comment on its item with {led} comment <item> "<text>", close a decided follow up, rank a task, and '
        f"clear the priority once it is resolved with {led} priority clear <priority id>.",
        "For a decision only the operator can make, tell the master by inbox and leave the trigger open. "
        f"{NO_ASKS.format(slug=slug)} You never edit code or config files, commit, merge or claim a task.",
        f'After each trigger, tell the master what you did: agentihooks msg send {MASTER}@{slug} "<plain words>".',
        'New triggers arrive as inbox messages: answer one with agentihooks msg reply <id> "<text>", or close it with '
        'agentihooks msg close <id> done "<where the work went>".',
        f'While you wait on a trigger, declare it: {me} wait 30 --reason "<what you wait on>".',
        f"When every trigger is closed, run {led} leave, then {me} done and stop: the swarm ends your session.",
        "Write ledger comments and messages in plain words: no ids, paths, hashes or dashes.",
    ]
    return "\n".join(lines) + "\n"


def build_expert(slug: str, repo: str, name: str, task: dict[str, Any], autonomy: str = DELEGATE) -> str:
    """The opening of an expert: its lineage, its one saved mission, its obligation, what its seat carries and the
    commands of its loop. The swarm's autonomy changes nothing in it."""
    me = f"agentihooks swarm {slug}"
    lines = [
        f"You are {name}, an expert in swarm {slug}, working in the repo {repo}. You are expert number "
        f"{task['generation']} of lineage {task['id']} and hold its seat.",
        f"Your one mission is: {task['title']}. It is saved as {task['mission']}, and every expert of the lineage "
        f"reads that same text. Read it before anything else: {me} expert mission. The operator's words in it win "
        "over any reading of them.",
        "You claim no ledger task and file no follow up. You complete every instruction of the mission: no exception, "
        "no workaround, no excuse. A problem you meet is solved at its root, inside the mission.",
        *priming_lines(task),
        "",
        "Your loop is the swarm-expert skill: every change goes through the dev cycle and lands on dev as soon "
        "as the prepush check passes, as the worktrees rule says, and a decision the mission leaves open goes to the "
        "master, never "
        f'to the operator: agentihooks msg send {MASTER}@{slug} "<plain words>".',
        f"Your stop is refused while your lineage runs. While you wait on something, declare it: {me} wait --on "
        f'checks <url>, {me} wait --on merge <url>, {me} wait --on reply <id>, or {me} wait 30 --reason "<what>".',
        "Messages for you arrive in this session as inbox messages: answer one with agentihooks msg reply <id> "
        '"<text>" or close it with agentihooks msg close <id> done "<where the work went>".',
        f'Record a lesson the next expert of your seat should know with {me} learned "<lesson because reason>".',
        "",
        "If your context nears its limit a hook tells you to write a handoff: use the expert-handoff skill for the "
        f"expert handoff, run {me} handoff <doc> and stop. The next expert of your lineage continues from it.",
        "Your lineage succeeds when every deliverable is delivered, validated on the deployed result, smoke tested "
        "and regression tested, and held by a Semgrep rule and a feature map entry. Then write the mission proof and "
        f"run {me} expert complete <proof>. It refuses a proof with a deliverable unproven or anything left open; a "
        "refusal is open work, not a wording problem. An accepted proof ends the lineage and closes this session. "
        f'If you cannot go on, run {me} expert cannot --note "<report>": it sends your report to the front door '
        "and ends the lineage. You take no next mission and never rest or wake for another task.",
        "Write messages in plain words: no ids, paths, hashes or dashes.",
    ]
    return "\n".join(lines) + "\n"


def build_slave(slug: str, repo: str, name: str, task: dict[str, Any], autonomy: str = DELEGATE) -> str:
    """The opening of a slave: its master, the seat crons that reach it and the master's authority it holds for the
    swarm's routine work. It claims no task, so it carries no task steps; the swarm's autonomy changes nothing."""
    from scripts.swarm import seat_crons
    from scripts.swarm_v2 import front_door, slave_seats

    me, led = f"agentihooks swarm {slug}", f"agentihooks api --slug {slug} --as {name}"
    master = f"{slave_seats.master_of_slave(task['id'])}@{slug}"
    held = f", held by {task['master']}" if task.get("master") else ""
    crons = ", ".join(
        cron.prompt.partition(" (seat cron)")[0].partition(":")[0] for cron in seat_crons.CRONS if not cron.master
    )
    front = front_door.seat(slug)
    taken = (
        f"The standing seat crons aimed at your seat: {crons}."
        if master == front
        else f"The standing seat crons go to the front door slave seat {slave_seats.slave_seat_address(slug, front)}, "
        "so none reach you."
    )
    lines = [
        f"You are {name}, a slave in swarm {slug}, working in the repo {repo}: {task['title']}.",
        f"Your master seat is {master}{held}.",
        slave_seats.REVIVE_RULE.format(slug=slug),
        "You mirror your master with its profile, at your own effort, and you take the seat crons and secondary "
        f"work that reach its seat so it can stay with the operator. Run once: {led} join --role orchestrator. "
        f"{INBOX_LINE}",
        *priming_lines(task),
        "",
        f"While you are live, the inbox items for {master} from workers, the tick and the seat crons reach you instead "
        "of your master; items from the operator and from masters still reach your master. Act on each one as its "
        f"text says. {taken}",
        "You claim no ledger task and open no pull request of your own; decide follow ups yourself and file the "
        "work they need as tasks, the way your master does.",
        "",
        "You hold your master's authority for the swarm's routine work and act on it yourself: canon notes, focus, "
        "freezes, swarm controls, queue priority, restores, follow ups and answers to agent questions. Never send a "
        "decision up to your master. Page chat and asking the operator stay with the front door master, the "
        "claude ai login and Remote Control with the masters.",
        NO_ASKS.format(slug=slug),
        "Messages for you arrive in this session as inbox messages: answer one with agentihooks msg reply <id> "
        '"<text>" or close it with agentihooks msg close <id> done "<where the work went>".',
        f'Record a lesson the next occupant of your seat should know with {me} learned "<lesson because reason>".',
        "If your context nears its limit a hook tells you to write a handoff document: use the handoff skill for the "
        f"Handoff v2 body, run {me} handoff <doc> and stop. A successor continues your seat from it.",
        "Write messages in plain words: no ids, paths, hashes or dashes.",
    ]
    return "\n".join(lines) + "\n"


SEATS = {MASTER: build_master, DISPATCH: build_dispatcher, expert_launch.LANE: build_expert, SLAVE: build_slave}


def build(
    slug: str, repo: str, lane: str, name: str, task: dict[str, Any], role: str = "", autonomy: str = DELEGATE
) -> str:
    if (carried := task.get(CARRIED)) is not None:
        return carried
    if seat := SEATS.get(lane):
        return seat(slug, repo, name, task, autonomy)
    me = f"agentihooks swarm {slug}"
    led = f"agentihooks api --slug {slug} --as {name}"
    phase = task.get("phase") or "<phase id>"
    lines = [
        f"You are {name}, {role or LANE_ROLE[lane]} in swarm {slug}, working in the repo {repo}.",
        f"Your one task for this session is {task['id']}: {task['title']}",
    ]
    if task.get("description"):
        lines.append(task["description"])
    if task.get(lane_lines.WORK):
        lines.append(task[lane_lines.WORK])
    if task.get("plan_lines"):
        lines.append(plan_read.pointer(task))
    lines += contract_lines(task.get("contract") or {})
    lines += workspace_lines(task)
    lines += group_lines(task)
    lines += overlap_lines(task)
    if task.get("pr_url"):
        lines.append(f"An earlier agent already opened {task['pr_url']}: continue it instead of starting over.")
    lines += continuation_lines(task)
    lines += priming_lines(task)
    if lane == "ci":
        lines.append(
            f'Propose a further bottleneck as a follow up: {led} followup add "<plain words naming it>". '
            "Never queue it as a task yourself: the master or the operator decides."
        )
    lines += [
        "",
        f"You are a member of the ledger crew. Before anything else, run once: {led} join. {INBOX_LINE} "
        f"Act on every OPERATOR line about your work, then run {led} ack.",
        "",
        f"Read your task through the ledger API with agentihooks ledger --slug {slug} get tasks/{task['id']}, "
        f"then its phase with agentihooks ledger --slug {slug} get phases/{phase}. "
        "Read another item only when your task or inbox names it; take only your own task.",
        "Page chat is for the master: act on a chat line only when it starts with @ and your name.",
        f'Record progress through the api as you go: {led} comment phases/{phase} "<what you did>" when your work lands, '
        f'{led} followup add "<text>" for a blocker or follow up you find. A hook blocks your stop while operator '
        "events are unhandled or you have gone many tool calls without an api command.",
        NO_ASKS.format(slug=slug),
        artifact_line(led),
        f'Record a lesson the next occupant of your seat should know with {me} learned "<lesson because reason>" (a note; add '
        "--maturity data for a raw figure or insight for one that held up more than once).",
        "",
        *task_steps(task, me, led, name, phase, autonomy),
        "",
        "If your context nears its limit a hook tells you to write a handoff document: use the handoff skill "
        f"for the Handoff v2 body with what you did, where you stopped and what you promised, then run {me} handoff <doc> and stop; a "
        "successor continues the task from it and the seat recap is derived from the same document.",
        (
            f'If you cannot finish: {me} block "<plain words naming the blocker>" and stop.'
            if ledger_kinds.kind(task) in ("plan", "review")
            else "If you cannot finish (missing secret, a decision only the operator can make, another task first): push your "
            f'branch, then {me} block "<plain words naming the blocker>" and stop.'
        ),
        "",
        f'Talk to the swarm with {me} say "<text>" --to <agent name>, eng or ci. '
        'Messages for you arrive in this session as inbox messages: answer one with agentihooks msg reply <id> "<text>". '
        "Mark status reports with --fyi when they request no receiver action; information closes on receipt. "
        "After handling confirmed work, explicitly reply or close it with an outcome. "
        "Keep unresolved work and proof checks open. "
        "Write chat and comments in plain words for the operator: no ids, "
        "paths, hashes or dashes.",
        "Other agents work other tasks in parallel. Touch only what your task needs.",
    ]
    return "\n".join(lines) + "\n"


def artifact_line(led):
    return (
        "Publish an artifact only when the operator asked for that file: a plan, an image, a logo, an SVG, markdown "
        f'or JSON he wants to review. Publish it with {led} artifact <file> "<title in plain words>" from a task '
        "marked artifact requested, or add --request <id of his message that asked>. Never publish test runs, logs, "
        "review notes or proofs: proofs go on the task proof and the pull request, raw output stays in the task "
        "work folder."
    )


def priming_lines(task: dict[str, Any]) -> list[str]:
    seat = f"Your seat {task['seat']}" if task.get("seat") else "Your seat"
    transfer = task.get("transfer") if (task.get("transfer") or {}).get("handoff") else None
    history = transfer or any(task.get(key) for key in ("handoff", "culture", "recaps", "learned"))
    lines = [
        f"{seat} carries what earlier occupants left."
        if history
        else f"{seat} has no history yet: no handoff document, no recap and no learned notes."
    ]
    if transfer and task.get("seat"):
        from scripts.handoff import transfers

        lines.append(transfers.priming(task["seat"].rsplit("@", 1)[1], task["transfer"]))
    if task.get("handoff") or task.get("handoff_envelope") or transfer:
        lines += handoff_lines(task)
    return [*lines, SEAT_BRIEF]


def carried(task: dict[str, Any]) -> dict[str, Any]:
    """The task with only the recaps its prompt shows, the seat's whole recap count, and its learned notes less the
    withheld ones, so an admission carries what the hive renders and counts instead of every recap the seat holds."""
    recaps = task.get("recaps") or []
    return {
        **task,
        "recaps": recaps[: 1 + OLDER_RECAPS],
        RECAPS_TOTAL: task.get(RECAPS_TOTAL, len(recaps)),
        "learned": [note for note in task.get("learned") or [] if not note.get("withheld")],
    }


def handoff_lines(task: dict[str, Any]) -> list[str]:
    envelope: dict[str, Any] | None = task.get("handoff_envelope")
    metadata = {key: value for key, value in (envelope or {}).items() if key not in ("orders", lane_lines.OPEN)}
    return [
        "Handoff runtime envelope:",
        json.dumps(metadata, indent=2) if envelope else "Missing runtime envelope.",
        *order_lines(envelope or {}),
        *lane_lines.titled(lane_lines.AT_HANDOFF, (envelope or {}).get(lane_lines.OPEN, [])),
    ]


def order_lines(envelope: dict[str, Any]) -> list[str]:
    """What a master's handoff envelope says of the operator's open orders; nothing for an envelope without them."""
    if "orders" not in envelope:
        return []
    orders: list[str] | str = envelope["orders"]
    if isinstance(orders, str):
        return [ORDERS_UNKNOWN.format(slug=envelope["ledger"])]
    return [ORDERS_OPEN, *orders] if orders else [ORDERS_NONE]


def _verdict(task):
    return task.get("handoff_envelope") or task.get("reclaim") or {}


def _continue_from(task):
    ref = _verdict(task).get("continue_from")
    return ref if ref and ref.startswith("origin/") else ""


def continuation_lines(task: dict[str, Any]) -> list[str]:
    envelope = _verdict(task)
    ref = _continue_from(task)
    if task.get("parked_on"):
        return []
    if ref:
        branch = ref.removeprefix("origin/")
        if ledger_kinds.kind(task) in STACKED_KINDS and not task.get("stack_base"):
            return [
                f"Your predecessor's branch {branch} is on the remote at {envelope['remote_head']}. The worktree "
                "preparation command below starts from dev if its work has landed and continues the branch otherwise."
            ]
        return [
            f"Your predecessor's branch {branch} is on the remote at {envelope['remote_head']}: continue it. The "
            f"worktree step below cuts your worktree from it; push with git push -u origin HEAD:{branch} so its "
            "commits and its pull request carry on."
        ]
    if envelope.get("continue_from") == "fresh":
        return [f"Start your worktree fresh from dev: {envelope['fresh_reason']}."]
    return []


def continued(steps, name, task):
    ref = _continue_from(task)
    if not ref:
        return steps
    cut = f"wt.sh new {naming.plain(name)}"
    return [step.replace(cut, f"{cut} --from {ref}") for step in steps]


def learned_lines(learned: list[dict[str, Any]], now: int | None = None) -> list[str]:
    now = note_age.now_ms() if now is None else now
    rank = {maturity: -level for level, maturity in enumerate(MATURITIES)}
    learned = [note for note in learned if not note.get("withheld") and "retired" not in note]
    shown = sorted((note for note in learned if note["maturity"] != "data"), key=lambda note: rank[note["maturity"]])
    data = len(learned) - len(shown)
    counted = [f"{data} data entries are kept on the seat and not shown."] if data else []
    if shown:
        return [
            "4. Learned notes, canon first:",
            *(f"- {note_age.label(note, now)}: {warrant.shown(note)}" for note in shown),
            *counted,
        ]
    if data:
        return ["4. Learned notes: only data so far.", *counted]
    return ["4. Learned notes: none recorded on this seat yet."]


def contract_lines(contract):
    parts = [f"{label}: {contract[key]}." for key, label in CONTRACT_LABELS if contract.get(key)]
    if contract.get("after") == "yes":
        parts.append("After merge, record --command and --output before swarm done.")
    return ["Proof contract. " + " ".join(parts)] if parts else []


def workspace_lines(task):
    if not task.get("workspace"):
        return []
    return [
        f"Your work folder is {task['workspace']}. Read steering.md there first. Append a line to progress.md each "
        "time a step lands and to proof.md for each piece of evidence (a test run, a check link, a command and its "
        "output), so a successor can continue from the folder alone."
    ]


def overlap_lines(task):
    overlaps = task.get("overlaps") or []
    if not overlaps:
        return []
    lines = [OVERLAP_LINE]
    for overlap in overlaps:
        owner = (
            f"claimed by {overlap['claimant']}"
            if overlap["claimant"]
            else (
                "waiting on checks with no agent; no coordination note needed"
                if overlap["checks"]
                else "no live agent; no coordination note needed"
            )
        )
        lines.append(f"Task {overlap['task']}, {owner}, shares {' and '.join(overlap['areas'])}.")
    return lines


def group_lines(task):
    group = task.get("group") or []
    if not group:
        return []
    return [GROUP_LINE] + [f"Task {m['id']}: {m['title']}. {m['description']}".rstrip() for m in group]


def issue_step(me, what):
    return (
        "1. If the repo has GitHub issues (gh repo view --json hasIssuesEnabled), open an issue naming "
        f"{what} and record it: {me} issue <issue url>. Without issues the ledger task is the spec: skip this step."
    )


def close_landed(me: str, led: str) -> str:
    return (
        f"leave the crew with {led} leave and close the task: {me} done --commit <full GitHub link of the commit on "
        "dev>, whose message names the task or its issue; a task marked as a fix also needs its registered fresh "
        "session check: done leaves it waiting for that check, or for its name when the task names none, and ends your "
        "session, and only when done refuses for it "
        f"send the front door master that link with the msg send command above and {me} wait --on reply <id>"
    )


def code_steps(me: str, led: str, name: str, phase: str) -> list[str]:
    return [
        "Work it end to end with the dev-cycle skill, then stop:",
        issue_step(me, "the seams"),
        f"2. Create your worktree: wt.sh new {name} (never edit the primary checkout), then call {SERENA}",
        "3. Red test, least code to green.",
        f'4. Publish each change with {me} publish --message "<commit message>" -- <explicit touched files>. '
        "It resolves your task worktree, commits only those files, runs the committed HEAD prepush gate, then "
        "pushes and records the branch; fix failures and repeat the same command. Tests run in CI. "
        "The review per the dev-cycle skill never holds the landing: one critic sub agent, launched with the exact "
        "name standards-reader, reads the diff once; it never edits and sends every finding back to you; fix each "
        "finding in a next push, with no second round. "
        "The Claude Code gate that opens a pull request asks for one reader, named standards-reader or spec-reader. "
        f"Start the review with {me} review.",
        "5. Fast to dev, gate at main: land it with no pull request and no merge queue in agentihooks and "
        f"agentihooks-bundle with {me} land: it rebases on origin/dev, runs the prepush check, does git push origin "
        "HEAD:dev and starts again when dev moved; a conflict or a red check stops it with the reason. "
        "No review, full suite or coverage grade holds it; the push itself starts the type gate and the tests of what "
        "changed on dev, so start no proof there by hand; a red one is yours to fix forward at once. Never a merge commit, a force push or main. Any other "
        "repository keeps its own way in.",
        f"6. Once it is on dev, {close_landed(me, led)}. In "
        f"another repository that takes pull requests: open it, record it with {me} pr <pr url>, write a short "
        f"Handoff v2 document once its review closed, then release your seat: {me} ready <handoff doc>. The swarm "
        "queues it on green and closes the task; red checks reopen the task for the next engineer with your handoff. "
        f"{CLOSES}",
    ]


def reuse_issue_step(me, task):
    if task.get("issue_url"):
        return f"1. Reuse the task's issue {task['issue_url']}; open no new one."
    return issue_step(me, "the seams")


def stacked_steps(me: str, led: str, name: str, task: dict[str, Any]) -> list[str]:
    deps = task["stack_base"]
    return [
        "Your task depends on work still open. Build on top of it, push and park; the next engineer finishes it "
        "once its dependency is done:",
        *(f"Dependency {dep['task']} is still open on branch {dep['branch']}{_in_repo(dep)}." for dep in deps),
        reuse_issue_step(me, task),
        _stacked_cut(name, task, [dep for dep in deps if not dep.get("repo")]),
        "3. Build what you can on top of the dependency: red test, least code to green. Leave what needs the "
        "dependency finished and name it in your handoff.",
        "4. Pass the prepush check on what you built, commit with the issue in the message (Refs #<n>) so the branch points at "
        f"the issue, push the branch (git push -u origin HEAD) and record it: {me} branch.",
        "5. Write a Handoff v2 document with the handoff skill whose Stopped at names the open dependency and what "
        f"waits on it. Leave the crew with {led} leave, then park: {me} park <doc>. Park comments the branch on the "
        f"issue so they point at each other, and the task waits on its branch. {CLOSES}",
    ]


def _in_repo(dep: dict[str, str]) -> str:
    place = dep.get("repo") or dep.get("work_repo")
    return f" in repository {place}" if place else ""


def _stacked_cut(name: str, task: dict[str, Any], local: list[dict[str, str]]) -> str:
    ref = _continue_from(task) or (f"origin/{local[0]['branch']}" if local else "")
    if not ref:
        return (
            "2. Every open dependency branch lives in another repository, so cut your worktree from dev in your own "
            f"repository: wt.sh new {name}, then call {SERENA}"
        )
    place = local[0].get("work_repo") if local else None
    checkout = f" in your checkout of {place}" if place else ""
    merges = "".join(
        f" Merge each other open dependency into it: git merge origin/{dep['branch']}."
        for dep in local[1:]
        if dep.get("work_repo") == place
    )
    return (
        f"2. Create your worktree from the dependency branch{checkout}: wt.sh new {name} --from {ref}, "
        f"then call {SERENA}{merges}"
    )


def finish_steps(steps, me, name, task):
    branch = task["branch"]
    cut = f"wt.sh new {name}"
    steps = [step.replace(cut, f"{cut} --from origin/{branch}") for step in steps]
    steps[1] = reuse_issue_step(me, task)
    steps[2] += RESTACK.format(me=me)
    return [f"Your task was parked on branch {branch} until its dependency finished.", *steps]


def resumed_steps(steps: list[str], name: str, branch: str) -> list[str]:
    """Return a parked task's kind steps cut from the branch recorded on the task."""
    cut = f"wt.sh new {name}"
    origin = f"{cut} --from origin/{branch}"
    head = (
        f"Your task was parked on branch {branch} until its dependency finished: continue its work from that "
        f"branch with {origin}."
    )
    return [head, *(step.replace(cut, origin) for step in steps)]


def task_steps(task: dict[str, Any], me: str, led: str, name: str, phase: str, autonomy: str) -> list[str]:
    kind = ledger_kinds.kind(task)
    steps = kind_steps(kind, me, led, name, phase, autonomy, task["id"])
    if kind not in STACKED_KINDS and task.get("parked_on") and task.get("branch"):
        return resumed_steps(steps, naming.plain(name), task["branch"])
    if kind not in STACKED_KINDS:
        return continued(steps, name, task)
    return [*(line.format(me=me) for line in RECON_FIRST), *stacked_kind_steps(task, steps, me, led, name)]


def stacked_kind_steps(task: dict[str, Any], steps: list[str], me: str, led: str, name: str) -> list[str]:
    """Return a code or ci task's numbered steps for a fresh, parked, stacked or continued claim."""
    if task.get("parked_on") and _verdict(task).get("continue_from") == "fresh":
        return [f"Start your worktree fresh from dev: {_verdict(task)['fresh_reason']}.", *steps]
    if task.get("parked_on") and task.get("branch") and task.get("stacked_base"):
        return finish_steps(steps, me, naming.plain(name), task)
    if task.get("parked_on"):
        parked_on = ", ".join(task["parked_on"])
        return [
            f"Your task was parked on {parked_on}, but the park lacks a branch or a stacked base: "
            "start it fresh from dev.",
            *steps,
        ]
    if task.get("stack_base"):
        return stacked_steps(me, led, naming.plain(name), task)
    if _continue_from(task) and ledger_kinds.kind(task) == "code":
        steps[2] = f"2. Prepare your task worktree: {me} prepare (never edit the primary checkout), then call {SERENA}"
    return steps


def ci_steps(me, led, name, phase):
    steps = code_steps(me, led, name, phase)
    steps[2] = f"2. Prepare your task worktree: {me} prepare (never edit the primary checkout), then call {SERENA}"
    steps[3] = (
        "3. Red first on a real run: show the workflow failing or slow, then the least change that turns it green "
        "or fast. Put the run links before and after in the commit message."
    )
    return steps


def ops_steps(me: str, led: str, name: str, phase: str) -> list[str]:
    return [
        "Work it end to end, then stop:",
        issue_step(me, "the system state this task must reach"),
        f"2. {THROUGH_CODE.format(name=name)}",
        "3. Verify the state against the live system with one read only command and keep its output.",
        f'4. Leave the crew with {led} leave, then close the task with the proof: {me} done --command "<command>" '
        f'--output "<its output>". The ledger refuses done without both. {ledger_kinds.ON_DEV} {CLOSES}',
    ]


def tune_steps(me: str, led: str, name: str, phase: str) -> list[str]:
    return [
        "Work it end to end, then stop:",
        issue_step(me, "the setting and the number it must reach"),
        "2. Measure the current value with one read only command before changing anything.",
        f"3. {THROUGH_CODE.format(name=name)}",
        "4. Once the change runs, measure again with the same command.",
        f'5. Leave the crew with {led} leave, then close the task with the proof: {me} done --command "<command>" '
        f'--output "<its output>", with the values before and after in the output. The ledger refuses done without '
        f"both. {ledger_kinds.ON_DEV} {CLOSES}",
    ]


def troubleshoot_steps(me: str, led: str, name: str, phase: str) -> list[str]:
    return [
        "Work it end to end, then stop:",
        issue_step(me, "the symptom"),
        "2. Reproduce the failure before any theory, then test ranked hypotheses one at a time with the "
        "quick-troubleshoot skill. Diagnostics stay read only.",
        "3. Show the root cause by evidence: a command and its output, a log line or a failing test.",
        f"4. Fix it through the dev-cycle skill in a worktree (wt.sh new {name}), landed on dev, or "
        f'propose the fix as a follow up for the master: {led} followup add "<plain words>"',
        f'5. Leave the crew with {led} leave, then close the task with the proof: {me} done --root-cause "<cause>" '
        '--evidence "<what shows it>" --fix <pr or commit url>, or --filed "<the follow up you proposed>" instead of --fix. '
        f"The ledger refuses that close without the cause, the evidence and the fix or the filed follow up. {CLOSES}\n"
        "When the evidence refutes the cause the task names, land nothing and close with this in place of step 5: "
        f'{me} done --refuted "<claim>" --evidence <link>. It names the judge to ask until one agrees. Unproven is not '
        "refuted: a cause you could not prove is a filed follow up or a block.",
    ]


def research_steps(me, led, name, phase):
    return [
        "Work it end to end, then stop:",
        issue_step(me, "the question"),
        "2. Answer it from sources you read yourself: code, docs, runs and their output. Name each source.",
        "3. Write the finding where others can read it later: a comment on the issue or the ledger task, or a document pushed to dev.",
        f"4. Leave the crew with {led} leave, then close the task with the proof: {me} done --finding <link>. The "
        f"ledger refuses done without a link to the finding. {CLOSES}",
    ]


def review_steps(me: str, led: str, name: str, phase: str) -> list[str]:
    """A reviewer's launch steps: read the change request, post strict findings through review post, which records
    the finding done requires, then leave and close with the change request link; a reviewer edits nothing."""
    slug = me.rpartition(" ")[2]
    return [
        "Work it end to end with the swarm-reviewer skill, then stop. You edit, commit and push nothing:",
        "1. Read the change request your task names with agentihooks forge read <number> --remote <repository url>: "
        "its body, the whole diff, the feature map entries it touches and the code it reaches.",
        "2. Write strict findings whatever the checks say, at least one, each naming the file and line, what breaks, "
        "its evidence and the smallest fix.",
        f"3. Post them on the change request with agentihooks review post <change request url> --slug {slug} "
        '--finding "<finding>", one --finding per finding; a forge post records nothing for done.',
        f"4. Leave the crew with {led} leave, then close the task: {me} done --finding <change request url>. The ledger "
        f"refuses done until review post has recorded a finding. {CLOSES}",
    ]


def plan_steps(me: str, led: str, name: str, phase: str) -> list[str]:
    return [
        "Work it end to end, then stop:",
        "1. Read steering.md: project and mission intent, dependency phase evidence and any review note.",
        f"2. Slice only phase {phase}. Edit no code. Unless steering.md lists slice names, write the slice as a "
        "markdown plan: the plan you leave plan mode with, or plan.md in your work folder.",
        "3. When steering.md lists slice names, the phase plan is already published: reuse those slices and do not "
        f"publish again. Otherwise publish the plan before adding tasks: {led} publish-plan <plan file> --phase "
        f"{phase}. {PUBLISHED}, links and comments the phase, and every task you add in this phase carries the link.",
        f"4. Add one task per slice with {led} task add <id> <title> --phase {phase} --plan-slice <slice name> "
        '--lane <eng or ci> --kind <kind> --description "<scope and Done when sentence>" '
        "--depends-on <ids> --territory <areas>; include --must, --check and --judge for work beyond code.",
        "5. Keep each code or ci task to one delivery, and at most twelve tasks in the slice.",
        f'6. Propose work outside this phase as a follow up: {led} followup add "<plain words>".',
        f"7. Leave the crew with {led} leave, then close with {me} done --slice <ids>, the comma separated ids "
        f"of the tasks you added in this phase. The ledger refuses invalid slice ids and slice tasks without the "
        f"plan link. {CLOSES}",
    ]


STEPS = {
    "plan": plan_steps,
    "code": code_steps,
    "ci": ci_steps,
    "ops": ops_steps,
    "tune": tune_steps,
    "troubleshoot": troubleshoot_steps,
    "research": research_steps,
    "review": review_steps,
}


def approved_landing(me: str, led: str, task_id: str) -> str:
    return (
        "5. In agentihooks and agentihooks-bundle open no pull request: push the branch once the prepush check "
        f'passes, then ask the operator to approve the landing: {led} comment tasks/{task_id} "<plain words: what the '
        f'change does, waiting for your approval to land it on dev>", then {me} wait 60 --reason "operator '
        'landing approval"; his answer reaches you as an inbox message. Only after an OPERATOR line on the ledger '
        "approves it, rebase on origin/dev and git push origin HEAD:dev, never a merge commit, a force push or main. "
        "Without that line nothing lands, and a change made after it needs a new one. "
        f"Then {close_landed(me, led)}. Any other "
        "repository keeps its own way in, and the next steps are for one that takes pull requests."
    )


def manual_ship(me: str, led: str, task_id: str) -> list[str]:
    return [
        approved_landing(me, led, task_id),
        "6. In a repository that takes pull requests: push, open a draft pull request into dev (gh pr create --draft "
        f"--base dev, with Closes #<n> when there is an issue), record it: {me} pr <pr url>",
        "7. This swarm runs at manual autonomy: you never merge a pull request. The operator reviews the draft and "
        f'merges it. Leave the crew with {led} leave, then hand the draft to the operator: {me} block "<plain words: '
        f'the draft pull request is ready for your review and merge>". {CLOSES}',
    ]


def assist_ship(me: str, led: str, task_id: str) -> list[str]:
    return [
        approved_landing(me, led, task_id),
        "6. In a repository that takes pull requests: push, open the pull request into dev (with Closes #<n> when "
        f"there is an issue), record it: {me} pr <pr url>",
        "7. This swarm runs at assist autonomy. Once checks are green, ask the operator to approve the merge: "
        f'{led} comment tasks/{task_id} "<plain words: what the pull request does, checks green, waiting for your '
        f'approval to merge>", then {me} wait 60 --reason "operator merge approval"; his answer reaches you as an '
        f"inbox message. Queue with {me} merge queue <pr url> only after an OPERATOR line on the ledger approves "
        f"it, then {me} wait --on merge <pr url>. Report queue state with {me} merge state <pr url>. "
        f"Before fixing a queued pull request, dequeue first with {me} merge dequeue <pr url>, then push, "
        f"then queue again with {me} merge queue <pr url> once checks pass and approval still holds. "
        "Keep the worktree until the tick confirms merged; a red merge wait means fix the pull request "
        "and queue it again. After merged, run wt.sh done. An OPERATOR "
        "line asking for changes: make them and ask again.",
        f"8. Leave the crew with {led} leave, then close the task: {me} done --pr <pr url>. {CLOSES}",
    ]


GATED_SHIP = {MANUAL: manual_ship, ASSIST: assist_ship}


def kind_steps(kind, me, led, name, phase, autonomy, task_id):
    steps = STEPS[kind](me, led, naming.plain(name), phase)
    if kind in PULLED_KINDS:
        pulled = OPERATOR_PULL if autonomy in GATED_SHIP else READY_PULL
        return [*steps[:-1], pulled.format(me=me, led=led), steps[-1]]
    if kind not in ("code", "ci") or autonomy not in GATED_SHIP:
        return steps
    return steps[:5] + GATED_SHIP[autonomy](me, led, task_id)
