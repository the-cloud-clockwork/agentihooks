from unittest.mock import Mock

from scripts.ci_lab import release_gate
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.lab_inputs import MissingLabInputs
from scripts.ci_lab.units import Priority


def check() -> bool:
    request = GradeRequest("probe", "head", "base", Priority.PROMOTION, "probe", False, promotion="graded")

    def shown(*args: str) -> str:
        return "tree\ntree\n" if args[0] == "rev-parse" else ""

    git = Mock(side_effect=shown)
    workflows = Mock()
    try:
        release_gate.flagged(request, Mock(), git, ["lint"], workflows)
    except MissingLabInputs as refusal:
        return (
            str(refusal) == "probe lacks lab inputs at head: delivery.yaml"
            and all(command.args[0] != "show" for command in git.call_args_list)
            and not workflows.called
        )
    return False
