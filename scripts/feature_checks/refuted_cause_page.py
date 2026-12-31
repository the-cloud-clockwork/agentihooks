"""Live check that the installed ledger page tells a refuted cause from an ordinary done task and names it as what its
repair waits on, the page's own functions played by node over tasks held in memory."""

from typing import Any

STANDINS = """const h = (tag, attrs, ...kids) => ({ attrs, kids: kids.flat().filter(Boolean) });
const none = () => null, doc = { phases: [] };
const [rankPick, lanePick, difficultyLabel, awaitingLabel, taskLink, itemActions, itemClass, holdMark, taskProof,
  commentsView] = Array(10).fill(none);
"""
PLAY = """
const cause = { id: "t1", title: "The cause", state: "done", proof: { refuted: "it does not happen" } };
const plain = { id: "t2", title: "Plain", state: "done", proof: {} };
const repair = { id: "t3", title: "The repair", state: "open", kind: "code", depends_on: ["t1"] };
const rows = [cause, plain, repair];
const words = (node) => [node.attrs.text, ...node.kids.flatMap(words)].filter(Boolean);
const meta = (node) => node.attrs.class === "task-meta" ? words(node) : node.kids.flatMap(meta);
const shown = (row) => meta(taskRow(row, rows));
console.log(JSON.stringify({ cause: shown(cause), plain: shown(plain), waits: taskBlockers(repair, rows) }));
"""
SHOWN: dict[str, Any] = {
    "cause": ["cause refuted"],
    "plain": ["done"],
    "waits": "Waiting on The cause, closed as refuted",
}


def told() -> bool:
    """Whether the row of a refuted cause and the wait of its repair both say so and a plain done task reads done."""
    from scripts.feature_checks import swarm_lane_row_pick as page

    render, state = ((page.MODULES / name).read_text(encoding="utf-8") for name in ("render.js", "state.js"))
    parts = [page.function_of(state, "taskBlockers"), page.function_of(render, "taskRow")]
    return page.played(STANDINS + "\n".join(parts) + PLAY) == SHOWN
