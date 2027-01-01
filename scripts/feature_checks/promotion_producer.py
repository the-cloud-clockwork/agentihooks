"""Live check that exactly one producer posts the required gate at the gate to main, read from the checkout's delivery
file, promotion workflow and scripts."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def one() -> bool:
    """Whether the lab's gate flag or one file that posts the gate stands alone: two producers let a release through
    without the lab, and none leaves main waiting for a gate nobody posts."""
    from scripts import ci_wiring

    delivery = yaml.safe_load((ROOT / ci_wiring.DELIVERY).read_text(encoding="utf-8"))
    return len(ci_wiring.promotion_producers(ROOT, delivery.get("lab"))) == 1
