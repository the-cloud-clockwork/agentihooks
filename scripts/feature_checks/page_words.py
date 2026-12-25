"""Live check that no control of the loaded ledger page says its state a second time in words, read from its scripts."""

from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "swarm_ledger" / "static" / "js"
SAID = {
    "swarm.js": '.replaceChildren(on && doctor.state !== "running" ? doctor.state : "");',
    "render.js": "phaseState(item)),",
    "hives.js": "(hive.unread || hive.cap !== hive.max_agents) && `capped",
    "context.js": "card.receipt || undefined }",
}


def said_once() -> bool:
    """Whether the Doctor row, a phase row, a hive cap and a receipt each keep only what their control cannot show."""
    return all(said in (PAGE / name).read_text(encoding="utf-8") for name, said in SAID.items())
