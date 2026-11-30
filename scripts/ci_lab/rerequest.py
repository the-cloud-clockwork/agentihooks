"""agentihooks ci lab rerequest: grade the head of a neutral lab check again through the signed lab notice."""

import argparse
import json
from collections.abc import Callable, Mapping
from typing import Any

from scripts.swarm import github_reads

CALLER = "ci.lab.rerequest"
READ_TIMEOUT_S = 30
USAGE = ""
Reader = Callable[[str], Mapping[str, Any]]


def read(endpoint: str) -> Mapping[str, Any]:
    """Return one GitHub REST object read through the audited GitHub reads."""
    args = ["api", endpoint]
    answer = github_reads.rest(CALLER, args, capture_output=True, text=True, check=True, timeout=READ_TIMEOUT_S)
    return json.loads(answer.stdout)


def command(
    arguments: argparse.Namespace, environ: Mapping[str, str], reader: Reader, opener: Callable[..., Any]
) -> int:
    """Rerequest a neutral lab check's head."""
    return 1
