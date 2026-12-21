"""Step state for protected recipes: one closed expression grammar, ordered step references and declared outputs.

Only protected recipe definitions hold expressions. A condition reads status functions and the outcome, conclusion
or outputs of steps declared earlier in the same recipe; an env value or action input holds literal text, single
references to earlier steps and the executor's own inputs, or the id, network or one of the declared container
ports of a job service the recipe declares; an output reads any step the recipe declares. Everything else, caller
text and event data included, is refused before rendering.
"""

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

STEP_MINUTES = 60
INPUTS = frozenset({"pool", "command", "recipe"})
STATUS = frozenset({"success()", "failure()", "always()", "cancelled()"})
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
STEP = re.compile(r"steps\.(?P<id>[A-Za-z_][A-Za-z0-9_-]*)\.(?:outcome|conclusion|outputs\.[A-Za-z_][A-Za-z0-9_-]*)")
JOB_SERVICE = re.compile(
    r"job\.services\.(?P<name>[A-Za-z_][A-Za-z0-9_-]*)\.(?:id|network|ports\.(?P<port>[0-9]{1,5}))"
)
INPUT = re.compile(r"inputs\.(?P<name>[A-Za-z_][A-Za-z0-9_-]*)")
TOKEN = re.compile(r"\s*(&&|\|\||==|!=|!|\(|\)|'[^'{}]*'|[A-Za-z_][A-Za-z0-9_.-]*(?:\(\))?)\s*")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
REFUSED_ENV = re.compile(
    r"(?:GITHUB|RUNNER|LD)_.*|NODE_OPTIONS|BASH_ENV|ENV|PATH|SHELLOPTS|BASHOPTS|PS4|IFS|PROMPT_COMMAND|PYTHON(?:PATH|STARTUP|HOME)"
)


@dataclass(frozen=True)
class StepState:
    id: str = ""
    condition: str = ""
    continue_on_error: bool = False
    timeout_minutes: int = 0


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    position = 0
    while position < len(text):
        match = TOKEN.match(text, position)
        if match is None:
            raise ValueError(f"Unsupported expression: {text}")
        tokens.append(match.group(1))
        position = match.end()
    return tokens


class _Grammar:
    """Recursive descent over the closed grammar, collecting the step ids an expression reads."""

    def __init__(self, text: str, statuses: bool) -> None:
        self.tokens = _tokens(text)
        self.position = 0
        self.statuses = statuses
        self.steps: list[str] = []

    def read(self) -> list[str]:
        self._either()
        if self.position != len(self.tokens):
            raise ValueError(f"Unsupported expression: {' '.join(self.tokens)}")
        return self.steps

    def _take(self) -> str:
        if self.position == len(self.tokens):
            raise ValueError("Incomplete expression")
        self.position += 1
        return self.tokens[self.position - 1]

    def _skip(self, *operators: str) -> bool:
        if self.position < len(self.tokens) and self.tokens[self.position] in operators:
            self.position += 1
            return True
        return False

    def _either(self) -> None:
        self._both()
        while self._skip("||"):
            self._both()

    def _both(self) -> None:
        self._negation()
        while self._skip("&&"):
            self._negation()

    def _negation(self) -> None:
        if self._skip("!"):
            self._negation()
            return
        self._operand()
        if self._skip("==", "!="):
            self._operand()

    def _operand(self) -> None:
        token = self._take()
        if token == "(":
            self._either()
            if self._take() != ")":
                raise ValueError("Unbalanced expression")
        elif match := STEP.fullmatch(token):
            self.steps.append(match["id"])
        elif not (token.startswith("'") or self.statuses and token in STATUS):
            raise ValueError(f"Unsupported operand: {token}")


def reads(expression: str, statuses: bool = True) -> list[str]:
    """The step ids an expression in the closed grammar reads; status functions only where statuses is true."""
    return _Grammar(expression, statuses).read()


def _ordered(steps: Iterable[str], seen: Iterable[str]) -> None:
    known = set(seen)
    unknown = [step for step in steps if step not in known]
    if unknown:
        raise ValueError(f"Step references must name a step declared before them: {', '.join(unknown)}")


