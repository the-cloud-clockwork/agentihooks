"""The settings of the numbered swarm lanes: three weights that add up to 100 and one optional intent line per lane."""

from collections.abc import Mapping
from typing import Any

LANES = (1, 2, 3)
DEFAULT_WEIGHTS = (60, 20, 20)
WEIGHTS = "lane-weights"
INTENTS = {f"lane-{lane}-intent": lane for lane in LANES}
KEYS = (WEIGHTS, *INTENTS)
FORM = f"{WEIGHTS}=60,20,20, {', '.join(INTENTS)}=<one line>"
REFUSED = "only the operator, a master or the slave of the front door sets the lane weights and intents"
BAD_WEIGHTS = "lane weights must be three whole numbers from 0 to 100 that add up to 100, with lane 1 above 0"
BAD_INTENT = "a lane intent is one line of text for lane 1, 2 or 3"


def refusal(weights: list[Any], intents: Mapping[Any, Any]) -> str:
    whole = len(weights) == len(LANES) and all(type(weight) is int and 0 <= weight <= 100 for weight in weights)
    if not whole or sum(weights) != 100 or weights[0] == 0:
        return BAD_WEIGHTS
    if any(lane not in LANES or text.splitlines() != [text] for lane, text in intents.items()):
        return BAD_INTENT
    return ""


def change(key: str, value: str, stored: Mapping[int, str], changes: Mapping[str, Any]) -> dict[str, Any]:
    """The config change one set pair asks for, over the intents earlier pairs of the same set left; an empty intent
    clears its lane."""
    if key == WEIGHTS:
        parts = [part.strip() for part in value.split(",")]
        return {"lane_weights": [int(part) if part.isascii() and part.isdigit() else part for part in parts]}
    asked: dict[int, str] = {**changes.get("lane_intents", stored), INTENTS[key]: value.strip()}
    return {"lane_intents": {lane: text for lane, text in asked.items() if text}}


def shown(weights: list[int]) -> str:
    return ",".join(map(str, weights))


def reading(key: str, weights: list[int], intents: Mapping[int, str]) -> str:
    return shown(weights) if key == WEIGHTS else intents.get(INTENTS[key]) or "unset"


def report(weights: list[int], intents: Mapping[int, str]) -> dict[str, Any]:
    return {"lane_weights": weights, "lane_intents": intents}


def intent_text(intents: Mapping[int, str]) -> str:
    return "".join(f"\nlane {lane} intent  {text}" for lane, text in sorted(intents.items()))
