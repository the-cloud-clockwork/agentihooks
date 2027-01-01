"""Live check that the shipped rule on seat classes finds the lane test between two other conditions, read from the rule
file of the checkout or of the history this build came from. Nothing is asked of the network."""

import ast
from typing import Any

import yaml

from scripts.feature_checks import shipped_file

RULE = ".semgrep/features/seat-class-hub-order.yml"
INSIDE, TEST = "def resolved_master_login(", "ORDER.lane == MASTER"


def found() -> bool:
    """Whether the rule's pattern for the stored login takes any conditions before the lane test and any after it."""
    (rule,) = yaml.safe_load(rule_text())["rules"]
    blocks: list[list[dict[str, Any]]] = [one["patterns"] for one in rule["pattern-either"]]
    for block in blocks:
        if any(part.get("pattern-inside", "").startswith(INSIDE) for part in block):
            return any(_between(part["pattern"]) for part in block if "pattern" in part)
    return False


def _between(pattern: str) -> bool:
    parsed = ast.parse(pattern.replace("$", ""), mode="eval").body
    if not (isinstance(parsed, ast.BoolOp) and isinstance(parsed.op, ast.And)):
        return False
    return [ast.unparse(value) for value in parsed.values] == ["...", TEST, "..."]


def rule_text() -> str:
    return shipped_file.kept(RULE)
