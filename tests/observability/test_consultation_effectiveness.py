import json
from dataclasses import replace
from pathlib import Path

import pytest

from hooks.context import project_cache
from hooks.memory.api.ingest import Grant
from hooks.observability import consultation
from scripts.gates import brain
from scripts.swarm_v2.keyspace import Namespace

FIXTURE = Path(__file__).parents[1] / "fixtures/swarm_v2/consultation-effectiveness.json"
INPUTS = json.loads(FIXTURE.read_text())
NOW = 1000.0


@pytest.fixture
def world(monkeypatch, tmp_path):
    namespace = Namespace("fixture-installation", INPUTS["brain"], INPUTS["project"])
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(project_cache, "namespace", lambda: namespace)
    monkeypatch.setattr(consultation, "runtime_namespace", lambda: namespace)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "fixture-swarm")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "fixture-task")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.delenv("AGENTIHOOKS_BRAIN_RECEIPT_TTL", raising=False)
    monkeypatch.setattr("hooks.config.BRAIN_ENABLED", True)
    monkeypatch.setattr(consultation.time, "time", lambda: NOW)
    bound = brain.bind("fixture-task", {"title": "Fixture", "claim_generation": 1}, namespace.brain)
    monkeypatch.setattr(consultation, "binding", lambda *args: bound)
    path = tmp_path / "brain/consultation.sqlite3"
    metrics = consultation.Metrics(path, namespace, operators=frozenset({INPUTS["operator"]}))
    grant = Grant("fixture-session", namespace.brain, frozenset({namespace.project}))
    operator = replace(grant, principal=INPUTS["operator"])
    return metrics, grant, operator, bound, path, namespace


def delivery(name="useful", **changes):
    return {
        "kind": "delivery",
        "session": "fixture-session",
        "task": "fixture-task",
        "context": name,
        "purpose": "task_transition",
        "target": "claude",
        "pack_bytes": 20,
        "delivery": "delivered",
        "retrieval": "delivered",
        "receipt_age_seconds": 0.0,
        **changes,
    }


@pytest.mark.feature("log-only-gates-removed")
def test_a_fixture_separates_delivery_reference_and_reviewed_usefulness(world: tuple) -> None:
    metrics, grant, operator, _, _, _ = world
    for row in INPUTS["cases"][:2]:
        identifier = metrics.record(grant, row["name"], delivery(row["name"]))
        if row["reference"]:
            metrics.record(
                grant,
                "reference",
                {
                    "kind": "reference",
                    "session": grant.principal,
                    "task": "fixture-task",
                    "context": row["name"],
                    "lesson": "lesson-private",
                    "incident": "incident-private",
                },
            )
        metrics.review(operator, identifier, {"usefulness": row["usefulness"]})
    report = metrics.report(grant)
    assert report["context_delivered"] == 2
    assert report["context_referenced"] == 1
    assert report["operator_reviewed_useful"] == 1
    assert report["operator_reviewed_irrelevant"] == 1
    assert report["correlations"][0]["references"] == 1


def test_b_http_success_without_target_delivery_is_never_context(world):
    metrics, grant, _, _, _, _ = world
    metrics.record(grant, INPUTS["cases"][2]["name"], delivery(delivery="unsupported_event"))
    report = metrics.report(grant)
    assert report["context_delivered"] == 0
    assert report["context_delivery_failures"] == 1
    assert report["delivery_outcomes"] == {"unsupported_event": 1}
    with pytest.raises(ValueError, match="delivered"):
        metrics.record(
            grant,
            "invented-reference",
            {
                "kind": "reference",
                "session": grant.principal,
                "task": "fixture-task",
                "context": "missing",
                "lesson": "lesson",
                "incident": "incident",
            },
        )


def test_a_hook_delivery_records_only_metadata_and_deduplicates(world):
    metrics, grant, _, _, _, _ = world
    pack = INPUTS["cases"][0]["pack"]
    consultation.connector(grant.principal, pack, "task_transition")
    consultation.connector(grant.principal, "", "refresh")
    report = metrics.report(grant)
    assert report["context_delivered"] == 1
    assert report["context_referenced"] == 0
    assert report["operator_reviewed_useful"] == 0
    assert report["delivery_outcomes"] == {"delivered": 1, "deduplicated": 1}
    rows = metrics.events(grant)
    delivered = next(row for row in rows if row.get("delivery") == "delivered")
    assert delivered["purpose"] == "task_transition"
    assert delivered["pack_bytes"] == len(pack.encode())
    assert delivered["receipt_age_seconds"] == 0
    assert pack not in json.dumps(rows)
    assert grant.principal not in json.dumps(rows)


