"""Live check that the shipped page style keeps the role counts of the capacity panel close together on a phone and that
a status row names the class of its agent. No browser runs."""

import re
from pathlib import Path

from scripts.feature_checks import panel_class_counts

STYLE = Path(__file__).resolve().parents[1] / "swarm_ledger" / "static" / "css" / "ledger.css"
PHONE = re.compile(r"^@media \(max-width: 767px\) \{\n(.*?)^\}", re.MULTILINE | re.DOTALL)
RULE = re.compile(r"^ +([^{}\n]+) \{([^{}]*)\}", re.MULTILINE)
WIDEST_PX = 4


def row_gap(selector: str) -> int | None:
    """The gap in pixels between the lines of a part of the page on a phone, None when the phone style sets none."""
    gap = None
    for block in PHONE.findall(STYLE.read_text(encoding="utf-8")):
        for selectors, body in RULE.findall(block):
            found = re.search(r"\brow-gap: (\d+)px", body)
            if found and selector in selectors.split(", "):
                gap = int(found[1])
    return gap


def compact() -> bool:
    """Whether the panel and its roles both have the small gap and the status rows carry the agent class."""
    gaps = [row_gap(selector) for selector in (".sw-capacity", ".sw-roles")]
    return all(gap is not None and gap <= WIDEST_PX for gap in gaps) and panel_class_counts.equal()
