from dataclasses import dataclass


@dataclass(frozen=True)
class Budget:
    minutes: int = 60
    merge_group: int | None = None
    dev_push: int | None = None
    caller: bool = False

    def __post_init__(self) -> None:
        values = [self.minutes, *(value for value in (self.merge_group, self.dev_push) if value is not None)]
        if any(type(value) is not int or not 1 <= value <= 120 for value in values):
            raise ValueError("Recipe budgets must be integer minutes from 1 through 120")
        if self.caller and (self.merge_group is not None or self.dev_push is not None):
            raise ValueError("A caller bounded budget takes its minutes from the admitted context alone")

    def resolve(self, event: str, ref: str) -> int:
        if event == "merge_group" and self.merge_group is not None:
            return self.merge_group
        if event == "push" and ref == "refs/heads/dev" and self.dev_push is not None:
            return self.dev_push
        return self.minutes

    def expression(self) -> int | str:
        if self.caller:
            return "${{ fromJSON(needs.admission.outputs.minutes) }}"
        expression = str(self.minutes)
        if self.dev_push is not None:
            expression = (
                f"github.event_name == 'push' && github.ref == 'refs/heads/dev' && {self.dev_push} || {expression}"
            )
        if self.merge_group is not None:
            expression = f"github.event_name == 'merge_group' && {self.merge_group} || {expression}"
        if self.merge_group is None and self.dev_push is None:
            return self.minutes
        return "${{ " + expression + " }}"


def parse_budget(value: object) -> Budget:
    if value is None:
        return Budget()
    if type(value) is int:
        return Budget(value)
    for bound in (Budget(60, merge_group=42), Budget(60, dev_push=90), Budget(45, dev_push=75)):
        if isinstance(value, str) and value == bound.expression():
            return bound
    raise ValueError("Timeout must be a bounded integer or a protected event budget")


def validate_step_budget(step: Budget, job: Budget) -> None:
    for event, ref in (("pull_request", ""), ("merge_group", ""), ("push", "refs/heads/dev")):
        if step.resolve(event, ref) > job.resolve(event, ref):
            raise ValueError("A step deadline cannot exceed its job deadline")
