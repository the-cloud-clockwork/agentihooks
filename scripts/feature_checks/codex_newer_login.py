"""Live check that the installed build takes a Codex login another machine renewed from OpenBao while the local one is
alive, and never an older one; played with made up logins, a made up store and an empty home."""

import base64
import io
import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from urllib.request import Request

from hooks import config
from scripts import aicode_tokens, codex_authority, codex_login, codex_refresh, codex_router, openbao_kv
from scripts.account_names import CODEX_TOKEN_PREFIX

NAME = "probe"
STORE = {openbao_kv.URL_ENV: "http://127.0.0.1:1", openbao_kv.TOKEN_ENV: "made-up"}
OWN_KEY, NEXT_KEY = "made-up-own", "made-up-next"
EARLY_DAYS, LATE_DAYS = 4, 10


def _access(days: int) -> str:
    owner = {codex_router.OPENAI_AUTH_CLAIM: {"chatgpt_account_id": NAME}}
    claims = json.dumps({"exp": int(time.time()) + days * 24 * 3600, **owner}).encode()
    return f"check.{base64.urlsafe_b64encode(claims).decode().rstrip('=')}.check"


def _asked(_: str) -> dict[str, Any]:
    raise AssertionError("a renewal was asked")


def _key_after(local_days: int, stored_days: int) -> str:
    """The renewal key this machine keeps after one turn, and no key when the folder and the shell block differ."""
    stored = {f"{CODEX_TOKEN_PREFIX}{NAME}": _access(stored_days), f"{codex_login.REFRESH_PREFIX}{NAME}": NEXT_KEY}

    def opener(request: Request, timeout: float) -> io.BytesIO:
        if request.get_method() != "GET":
            raise AssertionError("the store was written")
        return io.BytesIO(json.dumps({"data": {"data": stored, "metadata": {"version": 1}}}).encode())

    with TemporaryDirectory() as folder:
        state = Path(folder) / ".agentihooks"
        with (
            patch.dict(os.environ, {"HOME": folder, "AGENTIHOOKS_HOME": str(state)}),
            patch.object(Path, "home", return_value=Path(folder)),
            patch.object(config, "AGENTIHOOKS_HOME", state),
            patch.object(codex_authority, "allowed", return_value=False),
        ):
            login = codex_login.homes() / NAME / codex_login.AUTH
            login.parent.mkdir(parents=True)
            own = _access(local_days)
            login.write_text(json.dumps({"tokens": {"access_token": own, "refresh_token": OWN_KEY}}))
            block = aicode_tokens.rc_file()
            aicode_tokens.write_rc(block, {f"{CODEX_TOKEN_PREFIX}{NAME}": own})
            codex_refresh.take_over(STORE, codex_refresh.Deps(grant=_asked, opener=opener))
            kept = json.loads(login.read_text())["tokens"]
            exported = aicode_tokens.token_exports(block.read_text())[f"{CODEX_TOKEN_PREFIX}{NAME}"]
            return kept["refresh_token"] if exported == kept["access_token"] else ""


def read() -> bool:
    return _key_after(EARLY_DAYS, LATE_DAYS) == NEXT_KEY and _key_after(LATE_DAYS, EARLY_DAYS) == OWN_KEY
