"""Live check that the installed tick loses no step that waits for the placement worker when its lane ends."""


def kept() -> bool:
    """Whether every placing step of the installed tick is kept, the one that seats experts among them."""
    from scripts.tick import registry

    placing = [step for step in registry.steps() if getattr(step, "placing", False)]
    return "expert seats" in {step.name for step in placing} and all(getattr(step, "kept", False) for step in placing)


check = kept
