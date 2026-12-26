"""Live check that the Compose stack this install writes and starts runs message server 2.15.4."""

from pathlib import Path
from tempfile import TemporaryDirectory

IMAGE = "mirror.gcr.io/library/nats:2.15.4-alpine"


def started() -> bool:
    """Whether the start command of a stack written now names files whose last image of the message server is 2.15.4."""
    import yaml

    from scripts.swarm import stack_init

    with TemporaryDirectory(prefix="message-server-version-") as folder:
        home = Path(folder)
        stack_init.materialize(home)
        command = stack_init.compose(home, "up")
        files = [Path(value) for flag, value in zip(command, command[1:]) if flag == "--file"]
        stacks = [yaml.safe_load(file.read_text(encoding="utf-8"))["services"] for file in files]
    images: list[str] = [services["nats"]["image"] for services in stacks if "image" in services.get("nats", {})]
    return bool(images) and images[-1] == IMAGE