def test_b_scope_and_operator_authority_come_from_grants(world):
    metrics, grant, operator, _, path, namespace = world
    identifier = metrics.record(grant, "useful", delivery())
    before = path.read_bytes()
    with pytest.raises(PermissionError):
        metrics.review(grant, identifier, {"usefulness": "useful"})
    with pytest.raises(PermissionError):
        metrics.report(replace(operator, corpus="foreign"))
    with pytest.raises(PermissionError):
        metrics.events(replace(grant, projects=frozenset()))
    with pytest.raises(ValueError):
        metrics.record(grant, "spoof", {**delivery(), "operator": True, "prompt": "private"})
    assert path.read_bytes() == before
    other = consultation.Metrics(path, replace(namespace, project="foreign"))
    with pytest.raises(PermissionError):
        other.report(grant)
    foreign = replace(grant, projects=frozenset({"foreign"}))
    assert other.report(foreign)["context_delivered"] == 0


def test_c_outage_recovery_replay_and_observe_rollback_retain_history(world):
    metrics, grant, operator, _, path, namespace = world
    consultation.connector(grant.principal, f"{consultation.UNREACHABLE} unavailable", "refresh")
    degraded = metrics.report(grant)
    assert degraded["degraded"] is True
    assert degraded["context_delivered"] == 0
    assert degraded["context_service_failures"] == 1
    consultation.connector(grant.principal, "Recovered useful context", "refresh")
    reopened = consultation.Metrics(path, namespace, operators=frozenset({operator.principal}))
    assert reopened.report(grant)["degraded"] is False
    assert reopened.report(grant)["context_service_failures"] == 1
    first = reopened.record(grant, "stable-operation", delivery())
    assert reopened.record(grant, "stable-operation", delivery()) == first
    with pytest.raises(ValueError, match="replay"):
        reopened.record(grant, "stable-operation", delivery(pack_bytes=99))
    assert reopened.report(grant)["context_delivered"] == 2


def test_b_routine_metrics_reject_private_content_and_keep_opaque_correlations(world):
    metrics, grant, _, _, _, _ = world
    metrics.record(grant, "useful", delivery())
    metrics.record(
        grant,
        "ref",
        {
            "kind": "reference",
            "session": grant.principal,
            "task": "fixture-task",
            "context": "useful",
            "lesson": "private lesson name",
            "incident": "private incident name",
        },
    )
    serialized = json.dumps(metrics.events(grant)) + json.dumps(metrics.report(grant))
    for private in ("private lesson name", "private incident name", "fixture-session", "fixture-task"):
        assert private not in serialized
    with pytest.raises(ValueError):
        metrics.record(grant, "private", {**delivery(), "prompt": "entire transcript"})


@pytest.mark.parametrize("failure", [OSError, RuntimeError, ImportError, ZeroDivisionError])
def test_b_telemetry_failure_does_not_change_context_delivery(world, monkeypatch, caplog, failure):
    _, grant, _, _, _, _ = world

    def unavailable(*args, **kwargs):
        raise failure("private error contents")

    monkeypatch.setattr(consultation.Metrics, "record", unavailable)
    consultation.connector(grant.principal, "context", "refresh")
    assert "consultation metrics unavailable" in caplog.text
    assert "private error contents" not in caplog.text


@pytest.mark.feature("log-only-gates-removed")
@pytest.mark.parametrize("damaged", [{"purpose": "task"}, {"at": "private corrupt value"}])
def test_b_damaged_receipt_metrics_never_change_delivery(
    world: tuple, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, damaged: dict
) -> None:
    _, grant, _, _, _, _ = world
    monkeypatch.setattr(consultation, "consulted", lambda _: damaged)
    consultation.connector(grant.principal, "context", "refresh")
    assert caplog.text.count("consultation metrics unavailable") == 1
    assert "private corrupt value" not in caplog.text


