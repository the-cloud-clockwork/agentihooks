import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"
sys.path.insert(0, str(SCRIPTS))
from scripts.inbox.seats import seat_address  # noqa: E402
from scripts.inbox.store import InboxStore  # noqa: E402
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig  # noqa: E402
from scripts.swarm_ledger import (  # noqa: E402
    api_service,
    ledger,
    ledger_server,
    new_ledger,
)
from scripts.swarm_ledger import ledger_alerts as alerts_module  # noqa: E402
from scripts.swarm_ledger import ledger_core as core  # noqa: E402
from tests.swarm_ledger import legacy_page  # noqa: E402
from tests.swarm_ledger.ledger_page import page_source  # noqa: E402

ledger_alerts: Any = alerts_module
SLUG = "alerts-2026-01-01"
LONG = " ".join(["word"] * 120)
SIZE_TEXT = "phase {} description has 120 words, limit 100"


def sync(ops=None):
    return core.sync(SLUG, ops=ops)


def make_ledger(description="d"):
    content = {
        "title": "Demo",
        "overview": "o",
        "sources": [],
        "phases": [{"title": "one", "description": description}],
    }
    html_path, json_path = legacy_page.paths(SLUG, core)
    core.LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    json_path.unlink(missing_ok=True)
    state, _ = sync()
    return state


def refuse_a_plan():
    taken = {"op": "phase_append", "id": "plan", "by": "master", "phases": [{"phase": "p1", "title": "Taken"}]}
    return sync(ops=[taken])[0]


@pytest.fixture
def inbox(monkeypatch):
    from tests.store_double import StoreDouble

    box = InboxStore(StoreDouble())
    RedisStore(box.redis).create(SwarmConfig(SLUG, "/repo", 1, 0))
    monkeypatch.setattr("scripts.inbox.store.connect", lambda environ=None: box)
    return box


def test_a_size_warning_becomes_one_open_alert_for_the_master():
    state = make_ledger(LONG)
    phase = state["phases"][0]["id"]
    state, _ = sync()
    [alert] = state["alerts"]
    assert alert["text"] == SIZE_TEXT.format(phase)
    assert (alert["source"], alert["target"], alert["state"]) == ("size", "master", "open")
    assert alert["id"] == f"al-{alert['rev']}-0" and alert["rev"] == 1
    assert isinstance(alert["at"], int) and alert["at"] > 0


def test_a_ledger_without_warnings_raises_no_alert():
    assert make_ledger()["alerts"] == []


def test_a_sync_refusal_becomes_an_alert_for_the_writer():
    make_ledger()
    state = refuse_a_plan()
    [alert] = state["alerts"]
    assert (alert["source"], alert["target"], alert["state"]) == ("sync", "master", "open")
    assert alert["text"] in state["_meta"]["warnings"]


def test_a_closed_alert_stays_closed_while_its_warning_lasts():
    state = make_ledger(LONG)
    alert = state["alerts"][0]["id"]
    sync(ops=[{"op": "alert_close", "id": "x1", "target": alert, "outcome": "Phase trimmed later"}])
    state, _ = sync()
    assert [a["state"] for a in state["alerts"]] == ["done"]


def test_claim_records_the_claimant_and_close_records_the_outcome():
    state = make_ledger(LONG)
    alert = state["alerts"][0]["id"]
    state, rejected = sync(ops=[{"op": "alert_claim", "id": "k1", "target": alert, "by": "boss"}])
    assert rejected == []
    assert (state["alerts"][0]["state"], state["alerts"][0]["claimed_by"]) == ("claimed", "boss")
    state, rejected = core.sync(
        SLUG, ops=[{"op": "alert_close", "id": "k2", "target": alert, "outcome": "Shortened the phase"}]
    )
    assert rejected == []
    closed = state["alerts"][0]
    assert (closed["state"], closed["outcome"], closed["closed_by"]) == ("done", "Shortened the phase", "operator")
    assert closed["claimed_by"] == "boss"


def test_a_claimed_alert_cannot_be_taken_by_another_claimant():
    state = make_ledger(LONG)
    alert = state["alerts"][0]["id"]
    sync(ops=[{"op": "alert_claim", "id": "k1", "target": alert, "by": "boss"}])
    state, rejected = sync(ops=[{"op": "alert_claim", "id": "k2", "target": alert}])
    assert rejected == ["k2"]
    assert state["alerts"][0]["claimed_by"] == "boss"


@pytest.mark.parametrize(
    "op",
    [
        {"op": "alert_close", "id": "z", "target": "al-1-0"},
        {"op": "alert_close", "id": "z", "target": "al-1-0", "outcome": "  "},
        {"op": "alert_claim", "id": "z"},
        {"op": "alert_claim", "id": "z", "target": "al-1-0", "text": "extra"},
    ],
)
def test_malformed_alert_ops_are_refused(op):
    with pytest.raises(ValueError):
        ledger_alerts.check(op)


def test_each_new_alert_reaches_its_target_inbox_once(inbox):
    state = make_ledger(LONG)
    master = seat_address(SLUG, MASTER)
    api_service.deliver_alerts(SLUG, state)
    api_service.deliver_alerts(SLUG, state)
    [item] = inbox.inbox(master)
    assert state["alerts"][0]["id"] in item.text and state["alerts"][0]["text"] in item.text
    assert item.sender == ledger_alerts.SENDER


def test_a_refusal_without_a_live_writer_reaches_the_master_inbox(inbox):
    make_ledger()
    state = refuse_a_plan()
    api_service.deliver_alerts(SLUG, state)
    [item] = inbox.inbox(seat_address(SLUG, MASTER))
    assert state["alerts"][0]["text"] in item.text


def test_the_page_header_renders_no_ledger_warnings():
    page = page_source()
    assert "meta.warnings" not in page


def test_the_cli_claims_and_closes_an_alert_as_its_caller(monkeypatch):
    sent = []
    monkeypatch.setattr(ledger, "call", lambda slug, ops=None: sent.extend(ops or []) or {})
    for argv in (["alert", "claim", "al-1-0"], ["alert", "close", "al-1-0", "Trimmed the phase"]):
        ledger.cmd_alert(ledger.build_parser().parse_args(["--slug", SLUG, "--as", "boss", *argv]))
    assert [(o["op"], o["target"], o["by"], o.get("outcome")) for o in sent] == [
        ("alert_claim", "al-1-0", "boss", None),
        ("alert_close", "al-1-0", "boss", "Trimmed the phase"),
    ]
    for op in sent:
        ledger_alerts.check(op)
    with pytest.raises(SystemExit):
        ledger.cmd_alert(ledger.build_parser().parse_args(["--slug", SLUG, "--as", "boss", "alert", "close", "al-1-0"]))


