"""Live check that the shipped page style keeps the role counts of the capacity panel close together on a phone and that
a status row names the class of its agent. No browser runs."""

from pathlib import Path

from scripts.feature_checks import panel_class_counts

STYLE = Path(__file__).resolve().parents[1] / "swarm_ledger" / "static" / "css" / "ledger.css"
PHONE, GAP = "@media (max-width: 767px) {\n", "row-gap: 4px"
PARTS = {".sw-capacity", ".sw-roles"}


def compact() -> bool:
    """Whether the panel and its roles both have the small gap on a phone and the status rows carry the agent class."""
    close: set[str] = set()
    for block in STYLE.read_text(encoding="utf-8").split(PHONE)[1:]:
        for line in block.partition("\n}")[0].splitlines():
            selectors, _, body = line.strip().partition(" {")
            if GAP in body:
                close.update(selectors.split(", "))
    return close >= PARTS and panel_class_counts.equal()