def test_c_absent_refresh_after_a_current_delivery_is_not_a_failure(world):
    metrics, grant, _, _, _, _ = world
    consultation.connector(grant.principal, "context", "refresh")
    consultation.connector(grant.principal, None, "refresh")
    assert metrics.report(grant)["context_delivery_failures"] == 0
    assert metrics.report(grant)["degraded"] is False


@pytest.mark.parametrize(
    "changes,error,message",
    [
        ({"kind": "private"}, ValueError, "invalid consultation metric fields"),
        ({"purpose": "private"}, ValueError, "invalid consultation metric category"),
        ({"session": "other"}, PermissionError, "consultation metric actor refused"),
        ({"pack_bytes": -1}, ValueError, "invalid consultation pack size"),
        ({"pack_bytes": True}, ValueError, "invalid consultation pack size"),
        ({"pack_bytes": 1.5}, ValueError, "invalid consultation pack size"),
        ({"receipt_age_seconds": -1}, ValueError, "invalid consultation receipt age"),
        ({"receipt_age_seconds": float("nan")}, ValueError, "invalid consultation receipt age"),
        ({"receipt_age_seconds": float("inf")}, ValueError, "invalid consultation receipt age"),
        ({"receipt_age_seconds": "private"}, ValueError, "invalid consultation receipt age"),
        ({"context": ""}, ValueError, "invalid consultation identifier"),
        ({"context": 123}, ValueError, "invalid consultation identifier"),
    ],
)
def test_b_invalid_metadata_rejects_before_persistence(
    world: tuple, changes: dict, error: type[Exception], message: str
) -> None:
    metrics, grant, _, _, _, _ = world
    metrics.record(grant, "baseline", delivery())
    before = metrics.events(grant)
    with pytest.raises(error) as raised:
        metrics.record(grant, "invalid", delivery(**changes))
    assert str(raised.value) == message
    assert metrics.events(grant) == before


@pytest.mark.parametrize("project", ["", "unknown"])
def test_b_unattributed_projects_cannot_read_or_write(world, project):
    metrics, grant, _, _, path, namespace = world
    unknown = consultation.Metrics(path, replace(namespace, project=project))
    attributed = replace(grant, projects=frozenset({project}))
    with pytest.raises(PermissionError) as raised:
        unknown.record(attributed, "unknown", delivery())
    assert str(raised.value) == "consultation metrics require an attributed project"
    assert not path.exists()
    assert metrics.events(grant) == []


def test_b_scope_and_actor_errors_have_sanitized_contract(world):
    metrics, grant, operator, _, _, _ = world
    with pytest.raises(PermissionError) as raised:
        metrics.events(replace(grant, corpus="private"))
    assert str(raised.value) == "consultation metrics scope refused"
    identifier = metrics.record(grant, "baseline", delivery())
    with pytest.raises(PermissionError) as raised:
        metrics.review(grant, identifier, {"usefulness": "useful"})
    assert str(raised.value) == "consultation review requires an operator grant"
    assert metrics.review(operator, identifier, {"usefulness": "useful"})


def test_c_nested_store_and_order_independent_replay(world):
    _, grant, operator, _, path, namespace = world
    path = path.parent / "new" / "nested" / "metrics.sqlite3"
    metrics = consultation.Metrics(path, namespace, frozenset({operator.principal}))
    identifier = metrics.record(grant, "stable", delivery(pack_bytes=0))
    assert path.is_file()
    assert metrics.record(grant, "stable", dict(reversed(list(delivery(pack_bytes=0).items())))) == identifier
    with pytest.raises(ValueError) as raised:
        metrics.record(grant, "stable", delivery(pack_bytes=1))
    assert str(raised.value) == "consultation operation replay differs"
    assert len(metrics.events(grant)) == 1


@pytest.mark.feature("log-only-gates-removed")
@pytest.mark.parametrize("assessment", [{}, {"private": True}, {"false_block": True}, {"missed_opportunity": True}])
def test_b_review_fields_are_closed(world: tuple, assessment: dict) -> None:
    metrics, grant, operator, _, _, _ = world
    identifier = metrics.record(grant, "baseline", delivery())
    before = metrics.events(grant)
    with pytest.raises(ValueError) as raised:
        metrics.review(operator, identifier, assessment)
    assert str(raised.value) == "invalid consultation review fields"
    assert metrics.events(grant) == before


