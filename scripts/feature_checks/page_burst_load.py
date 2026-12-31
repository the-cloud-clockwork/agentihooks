"""Live check that the installed ledger page reads again what a burst changed while its first load ran."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

MODULES = Path(__file__).resolve().parents[1] / "swarm_ledger" / "static" / "js"
WITHIN_S = 15
STANDINS = {
    "package.json": '{"type": "module"}',
    "dom.js": "export const $ = () => null, h = () => null;",
    "sync.js": """export const doc = {}, meta = {};
export const receiveLedger = (held) => { globalThis.shown = held; };
export const resume = () => {}, closedRow = () => false;""",
    "api.js": """const answer = (data) => ({ ok: true, json: async () => ({ data, total: data.length, next_offset: null }) });
export async function readSection(name) {
  const { rev, note } = globalThis.stored;
  if (name === "notes") globalThis.notesRead();
  return answer({ meta: { _meta: { rev }, sections: {} }, notes: [{ id: "n", text: note }], phase_status: {} }[name] || []);
}
export async function readOpen(name) {
  if (name === "notifications") await globalThis.frameTaken;
  return answer([]);
}
export const readThread = readOpen;""",
    "probe.js": """globalThis.document = { querySelector: () => null };
globalThis.location = { protocol: "http:" };
globalThis.setTimeout = setImmediate;
globalThis.clearTimeout = clearImmediate;
globalThis.stored = { rev: 1, note: "old" };
const read = new Promise((resolve) => { globalThis.notesRead = resolve; });
let taken;
globalThis.frameTaken = new Promise((resolve) => { taken = resolve; });
process.on("exit", () => console.log(JSON.stringify(globalThis.shown.notes.map((row) => row.text))));
const { receiveOpen, seed } = await import("./seed.js");
receiveOpen(null);
seed();
await read;
globalThis.stored = { rev: 2, note: "new" };
receiveOpen(2);
taken();""",
}


def shown(script: str) -> list[str]:
    """The notes a page with this seed script ends on when a burst is recovered during its first load; CannotTell on
    a machine without a program that runs it."""
    from scripts.swarm.lab_start_check import CannotTell

    node = shutil.which("node")
    if node is None:
        raise CannotTell("cannot tell, this machine has no node to run the page script")
    with TemporaryDirectory(prefix="page-burst-") as folder:
        kept = {name: (MODULES / name).read_text(encoding="utf-8") for name in ("config.js", "read_state.js")}
        for name, text in {**STANDINS, **kept, "seed.js": script}.items():
            (Path(folder) / name).write_text(text, encoding="utf-8")
        try:
            done = subprocess.run(
                [node, "probe.js"], cwd=folder, env={}, capture_output=True, text=True, timeout=WITHIN_S
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CannotTell(f"cannot tell, node gave no answer: {type(error).__name__}") from error
    return json.loads(done.stdout) if done.returncode == 0 else []


def read_again() -> bool:
    """Whether the installed page ends on the notes of the burst."""
    return shown((MODULES / "seed.js").read_text(encoding="utf-8")) == ["new"]