def test_the_cli_lists_only_open_and_claimed_alerts(monkeypatch, capsys):
    rows = [{"id": "a", "state": "open"}, {"id": "b", "state": "claimed"}, {"id": "c", "state": "done"}]
    asked = []
    monkeypatch.setattr(ledger, "call", lambda slug, ops=None: asked.append(slug) or {"alerts": rows})
    ledger.cmd_alert(ledger.build_parser().parse_args(["--slug", SLUG, "--as", "boss", "alert", "list"]))
    assert asked == [SLUG]
    assert capsys.readouterr().out == json.dumps(rows[:2], indent=2) + "\n"


def test_the_cli_prints_the_alert_and_the_action_it_took(monkeypatch, capsys):
    monkeypatch.setattr(ledger, "call", lambda slug, ops=None: {})
    for argv in (["alert", "claim", "al-1-0"], ["alert", "close", "al-1-0", "Trimmed"]):
        ledger.cmd_alert(ledger.build_parser().parse_args(["--slug", SLUG, "--as", "boss", *argv]))
    assert capsys.readouterr().out.splitlines() == [
        '{"alert": "al-1-0", "action": "claim"}',
        '{"alert": "al-1-0", "action": "close"}',
    ]


def test_the_cli_refuses_an_unknown_alert_action():
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args(["--slug", SLUG, "--as", "boss", "alert", "reopen", "al-1-0"])


def test_the_cli_refuses_a_claim_without_an_id_or_with_an_outcome():
    for argv in (["alert", "claim"], ["alert", "claim", "al-1-0", "why"]):
        with pytest.raises(SystemExit) as stopped:
            ledger.cmd_alert(ledger.build_parser().parse_args(["--slug", SLUG, "--as", "boss", *argv]))
        assert stopped.value.code == 'alert claim needs ID; alert close needs ID and "OUTCOME"'


def test_claim_and_close_are_recorded_as_events_by_their_author():
    state = make_ledger(LONG)
    alert = state["alerts"][0]["id"]
    sync(ops=[{"op": "alert_claim", "id": "k1", "target": alert, "by": "boss"}])
    state, _ = sync(ops=[{"op": "alert_close", "id": "k2", "target": alert, "outcome": " Trimmed "}])
    events = [(e["by"], e["kind"], e["target"], e["text"]) for e in state["_meta"]["events"][-2:]]
    assert events == [
        ("boss", "alert claimed", f"alerts/{alert}", state["alerts"][0]["text"]),
        ("operator", "alert closed", f"alerts/{alert}", "Trimmed"),
    ]
    assert state["alerts"][0]["outcome"] == "Trimmed"
    assert state["alerts"][0]["claimed_at"] > 0 and state["alerts"][0]["closed_at"] > 0


def test_a_repeat_claim_by_the_holder_is_accepted_and_unknown_or_closed_alerts_refuse():
    state = make_ledger(LONG)
    alert = state["alerts"][0]["id"]
    sync(ops=[{"op": "alert_claim", "id": "k1", "target": alert, "by": "boss"}])
    _, rejected = sync(ops=[{"op": "alert_claim", "id": "k2", "target": alert, "by": "boss"}])
    assert rejected == []
    sync(ops=[{"op": "alert_close", "id": "k3", "target": alert, "outcome": "Done"}])
    _, rejected = sync(
        ops=[
            {"op": "alert_claim", "id": "k4", "target": alert},
            {"op": "alert_close", "id": "k5", "target": "al-9-9", "outcome": "Done"},
        ]
    )
    assert rejected == ["k4", "k5"]


@pytest.mark.parametrize(
    "op, says",
    [
        ({"op": "alert_claim", "id": "z", "target": ""}, "alert_claim takes target, an alert id, and an optional by"),
        ({"op": "alert_claim", "id": "z", "target": "a", "by": " "}, "alert_claim by must be a name"),
        ({"op": "alert_claim", "id": "z", "target": "a", "by": 7}, "alert_claim by must be a name"),
        (
            {"op": "alert_close", "id": "z", "target": "a", "outcome": "x" * 2001},
            "alert_close needs an outcome of up to 2000 characters",
        ),
    ],
)
def test_alert_op_refusals_name_what_is_wrong(op, says):
    with pytest.raises(ValueError) as caught:
        ledger_alerts.check(op)
    assert str(caught.value) == says


def test_an_outcome_of_the_full_length_is_accepted():
    ledger_alerts.check({"op": "alert_close", "id": "z", "target": "a", "outcome": "x" * 2000, "by": "boss"})


def test_only_the_newest_done_alerts_are_kept():
    done = [{"id": f"d{i}", "text": f"t{i}", "state": "done"} for i in range(202)]
    doc = {"alerts": [*done, {"id": "o", "text": "open", "state": "open"}]}
    ledger_alerts.derive(doc, SimpleNamespace(rev=3, at=1, dirty=False), [], [])
    assert [a["id"] for a in doc["alerts"]] == [f"d{i}" for i in range(2, 202)] + ["o"]


def derived(rows, raised, before):
    doc, ctx = {"alerts": rows}, SimpleNamespace(rev=7, at=1, dirty=False)
    ledger_alerts.derive(doc, ctx, raised, before)
    return [(a["text"], a["state"]) for a in doc["alerts"]], ctx.dirty


def test_an_open_text_is_not_raised_twice_and_a_closed_one_returns_after_its_warning_cleared():
    rows = [{"id": "o", "text": "x", "state": "open"}, {"id": "d", "text": "y", "state": "done"}]
    found, dirty = derived(rows, [("sync", "x"), ("sync", "y")], [])
    assert found == [("x", "open"), ("y", "done"), ("y", "open")] and dirty is True


def test_warnings_already_known_before_the_first_alert_still_become_alerts():
    assert derived([], [("size", "x")], ["x"]) == ([("x", "open")], True)


def test_one_warning_found_twice_in_a_sync_raises_one_alert():
    assert derived([], [("sync", "x"), ("sync", "x")], []) == ([("x", "open")], True)


def test_a_skipped_warning_does_not_stop_the_ones_after_it():
    rows = [{"id": "o", "text": "x", "state": "open"}]
    assert derived(rows, [("sync", "x"), ("sync", "z")], [])[0] == [("x", "open"), ("z", "open")]


