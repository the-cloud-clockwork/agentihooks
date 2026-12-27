"""Live check that the installed reinstall sweep leaves a checkout with a local edit alone and tells the master seat of
the swarm that works on it, also where an older install stored the operator. The checkout, the swarm and its store are
stand ins, and no notice is sent."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
GIT = ("git", "-c", "user.name=probe", "-c", "user.email=probe@localhost", "-c", "commit.gpgsign=false")


def told() -> bool:
    from hooks import config
    from hooks.lifecycle import reinstall
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import RedisStore, SwarmConfig
    from scripts.swarm_v2 import front_door

    lab, addresses = cast(Any, fresh_proof), list[str]()

    def noted(address: str, _text: str) -> bool:
        addresses.append(address)
        return True

    with TemporaryDirectory() as folder:
        checkout, edited = Path(folder, "checkout"), Path(folder, "checkout", "file.txt")
        checkout.mkdir()
        edited.write_text("dev\n")
        for step in (("init", "-q", "-b", reinstall.TARGET_BRANCH), ("add", "-A"), ("commit", "-q", "-m", "probe")):
            command = [*GIT, "-c", f"core.hooksPath={folder}", "-C", str(checkout), *step]
            subprocess.run(command, check=True, capture_output=True, timeout=30)
        edited.write_text("local\n")
        store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
        store.create(SwarmConfig(SLUG, str(checkout), 1, 0))
        with (
            patch.object(config, "AGENTIHOOKS_HOME", Path(folder, "home")),
            patch("scripts.swarm.store.connect", return_value=store),
            patch.object(reinstall, "send_notice", noted),
        ):
            for _ in range(2):
                reinstall.run_sweep(sys.executable, checkout, [checkout], "operator")
        return addresses == [front_door.seat(SLUG)] and edited.read_text() == "local\n"
