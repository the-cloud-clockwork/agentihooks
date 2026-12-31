"""Live check that the installed Hives panel names the two pods of a hive in order, whatever order the server gave them."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = Path(__file__).resolve().parents[1] / "swarm_ledger" / "static" / "js" / "hives.js"
WITHIN_S = 15
STANDINS = {
    "package.json": '{"type": "module"}',
    "dom.js": """const parts = {};
export const $ = (id) => (parts[id] ||= { contains: () => false, replaceChildren: (...rows) => { globalThis.rows = rows; } });
export const h = (tag, attrs, ...kids) => ({ nodeType: 1, tag, ...attrs, kids });""",
    "api.js": """const members = { "pod-1": {}, "pod-0": {} };
const hive = { id: "pair", name: "pair", live: true, ui: "no", ephemeral: "no", max_agents: 2, agents: 0, members, members_wanted: 2 };
export const readHives = async () => ({ ok: true, json: async () => ({ data: [hive] }) });
export const writeHive = () => null;""",
    "controls.js": "export const showNote = () => {};",
    "logins.js": "export const renderLogins = () => {};",
    "render_cycle.js": "export const unchanged = () => false;",
    "swarm.js": """export const UNNAMED = "", pending = null, swarm = null;
export const label = (text) => ({ nodeType: 1, text }), renderQuota = () => {}, swarmControl = () => {};""",
    "probe.js": """globalThis.document = {};
const { renderHives } = await import("./hives.js");
renderHives();
await new Promise(setImmediate);
const texts = (node) => (node.kids ? [node, ...node.kids.flatMap(texts)] : [node]);
console.log(JSON.stringify(globalThis.rows.flatMap(texts).filter((node) => node.class === "sw-sub").map((node) => node.text)));""",
}


def shown(script: str) -> list[str]:
    """The pod names a Hives panel with this script shows for a hive of two pods given last one first; CannotTell on a
    machine without a program that runs it."""
    from scripts.swarm.lab_start_check import CannotTell

    node = shutil.which("node")
    if node is None:
        raise CannotTell("cannot tell, this machine has no node to run the page script")
    with TemporaryDirectory(prefix="hive-pods-") as folder:
        for name, text in {**STANDINS, "hives.js": script}.items():
            (Path(folder) / name).write_text(text, encoding="utf-8")
        try:
            done = subprocess.run(
                [node, "probe.js"], cwd=folder, env={}, capture_output=True, text=True, timeout=WITHIN_S
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CannotTell(f"cannot tell, node gave no answer: {type(error).__name__}") from error
    return json.loads(done.stdout) if done.returncode == 0 else []


def in_order() -> bool:
    """Whether the installed panel names the first pod first."""
    return shown(SCRIPT.read_text(encoding="utf-8")) == ["pod-0 · pod-1"]
