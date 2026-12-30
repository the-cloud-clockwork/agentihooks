"""The launch grant a worker's launch leaves in the attempt's private run folder. The hook environment names only the
grant file and the swarm API address: the settings writer drops credential shaped literals, and a token in settings
would outlive its execution."""

import os
import tempfile
from pathlib import Path

GRANT_FILE = "AGENTIHOOKS_LAUNCH_GRANT_FILE"
GRANT_NAME = "launch-grant"
API_URL = "AGENTIHOOKS_SWARM_API_URL"
JSON_HEADERS = {"Content-Type": "application/json"}
AUTHORIZATION = "Authorization"


def grant_path(attempt: Path) -> Path:
    return attempt / "run" / GRANT_NAME


def store_grant(path: Path, token: str) -> None:
    descriptor, staged = tempfile.mkstemp(dir=path.parent)
    try:
        os.write(descriptor, token.strip().encode())
    finally:
        os.close(descriptor)
    Path(staged).replace(path)
