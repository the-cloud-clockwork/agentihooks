import os
import subprocess
import sys
from argparse import Namespace
from tempfile import TemporaryDirectory

from scripts import init_profiles

PLAY = "from scripts.feature_checks.worker_exact_profile import matches; raise SystemExit(not matches())"


def matches() -> bool:
    previous = {"profile": "coding,brain"}
    state = {"linked_profiles": [{"name": "brain"}]}
    exact = Namespace(exact_profile=True)
    ordinary = Namespace(exact_profile=False)
    return (
        init_profiles.select(exact, "default", previous, state) == "default"
        and init_profiles.select(exact, "default,brain", previous, state) == "default,brain"
        and init_profiles.select(ordinary, "default", previous, state) == "default,brain"
        and state == {"linked_profiles": [{"name": "brain"}]}
    )


def read() -> bool:
    with TemporaryDirectory() as home:
        result = subprocess.run(
            [sys.executable, "-I", "-c", PLAY],
            cwd=home,
            env={"HOME": home, "AGENTIHOOKS_HOME": home, "PATH": os.defpath},
            capture_output=True,
            timeout=15,
        )
    return result.returncode == 0
