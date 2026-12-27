"""Live check that each fresh session check registers in a file of its own, so a landing that adds one changes no file
another such landing changes or imports."""

from pathlib import Path

LIST = ("scripts/swarm/fresh_proof.py", "scripts/feature_checks/register.py")
FOLDER = "scripts/feature_checks/registered"


def apart() -> bool:
    """Whether every name has its file, every file its name, and neither module that builds the list imports a check."""
    from scripts import type_gate
    from scripts.swarm import fresh_proof

    source = fresh_proof.SOURCE
    files = {path.stem.replace("_", "-") for path in Path(source, FOLDER).glob("*.py")} - {"--init--"}
    listed = {"scripts.feature_checks", "scripts.feature_checks.register", "scripts.feature_checks.registered"}
    drawn = {name for path in LIST for name in type_gate.imported(path, Path(source, path).read_bytes())}
    checks = {name for name in drawn if name.startswith("scripts.feature_checks")} - listed
    return files == set(fresh_proof.CHECKS) and not checks
