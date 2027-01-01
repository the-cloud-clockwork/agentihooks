from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from hooks.classifier import ClassifierUnavailable, decide, definitions, runner
from hooks.classifier.settings import GATEWAY_ALONE
from scripts.swarm import default_models
from scripts.swarm.effort_range import DEFAULT as DEFAULT_RANGE
from scripts.swarm.effort_range import EFFORTS, clamp

PURPOSE = "model-pick"
QUESTION = "option"
AUTO = "auto"
BAND = "band"
SONNET = "sonnet"
SONNET_EFFORT = "high"
FRONTIER_EFFORT = "high"
CLAUDE_PREFIXES = ("claude", "opus", SONNET, "haiku", "fable")
CODEX_PREFIXES = ("gpt", "codex", "o1", "o3", "o4")
FOREIGN = {"claude": CODEX_PREFIXES, "codex": CLAUDE_PREFIXES}
KEYS = ("lower", "higher")
STEPS = ((SONNET, SONNET_EFFORT), ("", "medium"), ("", "high"))
STARTS = {"S": 0, "M": 1, "L": 2}
SHIFTS = {"urgent": 1, "high": 1, "low": -1}
LABELS = {SONNET: "Sonnet", "opus": "Opus", "gpt-6.1-sol": "Sol"}
EFFORT_WORDS = {"medium": "medium effort", "high": "high effort", "xhigh": "extra high effort"}
FITS = {
    SONNET: "a small change the task fully specifies, with no design choice left",
    "medium": "the task names what to change and how to check it",
    "high": "several seams, or a cause to find inside one component",
    "xhigh": "an unknown cause across several components, or a redesign of a core concept",
}


@dataclass(frozen=True)
class ModelPick:
    model: str
    effort: str
    source: str = "lane-default"
    confidence: float | None = None


def frontier(harness: str, default_model: str = "") -> ModelPick:
    from scripts.init_agent import MODEL_DEFAULTS

    return ModelPick(default_model or MODEL_DEFAULTS[harness], FRONTIER_EFFORT, "frontier")


def master(config: Any, harness: str) -> ModelPick:
    """The master launch model: the frontier pick on the master model the harness runs."""
    return frontier(harness, master_model(config, harness))


def master_model(config: Any, harness: str) -> str:
    """The master model when the harness runs it; a Claude master given another harness's model runs Fable."""
    fallback = default_models.MASTER_DEFAULTS.get(harness) or default_models.model(config, harness)
    return suited(harness, default_models.master(config, harness), fallback)


def on_master_model(lane: str, picked: ModelPick, harness: str, config: Any) -> ModelPick:
    """A Claude master launch on the master model whatever a saved launch carried; every other launch unchanged."""
    if lane != default_models.MASTER_LANE or harness not in default_models.MASTER_DEFAULTS:
        return picked
    return replace(picked, model=master_model(config, harness))


def band(harness: str, difficulty: str | None, rank: str | None) -> tuple[ModelPick, ...]:
    """The two neighbouring run options a task's size and rank allow, cheapest first; Codex has no Sonnet step."""
    from scripts.init_agent import MODEL_DEFAULTS

    start = min(max(STARTS.get(difficulty, STARTS["M"]) + SHIFTS.get(rank, 0), 0), len(STEPS) - 2)
    steps = [step for step in STEPS[start : start + 2] if harness != "codex" or step[0] != SONNET]
    return tuple(ModelPick(model or MODEL_DEFAULTS[harness], effort, BAND) for model, effort in steps)


def floor(options: tuple[ModelPick, ...]) -> ModelPick:
    return next(option for option in options if option.model != SONNET)


def described(option: ModelPick) -> str:
    fit = FITS[SONNET if option.model == SONNET else option.effort]
    return f"{LABELS.get(option.model, option.model)} at {EFFORT_WORDS[option.effort]}: {fit}"


def foreign(harness: str, model: str) -> bool:
    """Whether the model belongs to the other harness: a Claude model on Codex or a Codex model on Claude."""
    return model.startswith(FOREIGN.get(harness, ()))


def suited(harness: str, model: str, fallback: str) -> str:
    """The model when the harness runs it, else the fallback, so a launch never asks for the other harness's model."""
    return fallback if foreign(harness, model) else model


def pick(
    harness: str,
    lane: dict[str, str],
    task: dict[str, Any],
    environ: dict[str, str],
    bounds: tuple[str, str] = DEFAULT_RANGE,
    default_model: str = "",
) -> ModelPick:
    from scripts.init_agent import model_effort

    default = ModelPick(lane.get("model", ""), lane.get("effort", ""))
    if harness == "codex" and default.model.startswith(CLAUDE_PREFIXES):
        default = replace(default, model=default_model or model_effort(harness, [], environ)[0])
    if default.effort != AUTO or harness not in EFFORTS:
        return default
    difficulty = task.get("difficulty") if task.get("difficulty") in STARTS else "M"
    rank = task.get("rank") or "normal"
    fixed = default.model not in ("", AUTO)
    model = default.model if fixed else default_model or model_effort(harness, [], environ)[0]
    if model == SONNET:
        return ModelPick(SONNET, SONNET_EFFORT, BAND)
    sonnet = not fixed and clamp(harness, SONNET_EFFORT, bounds) == SONNET_EFFORT
    offered = [option for option in band(harness, difficulty, rank) if sonnet or option.model != SONNET]
    options = tuple(option if option.model == SONNET else replace(option, model=model) for option in offered)
    chosen = options[offered.index(floor(offered))]
    if len(options) == 1:
        return chosen
    try:
        output = runner.run(
            PURPOSE,
            {
                "title": task.get("title", ""),
                "description": task.get("description", ""),
                "kind": task.get("kind", "code"),
                "territory_size": len(task.get("territory", [])),
                "difficulty": difficulty,
                "rank": rank,
            },
            {"difficulty": difficulty, "rank": rank, **{key: described(o) for key, o in zip(KEYS, options)}},
            harness,
            decider=partial(decide, **GATEWAY_ALONE, rule=f"band floor {chosen.model} at {chosen.effort}"),
            environ=environ,
        )
    except (ClassifierUnavailable, definitions.DefinitionError):
        return chosen
    verdict = output.verdicts[QUESTION]
    if verdict in KEYS:
        chosen = options[KEYS.index(verdict)]
    return replace(chosen, source=output.raw.source, confidence=output.raw.answers[QUESTION].confidence)
