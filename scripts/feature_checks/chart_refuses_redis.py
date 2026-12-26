"""Live check that the newest published dev chart installs without a Redis and refuses a release that names one."""

import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

CHART = "oci://ghcr.io/the-cloud-clockwork/charts/agentihooks-swarm"
NEWEST = ">0.1.0-dev.0 <0.1.0"
NAMED = "redis.url=redis://keys.example:6379/0"
REFUSAL = ("redis.url names a Redis", "release 2.17.1581")
STORE = "AGENTIHOOKS_SWARM_STORE"
CLAIM = "data-swarm-agentihooks-swarm-redis-0"
WITHIN_S = 15


def helm(*command: str) -> subprocess.CompletedProcess[str]:
    """What helm answers, or CannotTell on a machine where it does not run or does not answer in time."""
    from scripts.swarm.lab_start_check import CannotTell

    try:
        return subprocess.run(["helm", *command], capture_output=True, text=True, timeout=WITHIN_S)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CannotTell(f"cannot tell, helm gave no answer: {type(error).__name__}") from error


@contextmanager
def published() -> Generator[str]:
    """The path of the newest published dev chart while the block runs, or CannotTell when it cannot be pulled."""
    from scripts.swarm.lab_start_check import CannotTell

    with TemporaryDirectory(prefix="published-chart-") as folder:
        pulled = helm("pull", CHART, "--version", NEWEST, "--destination", folder)
        charts = [str(chart) for chart in Path(folder).glob("*.tgz")]
        if pulled.returncode or len(charts) != 1:
            raise CannotTell(f"cannot tell, helm pull exited {pulled.returncode} and left {len(charts)} charts")
        yield charts[0]


def refused() -> bool:
    """Whether a plain install of the published chart renders with no Redis but the claim of an old one it looks for,
    and one that names a Redis is refused with the release that moves its keys."""
    with published() as chart:
        plain = helm("template", "swarm", chart)
        named = helm("template", "swarm", chart, "--set", NAMED)
    if plain.returncode or STORE not in plain.stdout or "redis" in plain.stdout.replace(CLAIM, "").lower():
        return False
    return named.returncode != 0 and all(text in named.stderr for text in REFUSAL)
