from collections.abc import Mapping
from typing import Any

FIELDS = {"claude": "claude_model", "codex": "codex_model"}
DEFAULTS = {"claude": "opus", "codex": "gpt-6.1-sol"}
KEYS = {"claude-model": "claude_model", "codex-model": "codex_model"}
UNFIXED = ("", "auto")
MASTER_LANE = "master"
MASTER_DEFAULTS = {"claude": "fable"}


def model(config: Any, harness: str) -> str:
    return getattr(config, FIELDS[harness], DEFAULTS[harness])


def master(config: Any, harness: str) -> str:
    """A master's model: on Claude the master-model setting, Fable while it is automatic; on any other harness the
    swarm model for that harness."""
    if harness not in MASTER_DEFAULTS:
        return model(config, harness)
    chosen = getattr(config, "lanes", {}).get(MASTER_LANE, {}).get("model", "")
    return MASTER_DEFAULTS[harness] if chosen in UNFIXED else chosen


def refusal(changes: dict, catalog: dict) -> str:
    for harness, field in FIELDS.items():
        if field in changes and changes[field] not in [entry["model"] for entry in catalog.get(harness, [])]:
            return f"{field} must be a model listed in the {harness} catalog"
    return ""


def lane_models(lanes: Mapping[str, Mapping[str, str]], previous: Mapping[str, Mapping[str, str]]) -> dict[str, str]:
    """The lanes whose model the change sets to a new fixed value, each mapped to that model."""
    models = {lane: fields.get("model", "") for lane, fields in lanes.items()}
    return {
        lane: model
        for lane, model in models.items()
        if model not in UNFIXED and model != previous.get(lane, {}).get("model")
    }


def lane_refusal(models: Mapping[str, str], catalog: Mapping[str, list[dict[str, Any]]]) -> str:
    """Why the first lane model is refused, or empty: a master model the Claude catalog must list, any other lane model
    a harness catalog."""
    listed = {entry["model"] for entries in catalog.values() for entry in entries}
    masters = {entry["model"] for entry in catalog.get("claude", [])}
    for lane, model in models.items():
        if lane == MASTER_LANE and model not in masters:
            return f"{lane}-model must be auto or a model listed in the claude catalog, not {model}: masters run Claude"
        if model not in listed:
            return f"{lane}-model must be auto or a model listed in a harness catalog, not {model}"
    return ""
