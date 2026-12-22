import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm_ledger import api_service
from scripts.swarm_ledger.repository import bin_storage
from tests.swarm_ledger.test_api_v1 import SLUG, request, send, server
from tests.swarm_ledger.test_api_v1 import authority_live as authority_live
from tests.swarm_ledger.test_api_v1 import live as live


@pytest.mark.feature("ledger-life-actions")
def test_the_page_archives_marks_and_restores_a_ledger(live: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    control = Mock(return_value=({}, ""))
    monkeypatch.setattr(api_service, "swarm_control", control)
    monkeypatch.setattr(server, "swarm_status", lambda slug: {"mode": "running"})
    headers = {"Origin": sorted(server.ALLOWED_ORIGINS)[0], "Content-Type": "application/json"}

    def act(action: str, **changed: str) -> tuple[int, Any]:
        body = json.dumps({"action": action, "slug": SLUG}).encode()
        status, data, _ = send(live, "POST", "/api/v1/bin/actions", body, **{**headers, **changed})
        return status, json.loads(data)

    def rows(name: str) -> dict[str, dict[str, Any]]:
        return {row["slug"]: row for row in json.loads(send(live, "GET", f"/api/v1/{name}")[1])["data"]}

    assert act("activate") == (200, {"slug": SLUG, "action": "activate"})
    assert rows("ledgers")[SLUG]["active"] is True
    assert act("deactivate") == (200, {"slug": SLUG, "action": "deactivate"})
    assert rows("ledgers")[SLUG]["active"] is False
    control.assert_not_called()
    assert act("archive") == (200, {"slug": SLUG, "action": "archive"})
    control.assert_called_once_with(SLUG, ["stop", "--now"])
    assert SLUG not in rows("ledgers")
    archived = rows("archive")[SLUG]
    assert archived["leaves_at"] - archived["archived_at"] == 7 * 24 * 60 * 60 * 1000
    assert request(live, "GET", "life")[1]["data"]["where"] == "archive"
    assert act("archive") == (
        404,
        {"error": {"code": "resource_missing", "message": "Ledger is not on HOME"}},
    )
    assert act("delete") == (200, {"slug": SLUG, "action": "delete"})
    assert (SLUG in rows("archive"), rows("bin")[SLUG]["active"]) == (False, False)
    assert act("restore") == (200, {"slug": SLUG, "action": "restore"})
    assert SLUG in rows("ledgers")
    assert request(live, "GET", "life")[1]["data"]["where"] == "home"


@pytest.mark.feature("ledger-life-actions")
@pytest.mark.parametrize("action", ["archive", "activate", "deactivate"])
def test_a_foreign_origin_changes_nothing_in_the_life_of_a_ledger(live: dict[str, Any], action: str) -> None:
    before = bin_storage.marks()
    body = json.dumps({"action": action, "slug": SLUG}).encode()
    for origin in ({}, {"Origin": "http://evil.example"}):
        status, _, _ = send(live, "POST", "/api/v1/bin/actions", body, **{"Content-Type": "application/json", **origin})
        assert status == 403
    assert bin_storage.marks() == before
