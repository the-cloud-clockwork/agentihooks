"""Live check that the installed swarm set command takes the gate of the long wait rule and the rule follows it."""

from typing import Any, cast

KEY = "long-wait-gate"
MODES = {"deny": "enforce", "log only": "observe", "skip": "off"}


def settable() -> bool:
    """Whether each word of the command gives the rule its mode, and the rule is on while nobody set it."""
    from scripts.gates import catalog, modes
    from scripts.swarm import cli, long_wait

    command, rule = cast(Any, cli), cast(Any, modes)
    followed = {word: rule.configured(long_wait.GATE, command.gate_mode(KEY, word)) for word in MODES}
    return followed == MODES and catalog.defaults()[long_wait.GATE.name] == "enforce"