def test_nothing_new_leaves_the_sync_clean():
    assert derived([{"id": "o", "text": "x", "state": "open"}], [("sync", "x")], ["x"])[1] is False


def test_an_alert_op_on_a_ledger_without_alerts_is_refused() -> None:
    op = {"op": "alert_claim", "id": "k", "target": "al-1-0"}
    assert ledger_alerts.apply({}, op, SimpleNamespace(at=1, refused=[])) is False


def test_the_alert_message_names_the_alert_and_how_to_claim_and_close_it():
    alert = {"id": "al-4-0", "source": "size", "text": "phase p1 description has 120 words, limit 100"}
    assert ledger_alerts.message("demo", alert) == (
        "On ledger demo: alert al-4-0 (size): phase p1 description has 120 words, limit 100. Claim it with "
        "agentihooks ledger --slug demo --as <you> alert claim al-4-0, then close it with alert close "
        'al-4-0 "<outcome>". Autonomy unknown. Triage it: resolve it if the call is yours, else leave it for the operator.'
    )


def test_the_alert_message_at_full_autonomy_names_the_next_protocol_step():
    alert = {"id": "al-4-0", "source": "sync", "text": "refused", "item": "tasks/t1"}
    assert ledger_alerts.message("demo", alert, "full").endswith(
        "Autonomy full: take the decision yourself, with no question to the operator. On a blocker, the next protocol "
        'step is to attempt 1 of 2: agentihooks swarm demo resolve attempt tasks/t1 --tried "<what you tried>" '
        '--command "<the command run>" --output "<its output>".'
    )


def test_the_alert_message_reads_the_step_from_the_item_record():
    alert = {"id": "al-4-0", "source": "sync", "text": "refused", "item": "tasks/t1"}
    blocker = {"attempts": [{"after_critic": False}] * 2, "critic": None, "escalation": None}
    doc = {"tasks": [{"id": "t1", "blocker": blocker}]}
    assert ledger_alerts.message("demo", alert, "full", doc).endswith(
        "launch the blind critic: agentihooks swarm demo resolve critic tasks/t1."
    )


def test_delivery_marks_each_alert_sent_for_thirty_days_and_skips_claimed_and_sent_ones(inbox):
    claimed = {"id": "al-5-0", "text": "t", "source": "size", "target": "master", "state": "claimed", "rev": 5}
    sent_before = {**claimed, "id": "al-5-1", "state": "open"}
    fresh = {**claimed, "id": "al-5-2", "state": "open"}
    ledger_alerts.deliver(inbox, SLUG, [sent_before], 5, "master@x")
    sent = ledger_alerts.deliver(inbox, SLUG, [claimed, sent_before, fresh], 5, "master@x")
    assert [(item.address, item.text) for item in sent] == [("master@x", ledger_alerts.message(SLUG, fresh))]
    key = inbox.key("alert-sent", SLUG, "al-5-2")
    assert inbox.redis.ttl(key) == 30 * 24 * 3600 and inbox.redis.get(key) == "1"


def test_alerts_from_an_earlier_sync_are_not_sent_again(inbox, capsys):
    make_ledger(LONG)
    state, _ = sync(ops=[{"op": "add", "thread": "notes", "id": "n1", "text": "Later note"}])
    assert api_service.deliver_alerts(SLUG, state) == []
    assert inbox.inbox(seat_address(SLUG, MASTER)) == []
    assert capsys.readouterr().err == ""


def test_a_finished_master_is_not_the_alert_address(inbox):
    RedisStore(inbox.redis).put_agent(
        SLUG, AgentRecord(name="master@old", lane=MASTER, task="", state="finished", seat="old-seat")
    )
    state = make_ledger(LONG)
    api_service.deliver_alerts(SLUG, state)
    assert len(inbox.inbox(seat_address(SLUG, MASTER))) == 1
    assert inbox.inbox("old-seat") == []


def test_an_unreachable_inbox_leaves_the_write_standing(monkeypatch, capsys):
    def refuse(environ=None):
        raise RuntimeError("no redis")

    monkeypatch.setattr("scripts.inbox.store.connect", refuse)
    state = make_ledger(LONG)
    assert api_service.deliver_alerts(SLUG, state) == []
    assert capsys.readouterr().err == f"alert delivery for {SLUG}: no redis\n"


def test_the_server_reply_delivers_new_alerts(inbox):
    make_ledger()
    handler = api_service.WriteHandler.__new__(api_service.WriteHandler)
    handler.path = f"/api/{SLUG}?view=agent"
    handler.send = lambda code, body, ctype: None
    taken = {"op": "phase_append", "id": "plan", "by": "master", "phases": [{"phase": "p1", "title": "Taken"}]}
    handler.reply_state(SLUG, ops=[taken])
    [item] = inbox.inbox(seat_address(SLUG, MASTER))
    assert "phase id p1 is already taken" in item.text


def test_versioned_write_delivers_alert_once(inbox):
    from scripts.swarm_ledger.api import mutations, resources

    state = make_ledger()
    op = {"op": "phase_append", "id": "plan", "by": "master", "phases": [{"phase": "p1", "title": "Taken"}]}
    payload = {
        "operation_id": "refused-plan",
        "ops": [op],
        "guards": {"phases": resources.resource_revision(state, "phases")},
    }
    mutations.apply(api_service.services(), SLUG, "", payload)
    mutations.apply(api_service.services(), SLUG, "", payload)
    items = inbox.inbox("master") + inbox.inbox(seat_address(SLUG, MASTER)) + inbox.inbox("operator")
    assert len(items) == 1
    assert "phase id p1 is already taken" in items[0].text


@pytest.mark.parametrize("seat", [seat_address(SLUG, "eng-1"), ""])
def test_refusal_reaches_writer_seat_or_agent(inbox, seat):
    make_ledger()
    writer = "writer"
    store = RedisStore(inbox.redis)
    store.put_agent(SLUG, AgentRecord(name=writer, lane="eng", task="", seat=seat, state="working"))
    state, rejected = sync(
        [{"op": "phase_append", "id": "refusal", "by": writer, "phases": [{"phase": "p1", "title": "Taken"}]}]
    )
    assert rejected == ["refusal"]
    api_service.deliver_alerts(SLUG, state)
    address = seat or writer
    assert len(inbox.inbox(address)) == 1
    assert inbox.inbox("operator") == []
    assert state["alerts"][0]["writer"] == writer


