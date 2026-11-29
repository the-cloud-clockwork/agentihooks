from typing import Any

import pytest

from scripts.swarm_ledger import artifact_sanity, ledger_server
from scripts.swarm_ledger.api import summary
from tests.swarm_ledger.test_api_v1 import authority_live, live, request, stored
from tests.swarm_ledger.test_summary_read import document

__all__ = ["authority_live", "live"]


@pytest.mark.feature("ledger-section-meta-isolation")
def test_meta_reads_only_scalar_fields_and_its_own_record(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = document()
    stored(monkeypatch, state)
    reads: list[str] = []

    def read(slug: str, *keys: str) -> dict[str, Any]:
        reads.extend(keys)
        return {key: state[key] for key in keys if key in state}

    monkeypatch.setattr(ledger_server.repository, "read", read)
    status, reply = request(live, "GET", "sections/meta")
    assert status == 200
    assert not set(reads).intersection((*summary.PAGED, *summary.LIST_PARTS, "tasks"))
    assert reply["data"]["title"] == "Report"
    assert "sections" not in reply["data"]
    assert "closed" not in reply["data"]["_meta"]


@pytest.mark.feature("ledger-section-meta-isolation")
def test_counts_read_preserves_the_aggregate_section_and_closed_counts(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = document()
    state["questions"] = [{"id": f"q-{n}", "answer": "answered"} for n in range(15)]
    stored(monkeypatch, state)
    status, aggregate = request(live, "GET", "summary")
    assert status == 200
    status, reply = request(live, "GET", "sections/counts")
    assert status == 200
    assert reply["data"] == {
        "sections": aggregate["data"]["sections"],
        "_meta": {"closed": aggregate["data"]["_meta"]["closed"]},
    }


@pytest.mark.feature("ledger-section-meta-isolation")
@pytest.mark.parametrize("name", ["config", "promotion", "agents", "unknown"])
def test_a_missing_swarm_key_retains_the_aggregate_missing_answer(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    import fakeredis

    from scripts.swarm.store import RedisStore

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: store)
    expected = (404, {"error": {"code": "swarm_missing", "message": "No swarm for this ledger"}})
    assert request(live, "GET", "swarm") == expected
    assert request(live, "GET", f"swarm/{name}") == expected


@pytest.mark.feature("ledger-section-meta-isolation")
def test_existing_swarm_parts_use_the_requested_swarm_key(
    live: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    import fakeredis

    from scripts.swarm.store import RedisStore
    from tests.swarm_ledger.test_api_v1 import SLUG

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.redis.hset(
        store.key(SLUG, "config"),
        mapping={"slug": SLUG, "repo": "/repo", "max_eng": "1", "max_ci": "1", "state": "running"},
    )
    store.redis.set(store.key(SLUG, "published"), json.dumps({"status": {"promotion": {"state": "green"}}}))
    monkeypatch.setattr(ledger_server, "swarm_store", lambda: store)
    status, config = request(live, "GET", "swarm/config")
    assert status == 200
    assert config["data"]["slug"] == SLUG
    assert config["data"]["state"] == "running"
    status, promotion = request(live, "GET", "swarm/promotion")
    assert status == 200
    assert promotion["data"] == {"state": "green"}


@pytest.mark.feature("ledger-section-meta-isolation")
@pytest.mark.parametrize("name", ["meta", "counts"])
def test_artifact_sanity_serves_the_same_separate_meta_and_counts_contract(name: str) -> None:
    from tests.swarm_ledger.test_artifact_sanity import answered

    state = {
        "title": "Report",
        "overview": "Intent",
        "tasks": [{"id": "t-one", "state": "claimed"}],
        "_meta": {"rev": 3, "closed": {"tasks": {"hidden": 7}}},
    }
    sections = {part: {"open": 0, "states": {}} for part in summary.PAGED}
    sections["tasks"] = {"open": 1, "states": {"claimed": 1}}
    expected = (
        {"title": "Report", "overview": "Intent", "_meta": {"rev": 3}}
        if name == "meta"
        else {"sections": sections, "_meta": {"closed": {"tasks": {"hidden": 7}}}}
    )
    url = f"http://x/api/v1/ledgers/artifact-sanity/sections/{name}"
    assert answered(lambda route: artifact_sanity._feed(route, state), url)["json"] == {
        "data": expected,
        "revision": "r",
    }
