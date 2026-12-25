"""Live check that the newest published dev chart installs without a Redis and refuses a release that names one."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

CHART = "oci://ghcr.io/the-cloud-clockwork/charts/agentihooks-swarm"
NEWEST = ">0.1.0-dev.0 <0.1.0"
NAMED = "redis.url=redis://keys.example:6379/0"
REFUSAL = ("redis.url names a Redis", "release 2.17.1581")
STORE = "AGENTIHOOKS_SWARM_STORE"
WITHIN_S = 15


def helm(*command: str) -> subprocess.CompletedProcess[str]:
    """What helm answers, or CannotTell on a machine where it does not run or does not answer in time."""
    from scripts.swarm.lab_start_check import CannotTell

    try:
        return subprocess.run(["helm", *command], capture_output=True, text=True, timeout=WITHIN_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CannotTell(f"cannot tell, helm gave no answer: {type(error).__name__}") from error


def refused() -> bool:
    """Whether a plain install of the published chart renders with no Redis and one that names a Redis is refused with
    the release that moves its keys."""
    from scripts.swarm.lab_start_check import CannotTell

    with TemporaryDirectory(prefix="published-chart-") as folder:
        pulled = helm("pull", CHART, "--version", NEWEST, "--destination", folder)
        if pulled.returncode:
            raise CannotTell(f"cannot tell, the published chart was not read: helm pull exited {pulled.returncode}")
        [chart] = Path(folder).glob("*.tgz")
        plain = helm("template", "swarm", str(chart))
        named = helm("template", "swarm", str(chart), "--set", NAMED)
    if plain.returncode or STORE not in plain.stdout or "redis" in plain.stdout.lower():
        return False
    return named.returncode != 0 and all(text in named.stderr for text in REFUSAL)
