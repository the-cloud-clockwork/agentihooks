"""Live check that the installed opening prompt and stop gate tell an ops or tune task landed on dev to close with its
commit."""

PROOF = 'done --command "<command>" --output "<its output>"'
COMMIT = "--commit <full GitHub link of the commit on dev>"
KINDS = ("ops", "tune")


def named() -> bool:
    """Whether both texts name the commit beside the command and output for each kind, and the stop gate leaves it out
    for a research task."""
    from scripts.gates import claim_stop
    from scripts.swarm import naming, prompt

    name = naming.build("engineer", "abcdef", 1)

    def texts(kind: str) -> tuple[str, str]:
        task = {"id": "probe", "title": "probe", "phase": "probe", "kind": kind}
        opening = prompt.build("probe", "/probe", "eng", name, task).splitlines()
        closing = "".join(line for line in opening if PROOF in line)
        return closing, claim_stop.refusal("idle", "probe", task, None)

    told = [text for kind in KINDS for text in texts(kind)]
    return all(PROOF in text and COMMIT in text for text in told) and COMMIT not in texts("research")[1]
