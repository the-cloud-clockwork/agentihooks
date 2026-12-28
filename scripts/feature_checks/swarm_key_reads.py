"""Live check that the installed swarm-key command prints a key, hides a token and refuses a credential, asked over a made
up store that answers only reads."""

import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HELD = {
    "agentihooks:swarm:probe:tick-lock": '{"pid": 7, "token": "ab12"}',
    "agentihooks:swarm:probe:note": "".join(["AKIA", "ABCDEFGHIJKLMNOP"]),
}


def _kind(key: str) -> str:
    return "string" if key in HELD else "none"


def _store() -> mock.Mock:
    store = mock.Mock(spec=["type", "get"])
    store.type.side_effect = _kind
    store.get.side_effect = HELD.get
    return store


def _asked(key: str) -> tuple[int, str]:
    from scripts import cli_delegates
    from scripts.swarm import store

    out, command = io.StringIO(), cli_delegates.delegated_cli(["swarm-key"])
    if command is None:
        return -1, ""
    with (
        mock.patch.dict(os.environ),
        mock.patch.object(store, "redis_client", _store),
        redirect_stdout(out),
        redirect_stderr(io.StringIO()),
    ):
        return command([key]), out.getvalue()


def read() -> bool:
    """Whether a kept key prints with its token hidden, a credential is refused by content and by name, and a key that is
    not there ends with one."""
    code, shown = _asked("agentihooks:swarm:probe:tick-lock")
    if code != 0 or json.loads(shown) != {"pid": 7, "token": "[hidden]"}:
        return False
    refused = [_asked(key) for key in ("agentihooks:swarm:probe:note", "agentihooks-hive:members")]
    return refused == [(2, "")] * 2 and _asked("agentihooks:swarm:probe:gone") == (1, "")
