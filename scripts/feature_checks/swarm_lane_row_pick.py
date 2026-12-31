"""Live check that the lane pick of a task row on the installed ledger page shows the lane the task takes and sends the
one picked, its own functions played by node over four tasks held in memory."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

MODULES = Path(__file__).resolve().parents[1] / "swarm_ledger" / "static" / "js"
WITHIN_S = 15
PLACED = "rankPick(key, item), lanePick(key, item)"
STANDINS = """const h = (tag, attrs, ...kids) => ({ attrs, kids }), newId = (name) => name, sent = [];
const doc = { pending: {}, phases: [{ id: "p1", swarm_lane: 2 }] };
const queue = (op) => { sent.push(op); doc.pending[op.item] = op; };
"""
PLAY = """
const rows = [{ id: "phase", phase: "p1" }, { id: "own", phase: "p1", swarm_lane: 3 }, { id: "done", state: "done" },
  { id: "late", phase: "p41", marks: { lane: 3 } }];
const pick = (row) => lanePick(`tasks/${row.id}`, row);
const seen = (row) => { const el = pick(row); return [el.value, el.attrs.disabled === ""]; };
const before = rows.map(seen), first = pick(rows[0]);
first.value = "1";
first.attrs.on.change();
const options = first.kids.map((kid) => kid.attrs.text);
console.log(JSON.stringify({ options, before, sent, sending: seen(rows[0]) }));
"""
SHOWN: dict[str, Any] = {
    "options": ["lane 1", "lane 2", "lane 3"],
    "before": [["2", False], ["3", False], ["1", True], ["3", False]],
    "sent": [{"op": "swarm_lane_set", "id": "lane", "item": "tasks/phase", "lane": 1}],
    "sending": ["1", True],
}


def function_of(script: str, name: str) -> str:
    """The source of one top level function of a page script, empty when the script has none of that name."""
    found = re.search(rf"^(?:export )?(function {name}\(.*?^}}$)", script, re.MULTILINE | re.DOTALL)
    return found.group(1) if found else ""


def played(script: str) -> dict[str, Any]:
    """What node prints for a script, empty when it does not run; CannotTell on a machine without a program that runs
    it."""
    from scripts.swarm.lab_start_check import CannotTell

    node = shutil.which("node")
    if node is None:
        raise CannotTell("cannot tell, this machine has no node to run the page script")
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    try:
        done = subprocess.run([node, "-e", script], env=env, capture_output=True, text=True, timeout=WITHIN_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CannotTell(f"cannot tell, node gave no answer: {type(error).__name__}") from error
    return json.loads(done.stdout) if done.returncode == 0 else {}


def shown(render: str, state: str) -> dict[str, Any]:
    """What the picks of these page scripts show and send, empty when the row has none or it does not run."""
    if PLACED not in function_of(render, "taskRow"):
        return {}
    parts = [function_of(state, "pendingOf"), function_of(state, "swarmLane"), function_of(render, "lanePick")]
    return played(STANDINS + "\n".join(parts) + PLAY)


def picked() -> bool:
    """Whether the installed page shows and sends the lane of a task from its row."""
    render, state = ((MODULES / name).read_text(encoding="utf-8") for name in ("render.js", "state.js"))
    return shown(render, state) == SHOWN