def test_b_review_targets_exist_and_cannot_be_reviews(world):
    metrics, grant, operator, _, _, _ = world
    identifier = metrics.record(grant, "baseline", delivery())
    review = metrics.review(operator, identifier, {"usefulness": "unknown"})
    for target in ("missing", review):
        with pytest.raises(ValueError) as raised:
            metrics.review(operator, target, {"usefulness": "useful"})
        assert str(raised.value) == "consultation review target unavailable"
    row = next(row for row in metrics.events(grant) if row["id"] == review)
    assert set(row) == {"id", "kind", "event", "actor", "usefulness"}
    assert row["actor"] == consultation.key(metrics.namespace, "actor", operator.principal)
    assert row["event"] == identifier


@pytest.mark.parametrize(
    "outcome,assessment",
    [
        ("missing", {"usefulness": "useful"}),
        ("delivered", {"usefulness": "private"}),
    ],
)
def test_b_usefulness_requires_delivery_and_valid_ruling(world, outcome, assessment):
    metrics, grant, operator, _, _, _ = world
    identifier = metrics.record(grant, "baseline", delivery(delivery=outcome))
    with pytest.raises(ValueError) as raised:
        metrics.review(operator, identifier, assessment)
    assert str(raised.value) == "usefulness requires delivered context and a valid assessment"


def test_b_a_different_delivered_context_cannot_authorize_a_reference(world):
    metrics, grant, _, _, _, _ = world
    metrics.record(grant, "delivered", delivery())
    with pytest.raises(ValueError) as raised:
        metrics.record(
            grant,
            "unrelated",
            {
                "kind": "reference",
                "session": grant.principal,
                "task": "fixture-task",
                "context": "other",
                "incident": "incident",
                "lesson": "lesson",
            },
        )
    assert str(raised.value) == "reference requires delivered context"


@pytest.mark.feature("log-only-gates-removed")
def test_a_reports_review_denominators_and_opaque_correlation_fields(world: tuple) -> None:
    metrics, grant, operator, _, _, _ = world
    for name, usefulness in (("one", "useful"), ("two", "useful"), ("three", "irrelevant"), ("four", "unknown")):
        identifier = metrics.record(grant, name, delivery(name, retrieval="empty"))
        metrics.review(operator, identifier, {"usefulness": usefulness})
    metrics.record(
        grant,
        "reference",
        {
            "kind": "reference",
            "session": grant.principal,
            "task": "fixture-task",
            "context": "one",
            "incident": "incident",
            "lesson": "lesson",
        },
    )
    report = metrics.report(grant)
    assert report["context_delivered"] == 4
    assert report["operator_reviewed_useful"] == 2
    assert report["operator_reviewed_irrelevant"] == 1
    assert not {"brain_gate_false_block_rate", "operator_overrides", "gate_results"} & report.keys()
    assert report["correlations"] == [
        {
            "incident": consultation.key(metrics.namespace, "incident", "incident"),
            "lesson": consultation.key(metrics.namespace, "lesson", "lesson"),
            "references": 1,
        }
    ]


def test_c_deduplication_does_not_replace_latest_delivery_failure(world):
    metrics, grant, _, _, _, _ = world
    metrics.record(grant, "baseline", delivery())
    metrics.record(grant, "dedup", delivery(delivery="deduplicated"))
    report = metrics.report(grant)
    assert report["degraded"] is False
    assert report["context_delivered"] == 1


@pytest.mark.parametrize("outcome", ["deduplicated", "missing"])
def test_a_hook_outcome_metadata_preserves_session_and_pack(world, outcome):
    metrics, grant, _, _, _, _ = world
    if outcome == "deduplicated":
        consultation.connector(grant.principal, "context with ünicode", "task_transition")
        assert metrics.events(grant)[-1]["pack_bytes"] == len("context with ünicode".encode())
    consultation.connector(grant.principal, "" if outcome == "deduplicated" else None, "refresh")
    row = metrics.events(grant)[-1]
    assert row["delivery"] == outcome
    assert row["pack_bytes"] == 0
    assert row["retrieval"] == ("missing" if outcome == "missing" else "delivered")
    report = metrics.report(grant)
    assert report["context_delivery_failures"] == int(outcome == "missing")


