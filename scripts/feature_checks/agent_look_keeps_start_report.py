import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.hive import scope
from scripts.hub import admission, reconciler
from scripts.inbox.seats import seat_address
from scripts.swarm import fresh_proof
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import observe

SLUG = "probe"


def kept() -> bool:
    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    store.create(SwarmConfig(SLUG, "/repo", 1, 0))
    name = store.next_name(SLUG, "eng")
    seat = seat_address(SLUG, "eng-1")
    agent = store.start_execution(SLUG, AgentRecord(name, "eng", "task", seat=seat, hive="hive", state="working"))
    hub: Any = admission.Admission(store, cast(Any, SimpleNamespace()), cast(Any, SimpleNamespace()), clock=lambda: 1)
    request: dict[str, Any] = {"hive": "hive", "task": "task", "lane": "eng", "generation": 0}
    store.redis.set(hub._key(SLUG, request), json.dumps({"hive": "hive", "name": name, "task": {"seat": seat}}))
    decision = {"validation": {"state": "pending"}, "host_overlays": ["engineer", "frontend"]}
    launch = {
        "harness": "codex",
        "profile": "engineer",
        "account": "probe",
        "model": "gpt",
        "effort": "high",
        "overlays": ["frontend"],
        "profile_decision": decision,
    }
    saved = False

    def bindings(agents: list[AgentRecord]) -> dict[str, dict[str, Any]]:
        nonlocal saved
        if len(agents) != 1 or cast(dict[str, Any], agents[0].profile_decision):
            return {}
        saved = hub.launched(SLUG, {**request, "launch": launch})
        return {name: {**launch, "hooks": True}}

    runtime = SimpleNamespace(bindings=bindings, live_names=lambda: {name})
    try:
        with patch.object(reconciler, "hub_started", return_value=frozenset()), scope.one_pass():
            actions = cast(Any, observe)._verify(SLUG, store, SimpleNamespace(), runtime, {}, 2)
        current = store.execution(SLUG, agent.execution_id)
        return saved and not actions and all(getattr(current, field) == value for field, value in launch.items())
    finally:
        hub._readers.shutdown(wait=True)
        store.redis.close()
