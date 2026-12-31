"""Live check that one apply of the swarm stack removes a retired service and keeps the tailnet fronts, read from the
command and the stack files of made up stacks. No container is started and Docker is not called."""

from pathlib import Path
from tempfile import TemporaryDirectory

import yaml


def removed() -> bool:
    """Whether the apply of a plain and of an adopted stack removes undeclared containers, and the adopted one reads the
    tailnet fronts as declared services that only their own start script asks for."""
    from scripts.swarm import stack_init

    with TemporaryDirectory(prefix="stack-retired-service-") as folder:
        home = Path(folder)
        stack_init.materialize(home)
        settings, overlay = home / ".env", home / stack_init.TAILNET
        settings.write_text("")
        plain = stack_init.apply(home, 1)
        settings.write_text(f"SWARM_ADOPT_LEDGER_DIR={folder}\n")
        adopted = stack_init.apply(home, 1)
        fronts = yaml.safe_load(overlay.read_text())["services"]
        script = (overlay.parent / "start-tailnet.sh").read_text()
    return (
        all("--remove-orphans" in command for command in (plain, adopted))
        and str(overlay) in adopted
        and fronts["swarm-tailnet"].get("profiles") == ["standalone-ledger-tailnet"]
        and fronts["nats-tailnet"].get("profiles") == ["tailnet"]
        and "--profile tailnet" in script
    )
