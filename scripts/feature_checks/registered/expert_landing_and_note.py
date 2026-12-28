from scripts.feature_checks import expert_earlier_tree
from scripts.swarm import fresh_checks


def check() -> bool:
    """Whether an expert lands its own worktree and the one an earlier expert of its lineage left, and a publish asks
    for a changelog note only while dev holds none named after the branch."""
    return fresh_checks.expert_landing_and_note() and expert_earlier_tree.check()