@pytest.mark.parametrize("finished", [False, True])
def test_missing_or_finished_writer_falls_back_to_master(inbox, finished):
    make_ledger()
    if finished:
        RedisStore(inbox.redis).put_agent(
            SLUG, AgentRecord(name="writer", lane="eng", task="", state="finished", seat="eng-1")
        )
    state, _ = sync(
        [{"op": "phase_append", "id": "refusal", "by": "writer", "phases": [{"phase": "p1", "title": "Taken"}]}]
    )
    api_service.deliver_alerts(SLUG, state)
    assert len(inbox.inbox(seat_address(SLUG, MASTER))) == 1
    assert inbox.inbox("writer") == []
    assert inbox.inbox("operator") == []


def test_successful_retry_closes_only_same_writer_and_item():
    make_ledger()
    refused = {"op": "phase_append", "id": "refusal", "by": "writer", "phases": [{"phase": "p1", "title": "Taken"}]}
    state, _ = sync([refused])
    alert_id = state["alerts"][0]["id"]
    sync([{"op": "phase_append", "id": "other", "by": "other", "phases": [{"phase": "p2", "title": "Second"}]}])
    state, _ = sync(
        [{"op": "phase_append", "id": "retry", "by": "writer", "phases": [{"phase": "p3", "title": "Third"}]}]
    )
    alert = next(a for a in state["alerts"] if a["id"] == alert_id)
    assert alert["state"] == "done"
    assert alert["outcome"] == "The writer succeeded on the same item."
    assert alert["closed_by"] == "writer"
    assert any(e["kind"] == "alert closed" for e in state["_meta"]["events"])


def test_refusal_expires_one_hour_after_last_repeat(monkeypatch):
    make_ledger()
    clock = [10000000]
    monkeypatch.setattr(core, "now_ms", lambda: clock[0])
    op = {"op": "phase_append", "id": "refusal", "by": "writer", "phases": [{"phase": "p1", "title": "Taken"}]}
    state, _ = sync([op])
    alert_id = state["alerts"][0]["id"]
    clock[0] += 3599999
    state, _ = sync([op])
    assert len(state["alerts"]) == 1
    clock[0] += 3599999
    state, _ = sync()
    assert state["alerts"][0]["state"] == "open"
    clock[0] += 1
    state, _ = sync()
    alert = next(a for a in state["alerts"] if a["id"] == alert_id)
    assert alert["state"] == "done"
    assert alert["outcome"] == "No repeat refusal for one hour."


def test_server_sweep_expires_refusals_without_a_new_write(monkeypatch):
    make_ledger()
    state = refuse_a_plan()
    monkeypatch.setattr(core, "now_ms", lambda: state["alerts"][0]["at"] + 3600000)
    api_service.expire_alerts()
    state = ledger_server.repository.get_document(SLUG)
    assert state["alerts"][0]["state"] == "done"
    assert state["alerts"][0]["outcome"] == "No repeat refusal for one hour."


def test_successful_retry_in_one_batch_closes_new_refusal():
    make_ledger()
    state, _ = sync(
        [
            {"op": "phase_append", "id": "bad", "by": "writer", "phases": [{"phase": "p1", "title": "Taken"}]},
            {"op": "phase_append", "id": "good", "by": "writer", "phases": [{"phase": "p2", "title": "New"}]},
        ]
    )
    assert state["alerts"][0]["state"] == "done"


def test_refusal_and_retry_share_a_resolved_writer(monkeypatch):
    monkeypatch.setattr("scripts.swarm.naming.resolve_name", lambda name: "writer" if name == "alias" else name)
    make_ledger()
    state, _ = sync([{"op": "phase_append", "id": "bad", "by": "alias", "phases": [{"phase": "p1", "title": "Taken"}]}])
    assert state["alerts"][0]["writer"] == "writer"
    state, _ = sync([{"op": "phase_append", "id": "good", "by": "writer", "phases": [{"phase": "p2", "title": "New"}]}])
    assert state["alerts"][0]["state"] == "done"


@pytest.mark.parametrize(
    "shape, expected",
    [
        ({"op": "task_add", "task": "t1"}, "tasks/t1"),
        ({"op": "task_update", "item": "tasks/t1"}, "tasks/t1"),
        ({"op": "add", "thread": "notes"}, "notes"),
        ({"op": "alert_claim", "target": "al-one"}, "al-one"),
        ({"op": "phase_append"}, "phase_append"),
    ],
)
def test_repository_refusal_preserves_item_and_recovery_event(monkeypatch, shape, expected):
    from scripts.swarm_ledger.repository import mutation

    state = make_ledger()
    clock = [10000000]
    monkeypatch.setattr(core, "now_ms", lambda: clock[0])
    op = {**shape, "id": "bad", "by": "writer"}

    def refuse(doc, op, ctx, apply_op):
        ctx.refused.append("Write refused.")
        return False

    rejected, _ = mutation.apply(SLUG, state, core, ops=[op], gate=SimpleNamespace(apply=refuse))
    assert rejected == ["bad"]
    [alert] = state["alerts"]
    assert (alert["writer"], alert["item"], alert["text"]) == ("writer", expected, "Write refused.")
    clock[0] += 1
    rejected, _ = mutation.apply(
        SLUG, state, core, ops=[{**op, "id": "good"}], gate=SimpleNamespace(apply=lambda *args: True)
    )
    assert rejected == []
    assert alert["state"] == "done"
    assert alert["closed_at"] == 10000001
    [event] = [e for e in state["_meta"]["events"] if e["kind"] == "alert closed"]
    assert (event["by"], event["target"], event["text"]) == (
        "writer",
        f"alerts/{alert['id']}",
        "The writer succeeded on the same item.",
    )
    mutation.apply(SLUG, state, core, ops=[{**op, "id": "again"}], gate=SimpleNamespace(apply=refuse))
    assert [a["state"] for a in state["alerts"]] == ["done", "open"]


def test_repository_recovery_tolerates_an_older_ledger_without_alerts():
    from scripts.swarm_ledger.repository import mutation

    state = make_ledger()
    state.pop("alerts")
    expected_keys = {*state, "alerts"}
    mutation.apply(SLUG, state, core, ops=[{"op": "join", "id": "joined", "by": "writer"}])
    assert state["alerts"] == []
    assert set(state) == expected_keys


def test_quiet_expiry_uses_original_time_for_an_older_refusal(monkeypatch):
    from scripts.swarm_ledger.repository import mutation

    state = make_ledger()
    state, _ = sync(
        [{"op": "phase_append", "id": "bad", "by": "writer", "phases": [{"phase": "p1", "title": "Taken"}]}]
    )
    alert = state["alerts"][0]
    alert.pop("last_refused_at")
    clock = alert["at"] + 3600000
    monkeypatch.setattr(core, "now_ms", lambda: clock)
    mutation.apply(SLUG, state, core)
    assert alert["state"] == "done"
    assert alert["closed_at"] == clock
    assert alert["closed_by"] == "writer"


