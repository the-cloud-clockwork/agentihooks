import re

import pytest

from tests.swarm_ledger.ledger_page import browser_home, page_source
from tests.swarm_ledger.test_close import SLUG, apply, make_ledger


def test_reopen_clears_closed_time_preserves_summary_and_survives_sync():
    from scripts.swarm_ledger import ledger_core as core

    make_ledger()
    state, _ = apply({"op": "summary_set", "id": "s", "by": "swarm", "note": "The work stopped here."})
    overview = state["overview"]
    apply({"op": "close", "id": "c", "by": "swarm"})
    state, rejected = apply({"op": "reopen", "id": "r", "by": "operator"})
    assert rejected == []
    assert state["closed_at"] is None
    assert state["overview"] == overview
    assert state["_meta"]["events"][-1]["kind"] == "ledger reopened"
    assert core.sync(SLUG)[0]["closed_at"] is None


@pytest.mark.browser
def test_page_and_home_reopen_route_to_the_same_swarm_command():
    from scripts.swarm_ledger import api_service
    from scripts.swarm_ledger import ledger_server as server

    assert api_service.control_argv({"action": "reopen"}) == ["reopen"]
    make_ledger()
    apply({"op": "close", "id": "c", "by": "swarm"})
    page = browser_home(server)
    assert "<h1>CLOSED</h1>" not in page
    assert f'data-act="reopen" data-slug="{SLUG}"' in page
    assert ">Reopen</button>" in page


def test_reopen_buttons_call_the_existing_authenticated_swarm_endpoint():
    import json
    import subprocess

    from scripts.swarm_ledger import ledger_server as server

    page = page_source()
    assert 'id="closed-label"' in page
    assert 'data-swarm="reopen"' in page
    assert 'setText($("closed-label"), closedText(doc.closed_at))' in page
    assert '$("closed-banner").addEventListener("click", (event) => {' in page
    assert '$("closed-banner").querySelectorAll("button[data-swarm]")' in page
    static = server.core.HOME.parent / "static"
    home_js = (static / "home" / "home.js").read_text(encoding="utf-8")
    script = re.search(r"(async function reopenLedger.*?\n\})", home_js, re.S).group(1)
    api = (static / "js" / "api.js").read_text(encoding="utf-8")
    script = (
        "\n".join(
            re.search(rf"(export function {name}\(.*?\n\}})", api, re.S).group(1).removeprefix("export ")
            for name in ("openSession", "writeLedgerSwarm")
        )
        + "\nconst ROOT_API = '/api/v1'; const SESSION_ROOT = '/api'; const SLUG = '';\n"
        + script
    )
    probe = (
        """
const calls=[];
global.document={addEventListener(){}};
global.fetch=async (url,options)=>{calls.push([url,options]);return {ok:true,json:async()=>({})}};
"""
        + script
        + "\nreopenLedger({dataset:{slug:'sw'}}).then(()=>process.stdout.write(JSON.stringify(calls)));"
    )
    result = subprocess.run(["node", "-e", probe], capture_output=True, text=True, check=True)
    calls = json.loads(result.stdout)
    assert calls[0][0] == "/api/sw/session"
    assert calls[0][1]["method"] == "POST"
    assert calls[1][0] == "/api/v1/ledgers/sw/swarm/controls"
    assert calls[1][1]["method"] == "PUT"
    assert "X-Ledger-Token" not in calls[1][1]["headers"]
    assert json.loads(calls[1][1]["body"]) == {"action": "reopen"}