def _value_steps(value: object, held: Collection[str], services: Collection[str]) -> list[str]:
    if not isinstance(value, str):
        return []
    steps: list[str] = []
    for inner in EXPRESSION.findall(value):
        reference = inner.strip()
        if match := STEP.fullmatch(reference):
            steps.append(match["id"])
        elif reference in held and value == "${{ " + reference + " }}":
            continue
        elif (
            (found := JOB_SERVICE.fullmatch(reference))
            and (found["name"] if found["port"] is None else f"{found['name']}.{found['port']}") in services
            and value == "${{ " + reference + " }}"
        ):
            continue
        elif not ((found := INPUT.fullmatch(reference)) and found["name"] in INPUTS):
            raise ValueError(f"Unsupported value expression: {reference}")
    if "${{" in EXPRESSION.sub("", value):
        raise ValueError("Unterminated value expression")
    return steps


def check_values(
    values: Iterable[object],
    seen: Iterable[str],
    held: Collection[str] = frozenset(),
    services: Collection[str] = frozenset(),
) -> None:
    """Refuse value expressions other than executor inputs, steps declared before the value, whole held references
    and the id, network or one of the declared container ports of a declared job service."""
    known = set(seen)
    for value in values:
        _ordered(_value_steps(value, held, services), known)


def check_env(env: Mapping[str, str]) -> None:
    """Refuse env names that steer the loader, shell startup, runner or path, and values that are not text."""
    for name, value in cast(Mapping[Any, Any], env).items():
        if not isinstance(name, str) or not ENV_NAME.fullmatch(name) or REFUSED_ENV.fullmatch(name):
            raise ValueError(f"Recipe env cannot set {name}")
        if not isinstance(value, str):
            raise ValueError(f"Recipe env {name} must be text")


def _typed(state: object) -> StepState:
    if not isinstance(state, StepState):
        raise ValueError("Step state must be a StepState")
    fields = vars(state)
    if not isinstance(fields["id"], str) or not isinstance(fields["condition"], str):
        raise ValueError("Step ids and conditions must be text")
    if not isinstance(fields["continue_on_error"], bool):
        raise ValueError("continue_on_error must be a boolean")
    minutes = fields["timeout_minutes"]
    if type(minutes) is not int or not 0 <= minutes <= STEP_MINUTES:
        raise ValueError(f"Step timeouts run from 1 to {STEP_MINUTES} minutes, 0 for none")
    return state


def native(state: StepState, seen: set[str]) -> dict[str, Any]:
    """Check one step's state against the ids declared before it, declare its id and return its native keys."""
    checked = _typed(state)
    keys: dict[str, Any] = {}
    if checked.id:
        if not NAME.fullmatch(checked.id) or checked.id in seen:
            raise ValueError(f"Step ids must be unique names: {checked.id}")
        keys["id"] = checked.id
    if checked.condition:
        _ordered(reads(checked.condition), seen)
        keys["if"] = "${{ " + checked.condition + " }}"
    if checked.continue_on_error:
        keys["continue-on-error"] = True
    if checked.timeout_minutes:
        keys["timeout-minutes"] = checked.timeout_minutes
    if checked.id:
        seen.add(checked.id)
    return keys


def job_outputs(outputs: Mapping[str, str], declared: Iterable[str]) -> dict[str, str]:
    """Render declared outputs, each reading at least one step the recipe declares."""
    known = set(declared)
    rendered: dict[str, str] = {}
    for name, expression in cast(Mapping[Any, Any], outputs).items():
        if not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(expression, str):
            raise ValueError(f"Invalid output declaration: {name}")
        steps = reads(expression, statuses=False)
        if not steps:
            raise ValueError(f"Output {name} must read a declared step")
        _ordered(steps, known)
        rendered[name] = "${{ " + expression + " }}"
    return rendered


def call_outputs(jobs: Mapping[str, Mapping[str, str]]) -> dict[str, dict[str, str]]:
    """Map each job output name to the jobs declaring it, in job order; only the selected recipe job runs."""
    owners: dict[str, list[str]] = {}
    for job, outputs in jobs.items():
        for name in outputs:
            owners.setdefault(name, []).append(f"jobs.{job}.outputs.{name}")
    return {name: {"value": "${{ " + " || ".join(owners[name]) + " }}"} for name in sorted(owners)}