def test_server_sweep_tolerates_an_older_ledger_without_alerts(monkeypatch):
    state = make_ledger()
    state.pop("alerts")
    monkeypatch.setattr(ledger_server.repository, "read", lambda slug, *keys: state)
    api_service.expire_alerts()
    assert "alerts" not in state


def test_same_refusal_text_has_distinct_writers_and_items():
    from scripts.swarm_ledger.repository import mutation

    state = make_ledger()

    def refuse(doc, op, ctx, apply_op):
        ctx.refused.append("Write refused.")
        return False

    ops = [
        {"op": "task_update", "id": "one", "by": "writer", "item": "tasks/t1"},
        {"op": "task_update", "id": "two", "by": "other", "item": "tasks/t1"},
        {"op": "task_update", "id": "three", "by": "writer", "item": "tasks/t2"},
    ]
    mutation.apply(SLUG, state, core, ops=ops, gate=SimpleNamespace(apply=refuse))
    assert len(state["alerts"]) == 3
    mutation.apply(SLUG, state, core, ops=[{**ops[0], "id": "retry"}], gate=SimpleNamespace(apply=lambda *args: True))
    assert [a["state"] for a in state["alerts"]] == ["done", "open", "open"]


def test_a_repeated_refusal_persists_its_new_deadline(monkeypatch):
    clock = [10000000]
    monkeypatch.setattr(core, "now_ms", lambda: clock[0])
    make_ledger()
    op = {"op": "phase_append", "id": "bad", "by": "writer", "phases": [{"phase": "p1", "title": "Taken"}]}
    state, _ = sync([op])
    rev = state["_meta"]["rev"]
    clock[0] += 1000
    sync([op])
    stored = ledger_server.repository.get_document(SLUG)
    assert stored["alerts"][0]["last_refused_at"] == 10001000
    assert stored["_meta"]["rev"] == rev + 1


@pytest.mark.parametrize("refused", [False, True])
def test_write_with_fifty_alerts_resolves_a_bounded_number_of_names(inbox, monkeypatch, refused):
    from scripts.swarm_ledger.api import mutations

    make_ledger()
    state, _ = sync([{"op": "join", "id": "joined", "by": "writer"}])
    if refused:
        state, _ = sync(
            [{"op": "task_add", "id": "seed", "by": "swarm", "task": "t1", "title": "Proof", "lane": "eng"}]
        )
    state["alerts"] = [
        {
            "id": f"old-{n}",
            "text": f"Earlier refusal {n}",
            "source": "sync",
            "target": "operator",
            "state": "open",
            "at": core.now_ms(),
            "rev": state["_meta"]["rev"],
        }
        for n in range(50)
    ]
    ledger_server.repository.import_document(SLUG, state, replace=True)

    resolved = []

    def counted_name(name):
        resolved.append(name)
        return name

    monkeypatch.setattr("scripts.swarm.naming.resolve_name", counted_name)
    monkeypatch.setattr(inbox.names, "resolve", counted_name)
    op = {"op": "ack", "id": "one", "by": "writer", "rev": state["_meta"]["rev"]}
    if refused:
        op = {"op": "task_add", "id": "one", "by": "writer", "task": "t1", "title": "Proof", "lane": "eng"}
    reply = mutations.apply(api_service.services(), SLUG, "", {"operation_id": "timed", "ops": [op], "guards": {}})
    assert reply["rejected"] == (["one"] if refused else [])
    assert len(resolved) <= (4 if refused else 2), resolved


def test_operation_author_is_resolved_once_per_write(monkeypatch):
    make_ledger()
    calls = []

    def resolve(name):
        calls.append(name)
        return "writer" if name == "alias" else name

    monkeypatch.setattr("scripts.swarm.naming.resolve_name", resolve)
    state, _ = sync(
        [
            {"op": "join", "id": "joined", "by": "alias"},
            {"op": "ack", "id": "acknowledged", "by": "writer", "rev": 1},
        ]
    )
    assert calls == ["alias"]
    assert "writer" in state["_meta"]["members"]
    sync([{"op": "ack", "id": "again", "by": "writer", "rev": 1}])
    assert calls == ["alias", "writer"]


def raise_promotion(op_id, text="Dev promotion is red"):
    return {"op": "alert_raise", "id": op_id, "by": "swarm", "source": "promotion", "text": text}


def test_a_raised_promotion_alert_opens_one_alert_for_the_master():
    make_ledger()
    state, rejected = sync(ops=[raise_promotion("r1", "  Dev promotion is red  ")])
    assert rejected == []
    [alert] = state["alerts"]
    assert (alert["source"], alert["target"], alert["state"], alert["text"]) == (
        "promotion",
        "master",
        "open",
        "Dev promotion is red",
    )
    assert alert["id"] == f"al-{alert['rev']}-0"


def test_a_second_promotion_raise_while_one_is_live_adds_none_and_one_after_its_close_does():
    make_ledger()
    sync(ops=[raise_promotion("r1")])
    state, rejected = sync(ops=[raise_promotion("r2", "Dev promotion is red again")])
    assert rejected == [] and len(state["alerts"]) == 1
    alert = state["alerts"][0]["id"]
    sync(ops=[{"op": "alert_close", "id": "c1", "target": alert, "outcome": "Dev passed", "by": "swarm"}])
    state, _ = sync(ops=[raise_promotion("r3")])
    assert [(a["state"], a["text"]) for a in state["alerts"]] == [
        ("done", "Dev promotion is red"),
        ("open", "Dev promotion is red"),
    ]


def test_a_raise_on_a_ledger_without_alerts_starts_the_list():
    doc, ctx = {}, SimpleNamespace(rev=4, at=9, dirty=False)
    assert ledger_alerts.apply(doc, raise_promotion("r1"), ctx) is True
    assert doc["alerts"] == [
        {
            "id": "al-4-0",
            "text": "Dev promotion is red",
            "source": "promotion",
            "target": "master",
            "state": "open",
            "at": 9,
            "rev": 4,
        }
    ]
    assert ctx.dirty is True


def test_the_api_routes_an_alert_raise_to_the_alerts_resource():
    from scripts.swarm_ledger.api import schemas

    op = raise_promotion("r1")
    assert schemas.target(op) == "alerts"
    assert schemas.mismatched_field(schemas.operation_schema("alert_raise"), op) is None


