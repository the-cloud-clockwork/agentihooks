"""Live check that exactly one producer posts the required gate at the gate to main, read from the checkout's delivery
file, promotion workflow and scripts."""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def one() -> bool:
    """Whether the lab's gate flag or one file that posts the gate stands alone, as the wiring check demands: exactly
    one producer posts the gate of the promotion pull request into main. A checkout with no delivery file or an empty
    one has no lab producer."""
    from scripts import ci_wiring

    delivery = ROOT / ci_wiring.DELIVERY
    block: dict[str, Any] = (yaml.safe_load(delivery.read_text(encoding="utf-8")) or {}) if delivery.is_file() else {}
    return len(ci_wiring.promotion_producers(ROOT, block.get("lab"))) == 1
