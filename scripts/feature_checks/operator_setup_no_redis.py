"""Live check that the installed operator terminal setup completes with no Redis field in OpenBao, reads only the
terminal user CA there and names no Redis, run in a temporary home against an OpenBao that answers from memory."""

import json
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from urllib.request import Request

ENVIRON = {"AGENTIHOOKS_HIVE_REDIS_ADDRESS": "probe.invalid:6379"}
FILES = ["hive-redis.url", "terminal.env", "user_ca"]


def completes() -> bool:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts import openbao_kv
    from scripts.swarm_v2.herdr import operator_setup

    key = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    )
    asked: list[str] = []

    def answer(request: Request, timeout: float) -> BytesIO:
        asked.append(request.full_url.rpartition("/data/")[2])
        found: dict[str, Any] = {"data": {"user_ca": key.decode()}, "metadata": {"version": 1}}
        return BytesIO(json.dumps({"data": found}).encode())

    bao = openbao_kv.OpenBao("https://probe.invalid", "probe", answer)
    with TemporaryDirectory() as name:
        folder = Path(name) / operator_setup.FOLDER
        folder.mkdir()
        (folder / FILES[0]).write_text("an earlier release placed this\n")
        with (
            patch.object(openbao_kv, "from_env", lambda environ: bao),
            patch.object(operator_setup, "place_policy", lambda placement, antoncore: "probe"),
            patch.object(operator_setup, "alarm", lambda root, environ, message: None),
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()),
        ):
            status = operator_setup.setup(Path(name), ENVIRON)
        placed = sorted(path.name for path in folder.iterdir())
        kept = (folder / FILES[0]).read_text() == "an earlier release placed this\n"
        named = "REDIS" in (folder / "terminal.env").read_text() if status == 0 else True
    return status == 0 and asked == [operator_setup.CA_PATH] and placed == FILES and kept and not named