def test_a_live_alert_of_another_source_does_not_hold_a_promotion_raise():
    make_ledger(LONG)
    state, _ = sync(ops=[raise_promotion("r1")])
    assert [a["source"] for a in state["alerts"]] == ["size", "promotion"]


def test_a_raised_release_alert_opens_one_alert_for_the_master():
    make_ledger()
    state, rejected = sync(ops=[{**raise_promotion("r1", "Release tag lookup failed"), "source": "release"}])
    assert rejected == []
    assert [(a["source"], a["target"], a["state"]) for a in state["alerts"]] == [("release", "master", "open")]


@pytest.mark.feature("swarm-autoscaler-scale-up-alert")
def test_a_raised_autoscaler_alert_opens_one_alert_for_the_master() -> None:
    make_ledger()
    text = "Cluster autoscaler node group pool has 2 failed scale ups in a row"
    state, rejected = sync(ops=[{**raise_promotion("r1", text), "source": "autoscaler"}])
    assert rejected == []
    assert [(a["source"], a["target"], a["state"], a["text"]) for a in state["alerts"]] == [
        ("autoscaler", "master", "open", text)
    ]


RAISE_REFUSED = (
    "alert_raise takes by, a source among ('promotion', 'release', 'seat', 'spawn', 'merge', 'inbox', 'setup', "
    "'autoscaler', 'slave'), a text of up to 2000 characters and, for inbox and setup and slave, an item"
)


@pytest.mark.parametrize(
    "op",
    [
        {"op": "alert_raise", "id": "z", "by": "swarm", "source": "size", "text": "t"},
        {"op": "alert_raise", "id": "z", "by": "swarm", "source": "promotion", "text": " "},
        {"op": "alert_raise", "id": "z", "by": "swarm", "source": "promotion", "text": "x" * 2001},
        {"op": "alert_raise", "id": "z", "by": "swarm", "source": "promotion", "text": 7},
        {"op": "alert_raise", "id": "z", "source": "promotion", "text": "t"},
        {"op": "alert_raise", "id": "z", "by": " ", "source": "promotion", "text": "t"},
        {"op": "alert_raise", "id": "z", "by": "swarm", "source": "promotion", "text": "t", "target": "a"},
    ],
)
def test_malformed_alert_raises_are_refused(op):
    with pytest.raises(ValueError) as caught:
        ledger_alerts.check(op)
    assert str(caught.value) == RAISE_REFUSED


def test_a_raise_of_the_full_text_length_is_accepted():
    ledger_alerts.check({"op": "alert_raise", "id": "z", "by": "swarm", "source": "promotion", "text": "x" * 2000})


def test_a_raised_promotion_alert_reaches_the_master_inbox(inbox, monkeypatch):
    from scripts.swarm_ledger import ledger_blockers

    monkeypatch.setattr(ledger_blockers, "autonomy", lambda slug: "full" if slug == SLUG else "")
    make_ledger()
    handler = api_service.WriteHandler.__new__(api_service.WriteHandler)
    handler.path = f"/api/{SLUG}?view=agent"
    handler.send = lambda code, body, ctype: None
    handler.reply_state(SLUG, ops=[raise_promotion("r1")])
    [item] = inbox.inbox(seat_address(SLUG, MASTER))
    [alert] = core.sync(SLUG)[0]["alerts"]
    assert item.text == (
        f"On ledger {SLUG}: alert {alert['id']} (promotion): Dev promotion is red. Claim it with agentihooks "
        f"ledger --slug {SLUG} --as <you> alert claim {alert['id']}, then close it with alert close "
        f'{alert["id"]} "<outcome>". Autonomy full: take the decision yourself, with no question to the operator. '
        f"On a blocker, the next protocol step is to attempt 1 of 2: agentihooks swarm {SLUG} resolve attempt "
        '<the item it concerns> --tried "<what you tried>" --command "<the command run>" --output "<its output>".'
    )


def test_a_blocker_step_is_an_item_write():
    from scripts.swarm_ledger.api import schemas

    assert schemas.target({"op": "blocker_attempt", "item": "tasks/t1"}) == "tasks/t1"


def test_alert_delivery_reads_the_step_from_the_ledger_state(inbox, monkeypatch):
    from scripts.swarm_ledger import ledger_blockers

    rendered = []
    monkeypatch.setattr(ledger_blockers, "autonomy", lambda slug: "full")
    alert = {"id": "al-5-0", "source": "sync", "text": "refused", "item": "tasks/t1", "state": "open", "rev": 5}
    alert["target"] = "master"

    def deliver(inbox, slug, alerts, rev, master, since, render):
        rendered.append(render(slug, alert))
        return []

    monkeypatch.setattr(api_service.ledger_alerts, "deliver", deliver)
    blocker = {"attempts": [{}, {}], "critic": None, "escalation": None}
    state = {"_meta": {"rev": 5}, "alerts": [alert], "tasks": [{"id": "t1", "blocker": blocker}]}
    api_service.deliver_alerts(SLUG, state)
    assert rendered[0].endswith(f"launch the blind critic: agentihooks swarm {SLUG} resolve critic tasks/t1.")


def test_alias_operation_stores_the_canonical_author(monkeypatch):
    from scripts.swarm_ledger import ledger_core

    state = make_ledger()
    ctx = ledger_core.Context(state["_meta"], ledger_core.now_ms())
    monkeypatch.setattr("scripts.swarm.naming.resolve_name", lambda name: "writer" if name == "alias" else name)
    assert ledger_core.apply_op(state, {"op": "join", "id": "joined", "by": "alias"}, ctx)
    assert "writer" in ctx.meta["members"]
    assert "alias" not in ctx.meta["members"]


def test_stale_and_claimed_alerts_do_not_need_an_inbox(monkeypatch, capsys):
    def unavailable():
        raise OSError("offline")

    monkeypatch.setattr("scripts.inbox.store.connect", unavailable)
    state = {
        "_meta": {"rev": 2},
        "alerts": [
            {"id": "old", "rev": 1, "state": "open", "target": "master"},
            {"id": "claimed", "rev": 2, "state": "claimed", "target": "master"},
        ],
    }
    assert api_service.deliver_alerts(SLUG, state) == []
    assert capsys.readouterr().err == ""


