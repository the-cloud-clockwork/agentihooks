"""Live check that the installed set command stores the class of an expert, that a start reads it back, and that a swarm
stored before the setting runs every class as before, over one swarm held in memory. It starts nothing and reads no
login."""

import argparse
import io
import json
from contextlib import redirect_stdout
from typing import Any
from unittest.mock import Mock, patch

SLUG = "probe"
OLD = {"slug": SLUG, "repo": "/probe", "max_eng": "1", "max_ci": "1", "state": "running"}
PAIRS = ["class.expert.hives=root", "class.expert.login=slot:3", "class.expert.remote=on"]
ROW = {"hives": "root", "login": "slot:3", "remote": "on"}
SEAT = ("expert", "", "expert@abcdef-0007", f"expert-2@{SLUG}")
TITLE = f"expert 0007 · expert-2 · {SLUG}"
BEFORE = {"master": ("slots", "on"), "slave": ("master", "off"), "expert": ("pool", "off"), "eng": ("pool", "off")}


class _Held:
    """The hashes of one swarm, with the commands a set of the classes asks for."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    def get(self, key: str) -> None:
        return None


def read() -> bool:
    """Whether the old swarm runs each class as before, a set reads back in a start, and an empty slot is refused."""
    from scripts import master_claude_login
    from scripts.swarm import cli, seat_classes
    from scripts.swarm.store import RedisStore, SwarmError

    store: Any = RedisStore(_Held())
    store.redis.hset(store.key(SLUG, "config"), OLD)
    old = {lane: seat_classes.settings(store.config(SLUG), lane) for lane in BEFORE}

    def asked(*pairs: str) -> dict[str, Any]:
        said = io.StringIO()
        with redirect_stdout(said):
            cli.cmd_set(store, argparse.Namespace(slug=SLUG, name="", pairs=list(pairs)))
        return json.loads(said.getvalue())

    with (
        patch.object(cli, "_master_or_operator", Mock(return_value="operator")),
        patch.object(cli, "LedgerClient", Mock()),
        patch.object(master_claude_login, "logins", return_value={3: "probe"}),
    ):
        reply = asked(*PAIRS)
        try:
            asked("class.expert.login=slot:2")
        except SwarmError:
            refused = True
        else:
            refused = False
    started = seat_classes.seated(store.config(SLUG), *SEAT, ordered=False)
    kept = {lane: (found.login, found.remote) for lane, found in old.items()} == BEFORE
    return (
        kept and refused and reply["classes"] == {"expert": ROW} and (started.login, started.title) == ("slot:3", TITLE)
    )
