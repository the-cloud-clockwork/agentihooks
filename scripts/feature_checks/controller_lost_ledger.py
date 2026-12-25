"""Live check that the controller skips a swarm whose ledger does not exist and ticks the next one, asked of the
installed loop and ledger client over two swarms held in memory."""

import io
import json
from contextlib import redirect_stderr
from email.message import Message
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

LOST, LIVE = "a-lost-probe", "live-probe"
MISSING = json.dumps({"error": {"code": "ledger_missing", "message": "No such ledger"}})


def _request(slug: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """The ledger API's answer: the lost swarm has no ledger, the live one has an open ledger on the home page."""
    if slug == LOST:
        raise HTTPError("", 404, "Not Found", Message(), io.BytesIO(MISSING.encode()))
    return {"data": False if payload else {}}


def _resource(slug: str, path: str, **options: Any) -> Any:
    """One resource out of the ledger API's answer."""
    return _request(slug, path)["data"]


def _store() -> Any:
    """A store of both swarms that keeps its values in memory."""
    kept: dict[str, str] = {}

    def key(*parts: str) -> str:
        return ":".join(parts)

    def write(name: str, value: str, **options: Any) -> None:
        kept[name] = value

    def delete(name: str) -> None:
        kept.pop(name, None)

    store: Any = MagicMock()
    store.slugs.return_value = [LOST, LIVE]
    store.key.side_effect = key
    store.redis.get.side_effect = kept.get
    store.redis.set.side_effect = write
    store.redis.delete.side_effect = delete
    return store


def ticks_on() -> bool:
    """Whether one loop over both swarms names the lost one as skipped, ticks only the live one and leaves one finding
    that names the lost swarm."""
    from scripts.swarm import cli, commands, controller, ledger_client
    from scripts.swarm.controller_probes import HOST_SWARMS_ENV
    from scripts.swarm.health import missing_ledger
    from scripts.swarm.store import SwarmError
    from scripts.swarm_ledger import ledger

    ticks: list[str] = []
    transport: Any = ledger
    api: Any = MagicMock()
    api.client.return_value.request.side_effect = _request
    api.resource.side_effect = _resource
    api.refusal_text.side_effect = transport.refusal_text

    def tick(held: Any, slug: str, *args: Any, **options: Any) -> list[str]:
        ticks.append(slug)
        return []

    store, said = _store(), io.StringIO()
    with (
        redirect_stderr(said),
        patch.dict("os.environ", {HOST_SWARMS_ENV: ""}),
        patch.object(commands, "hive_id", return_value="probe"),
        patch.object(cli, "run_tick", tick),
        patch.object(ledger_client, "_ledger", return_value=api),
    ):
        try:
            controller.run_once(store)
        except SwarmError:
            return False
        found = missing_ledger.findings(store, 0)
    named = said.getvalue().count(f"controller: swarm={LOST} skipped: ") == 1
    return named and ticks == [LIVE] and [finding.subject for finding in found] == [LOST]