def test_expiry_waits_one_scan_interval_after_startup(monkeypatch):
    make_ledger()
    state = refuse_a_plan()
    monkeypatch.setattr(core, "now_ms", lambda: state["alerts"][0]["at"] + 3600000)
    monkeypatch.setenv("SWARM_RELOAD", "0")
    sleeps = []

    def tick(interval):
        sleeps.append(interval)
        alert = ledger_server.repository.read(SLUG, "alerts")["alerts"][0]
        if len(sleeps) < 16:
            assert alert["state"] == "open"
        else:
            assert alert["state"] == "done"
            raise InterruptedError("scan observed")

    monkeypatch.setattr(ledger_server, "scheduled_wait", tick)
    with pytest.raises(InterruptedError, match="scan observed"):
        api_service.upkeep(threading.Event(), interval=0)
    assert len(sleeps) == 16


BACKEND_MASTER = f"master-2@{SLUG}"


@pytest.mark.feature("alert-writer-closes-its-sync-alert")
def test_a_backend_master_claims_and_closes_the_sync_alert_its_refused_write_raised() -> None:
    make_ledger()
    taken = {"op": "phase_append", "id": "bad", "by": BACKEND_MASTER, "phases": [{"phase": "p1", "title": "Taken"}]}
    state, _ = sync([taken])
    [alert] = state["alerts"]
    assert (alert["source"], alert["writer"], alert["target"]) == ("sync", BACKEND_MASTER, BACKEND_MASTER)
    sync([{"op": "phase_append", "id": "good", "by": BACKEND_MASTER, "phases": [{"phase": "p2", "title": "Second"}]}])
    claim = {"op": "alert_claim", "id": "claim", "target": alert["id"], "by": BACKEND_MASTER}
    close = {**claim, "op": "alert_close", "id": "close", "outcome": "Appended the phase under a new id"}
    for op in (claim, close):
        state, rejected = sync([op])
        assert rejected == []
    assert [(a["state"], a["closed_by"]) for a in state["alerts"]] == [("done", BACKEND_MASTER)]


@pytest.mark.feature("alert-writer-closes-its-sync-alert")
@pytest.mark.parametrize(
    "before, kind, reason",
    [
        ("", "alert_claim", "does not exist on this ledger"),
        ("", "alert_close", "does not exist on this ledger"),
        ("alert_claim", "alert_claim", "is claimed by boss"),
        ("alert_close", "alert_claim", "is already closed by boss: Trimmed"),
        ("alert_close", "alert_close", "is already closed by boss: Trimmed"),
    ],
)
def test_a_refused_alert_claim_or_close_carries_the_server_reason(before: str, kind: str, reason: str) -> None:
    state = make_ledger(LONG)
    target = state["alerts"][0]["id"] if before else "al-99-9"
    if before:
        first = {"op": before, "id": "first", "target": target, "by": "boss"}
        sync([{**first, "outcome": "Trimmed"} if before == "alert_close" else first])
    op = {
        "op": kind,
        "id": "second",
        "target": target,
        "by": "other",
        **({"outcome": "Fixed"} if "close" in kind else {}),
    }
    state, rejected = sync([op])
    assert rejected == ["second"]
    with pytest.raises(SystemExit) as refusal:
        ledger.refused({**state, "rejected": rejected}, [op])
    assert str(refusal.value) == f"{kind} refused: alert {target} {reason}"
    assert [a for a in state["alerts"] if a["source"] == "sync"] == []


RAISE_WARNING_AT = 1_700_000_000_000