@pytest.mark.feature("connector-brain-counted")
def test_each_session_keeps_its_own_receipt_for_the_time_the_setting_names(
    world: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, grant, _, bound, _, _ = world
    consultation.connector(grant.principal, "context", "refresh")
    receipt = consultation.consulted(grant.principal)
    assert {name: receipt[name] for name in bound} == bound
    assert (receipt["result"], receipt["at"], receipt["expires"]) == ("delivered", NOW, NOW + 14400)
    assert consultation.consulted("another-session") == {}
    monkeypatch.setenv("AGENTIHOOKS_BRAIN_RECEIPT_TTL", "60")
    consultation.connector(grant.principal, "context", "refresh")
    assert consultation.consulted(grant.principal)["expires"] == NOW + 60


@pytest.mark.feature("connector-brain-counted")
@pytest.mark.parametrize("unset", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK"])
def test_a_delivery_outside_a_swarm_task_reads_no_receipt_and_records_nothing(
    world: tuple, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, unset: str
) -> None:
    metrics, grant, _, _, _, _ = world
    monkeypatch.delenv(unset)
    monkeypatch.setattr(consultation, "consulted", lambda _: pytest.fail("read a receipt without a swarm task"))
    consultation.connector(grant.principal, "context", "refresh")
    assert metrics.events(grant) == []
    assert "consultation metrics unavailable" not in caplog.text


@pytest.mark.feature("connector-brain-counted")
def test_recalled_text_that_quotes_the_markers_is_still_a_delivery() -> None:
    quoted = f"* {consultation.UNREACHABLE}\n* {consultation.NO_MEMORY}"
    assert consultation.classify(quoted) == "delivered"
    assert consultation.classify(f"title\n{consultation.UNREACHABLE}; since noon") == "failed"
    assert consultation.classify(f"title\n{consultation.NO_MEMORY}") == "empty"


@pytest.mark.feature("connector-brain-counted")
def test_a_binding_names_the_task_row_and_reads_no_ledger_without_both_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tests.swarm_ledger import legacy_page

    row = {"id": "t-one", "title": "One", "claim_generation": 2}
    legacy_page.store(tmp_path, "rig", {"tasks": [row]})
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    monkeypatch.setattr(project_cache, "namespace", lambda: Namespace("installation", "a-brain"))
    assert consultation.binding("rig", "t-one") == brain.bind("t-one", row, "a-brain")
    assert consultation.binding("rig", "t-gone") == {}
    monkeypatch.setattr(brain, "task_row", lambda *_: pytest.fail("read a ledger without a swarm task"))
    assert [consultation.binding(*names) for names in (("rig", None), (None, "t-one"), ("", ""))] == [{}, {}, {}]


@pytest.mark.parametrize("project", ["", "unknown"])
def test_b_runtime_observations_skip_unattributed_projects(world, monkeypatch, project):
    metrics, grant, _, _, path, namespace = world
    monkeypatch.setattr(consultation, "runtime_namespace", lambda: replace(namespace, project=project))
    consultation.emit(grant.principal, "unknown", delivery())
    assert not path.exists()
    assert metrics.events(grant) == []


@pytest.mark.parametrize("resolved", [True, False])
def test_a_runtime_namespace_uses_verified_project_and_selected_brain(monkeypatch, resolved):
    from types import SimpleNamespace

    from hooks.context import project_identity

    namespace = Namespace("installation", "selected-brain", "cached-project")
    monkeypatch.setattr(project_cache, "namespace", lambda: namespace)
    calls = []

    def resolve(path):
        calls.append(path)
        return SimpleNamespace(project_id="verified-project") if resolved else None

    monkeypatch.setattr(project_identity, "resolve_project", resolve)
    actual = consultation.runtime_namespace()
    assert calls == [consultation.os.getcwd()]
    assert actual == replace(namespace, project="verified-project" if resolved else "unknown")


def post_tool_use(monkeypatch, payload):
    from hooks import hook_manager
    from hooks.context import swarm_heartbeat

    monkeypatch.setattr(swarm_heartbeat, "outcome", lambda payload: None)
    hook_manager._swarm_outcome(payload)


@pytest.mark.parametrize(
    "tool,response,retrieval",
    [
        ("mcp__agentibrain__kb_search", {"results": ["private lesson body"]}, "delivered"),
        ("mcp__brain__brain_search_arcs", "private arc body", "delivered"),
        ("mcp__agentibrain__kb_brief", "", "empty"),
    ],
)
def test_a_brain_search_through_the_hook_records_one_search_observation(world, monkeypatch, tool, response, retrieval):
    metrics, grant, _, _, _, _ = world
    post_tool_use(
        monkeypatch,
        {
            "session_id": grant.principal,
            "tool_name": tool,
            "tool_input": {"query": "private prompt words"},
            "tool_response": response,
        },
    )
    rows = metrics.events(grant)
    assert len(rows) == 1
    row = rows[0]
    text = response if isinstance(response, str) else json.dumps(response)
    assert {name: row[name] for name in ("kind", "purpose", "target", "delivery", "retrieval", "pack_bytes")} == {
        "kind": "delivery",
        "purpose": "search",
        "target": "claude",
        "delivery": "delivered",
        "retrieval": retrieval,
        "pack_bytes": len(text.encode()),
    }
    stored = json.dumps(rows)
    assert "private" not in stored
    assert "fixture-task" not in stored


@pytest.mark.parametrize(
    "tool", ["Bash", "mcp__agentihooks__recall_search", "kb_search", "mcp__agentibrain__kb_search_extra"]
)
def test_b_other_tools_record_no_search_observation(world, monkeypatch, tool):
    metrics, grant, _, _, _, _ = world
    post_tool_use(monkeypatch, {"session_id": grant.principal, "tool_name": tool, "tool_response": "result"})
    assert metrics.events(grant) == []


@pytest.mark.feature("brain-proxy-session-parity")
@pytest.mark.parametrize(
    ("tool", "counted"),
    [
        ("kb_search", 1),
        ("kb_brief", 1),
        ("brain_search_arcs", 1),
        ("brain_feed", 0),
        ("status", 0),
        ("refresh", 0),
    ],
)
def test_a_brain_search_through_the_shared_server_is_counted_as_one_through_the_direct_server(
    world: tuple, monkeypatch: pytest.MonkeyPatch, tool: str, counted: int
) -> None:
    metrics, grant, _, _, _, _ = world
    name = f"mcp__agentihooks__brain_{tool}"
    post_tool_use(monkeypatch, {"session_id": grant.principal, "tool_name": name, "tool_response": "result"})
    assert [row["purpose"] for row in metrics.events(grant)] == ["search"] * counted


def test_a_search_reads_tool_output_when_the_target_sends_no_tool_response(world, monkeypatch):
    metrics, grant, _, _, _, _ = world
    post_tool_use(
        monkeypatch,
        {"session_id": grant.principal, "tool_name": "mcp__agentibrain__kb_search", "tool_output": "eleven char"},
    )
    assert [(row["purpose"], row["pack_bytes"]) for row in metrics.events(grant)] == [("search", 11)]


def test_a_search_after_a_delivery_carries_the_session_receipt(world, monkeypatch):
    metrics, grant, _, _, _, _ = world
    consultation.connector(grant.principal, "context", "refresh")
    post_tool_use(
        monkeypatch, {"session_id": grant.principal, "tool_name": "mcp__agentibrain__kb_search", "tool_response": "hit"}
    )
    delivered, searched = metrics.events(grant)
    assert searched["purpose"] == "search"
    assert searched["context"] == delivered["context"]
    assert searched["receipt_age_seconds"] == 0


@pytest.mark.parametrize("unset", ["AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK"])
def test_b_search_outside_a_swarm_task_records_nothing(world, monkeypatch, unset):
    metrics, grant, _, _, _, _ = world
    monkeypatch.delenv(unset)
    consultation.search(
        {"session_id": grant.principal, "tool_name": "mcp__agentibrain__kb_search", "tool_response": "result"}
    )
    assert metrics.events(grant) == []


def test_a_session_start_delivery_keeps_task_transition_purpose(world):
    metrics, grant, _, _, _, _ = world
    consultation.connector(grant.principal, "context", "task_transition")
    assert [row["purpose"] for row in metrics.events(grant)] == ["task_transition"]