RAISE_WARNING_CASES = [
    pytest.param(
        [],
        (ledger_alerts.SIZE, "grew too large"),
        [],
        [
            {
                "id": "al-10-0",
                "text": "grew too large",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
            }
        ],
        True,
        id="a_new_warning_on_an_empty_list",
    ),
    pytest.param(
        [
            {
                "id": "al-0-0",
                "text": "other warning",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 1,
                "rev": 0,
            }
        ],
        (ledger_alerts.SYNC, "refused text", "eng-1", "tasks/t1"),
        [],
        [
            {
                "id": "al-0-0",
                "text": "other warning",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 1,
                "rev": 0,
            },
            {
                "id": "al-10-1",
                "text": "refused text",
                "source": "sync",
                "target": "eng-1",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
                "writer": "eng-1",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT,
            },
        ],
        True,
        id="a_new_sync_warning_with_an_owner_beside_another_live_row",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "existing text",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 1,
                "rev": 1,
            }
        ],
        (ledger_alerts.SIZE, "different text"),
        [],
        [
            {
                "id": "al-1-0",
                "text": "existing text",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 1,
                "rev": 1,
            },
            {
                "id": "al-10-1",
                "text": "different text",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
            },
        ],
        True,
        id="a_live_row_of_another_text",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "size is big",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 1,
                "rev": 1,
            }
        ],
        (ledger_alerts.SIZE, "size is big"),
        [],
        [
            {
                "id": "al-1-0",
                "text": "size is big",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 1,
                "rev": 1,
            }
        ],
        False,
        id="a_live_row_of_the_same_text",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "refused",
                "source": "sync",
                "target": "eng-1",
                "state": "open",
                "at": RAISE_WARNING_AT - 10,
                "rev": 1,
                "writer": "eng-1",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT - 10,
            }
        ],
        (ledger_alerts.SYNC, "refused", "eng-1", "tasks/t1"),
        [],
        [
            {
                "id": "al-1-0",
                "text": "refused",
                "source": "sync",
                "target": "eng-1",
                "state": "open",
                "at": RAISE_WARNING_AT - 10,
                "rev": 1,
                "writer": "eng-1",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT,
            }
        ],
        True,
        id="a_live_sync_row_of_the_same_writer_and_item",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "refused",
                "source": "sync",
                "target": "eng-1",
                "state": "open",
                "at": RAISE_WARNING_AT - 10,
                "rev": 1,
                "writer": "eng-1",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT - 10,
            }
        ],
        (ledger_alerts.SYNC, "refused", "eng-2", "tasks/t1"),
        [],
        [
            {
                "id": "al-1-0",
                "text": "refused",
                "source": "sync",
                "target": "eng-1",
                "state": "open",
                "at": RAISE_WARNING_AT - 10,
                "rev": 1,
                "writer": "eng-1",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT - 10,
            },
            {
                "id": "al-10-1",
                "text": "refused",
                "source": "sync",
                "target": "eng-2",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
                "writer": "eng-2",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT,
            },
        ],
        True,
        id="a_live_sync_row_of_another_writer",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "generic sync notice",
                "source": "sync",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 5,
                "rev": 1,
            }
        ],
        (ledger_alerts.SYNC, "generic sync notice"),
        [],
        [
            {
                "id": "al-1-0",
                "text": "generic sync notice",
                "source": "sync",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT - 5,
                "rev": 1,
            }
        ],
        False,
        id="a_sync_warning_with_no_owner_on_a_live_row",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "closed text",
                "source": "size",
                "target": "master",
                "state": "done",
                "at": RAISE_WARNING_AT - 100,
                "rev": 1,
                "closed_by": "x",
                "closed_at": RAISE_WARNING_AT - 50,
                "outcome": "fixed",
            }
        ],
        (ledger_alerts.SIZE, "closed text"),
        [],
        [
            {
                "id": "al-1-0",
                "text": "closed text",
                "source": "size",
                "target": "master",
                "state": "done",
                "at": RAISE_WARNING_AT - 100,
                "rev": 1,
                "closed_by": "x",
                "closed_at": RAISE_WARNING_AT - 50,
                "outcome": "fixed",
            },
            {
                "id": "al-10-1",
                "text": "closed text",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
            },
        ],
        True,
        id="a_closed_known_row",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "closed text",
                "source": "size",
                "target": "master",
                "state": "done",
                "at": RAISE_WARNING_AT - 100,
                "rev": 1,
                "closed_by": "x",
                "closed_at": RAISE_WARNING_AT - 50,
                "outcome": "fixed",
            }
        ],
        (ledger_alerts.SIZE, "closed text"),
        ["closed text"],
        [
            {
                "id": "al-1-0",
                "text": "closed text",
                "source": "size",
                "target": "master",
                "state": "done",
                "at": RAISE_WARNING_AT - 100,
                "rev": 1,
                "closed_by": "x",
                "closed_at": RAISE_WARNING_AT - 50,
                "outcome": "fixed",
            }
        ],
        False,
        id="a_closed_row_whose_warning_returned",
    ),
    pytest.param(
        [],
        (ledger_alerts.SIZE, "known text"),
        ["known text"],
        [
            {
                "id": "al-10-0",
                "text": "known text",
                "source": "size",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
            }
        ],
        True,
        id="a_text_known_before_the_first_alert",
    ),
    pytest.param(
        [
            {
                "id": "al-1-0",
                "text": "refused",
                "source": "sync",
                "target": "eng-1",
                "state": "done",
                "at": RAISE_WARNING_AT - 100,
                "rev": 1,
                "writer": "eng-1",
                "item": "tasks/t1",
                "closed_by": "eng-1",
                "closed_at": RAISE_WARNING_AT - 50,
                "outcome": "fixed",
            }
        ],
        (ledger_alerts.SYNC, "refused", "eng-1", "tasks/t1"),
        ["refused"],
        [
            {
                "id": "al-1-0",
                "text": "refused",
                "source": "sync",
                "target": "eng-1",
                "state": "done",
                "at": RAISE_WARNING_AT - 100,
                "rev": 1,
                "writer": "eng-1",
                "item": "tasks/t1",
                "closed_by": "eng-1",
                "closed_at": RAISE_WARNING_AT - 50,
                "outcome": "fixed",
            },
            {
                "id": "al-10-1",
                "text": "refused",
                "source": "sync",
                "target": "eng-1",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
                "writer": "eng-1",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT,
            },
        ],
        True,
        id="a_closed_sync_row_with_an_owner",
    ),
    pytest.param(
        [],
        (ledger_alerts.SYNC, "refused by operator", ledger_alerts.OPERATOR, "tasks/t1"),
        [],
        [
            {
                "id": "al-10-0",
                "text": "refused by operator",
                "source": "sync",
                "target": "master",
                "state": "open",
                "at": RAISE_WARNING_AT,
                "rev": 10,
                "writer": "operator",
                "item": "tasks/t1",
                "last_refused_at": RAISE_WARNING_AT,
            }
        ],
        True,
        id="the_operator_as_writer",
    ),
]


@pytest.mark.feature("ledger-alert-warning-without-context")
@pytest.mark.parametrize("alerts_before, warning, before, expected_alerts, expected_dirty", RAISE_WARNING_CASES)
def test_raise_warning_covers_every_branch(
    alerts_before: list[dict[str, object]],
    warning: tuple[str, ...],
    before: list[str],
    expected_alerts: list[dict[str, object]],
    expected_dirty: bool,
) -> None:
    doc = {"alerts": [dict(row) for row in alerts_before]}
    context = core.Context({"rev": 9, "stamps": {}}, RAISE_WARNING_AT)
    ledger_alerts.raise_warning(doc, context, warning, before)
    assert doc["alerts"] == expected_alerts
    assert context.dirty is expected_dirty


@pytest.mark.feature("ledger-alert-warning-without-context")
def test_new_alert_appends_a_row_and_marks_the_context_dirty() -> None:
    doc = {"alerts": []}
    context = core.Context({"rev": 4, "stamps": {}}, RAISE_WARNING_AT)
    alert = ledger_alerts.new_alert(doc, context, ledger_alerts.SIZE, "a fresh warning", "master")
    assert alert == {
        "id": "al-5-0",
        "text": "a fresh warning",
        "source": "size",
        "target": "master",
        "state": "open",
        "at": RAISE_WARNING_AT,
        "rev": 5,
    }
    assert doc["alerts"] == [alert]
    assert context.dirty is True


@pytest.mark.feature("ledger-alert-warning-without-context")
def test_warning_raised_appends_a_row_from_a_revision_and_a_time_with_no_context() -> None:
    doc = {"alerts": []}
    changed = ledger_alerts.warning_raised(doc, 3, RAISE_WARNING_AT, (ledger_alerts.SIZE, "grew too large"), [])
    assert changed is True
    assert doc["alerts"] == [
        {
            "id": "al-3-0",
            "text": "grew too large",
            "source": "size",
            "target": "master",
            "state": "open",
            "at": RAISE_WARNING_AT,
            "rev": 3,
        }
    ]


@pytest.mark.feature("ledger-alert-warning-without-context")
def test_alert_row_builds_a_row_from_a_revision_and_a_time_with_no_context() -> None:
    doc = {"alerts": []}
    row = ledger_alerts.alert_row(doc, 6, RAISE_WARNING_AT, ledger_alerts.SIZE, "a fresh warning", "master")
    assert row == {
        "id": "al-6-0",
        "text": "a fresh warning",
        "source": "size",
        "target": "master",
        "state": "open",
        "at": RAISE_WARNING_AT,
        "rev": 6,
    }
    assert doc["alerts"] == [row]
