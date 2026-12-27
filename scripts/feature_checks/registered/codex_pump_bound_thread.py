from dataclasses import asdict
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts.codex_session import protocol
from scripts.inbox.codex import RESOLVED, TURN_COMPLETED, TURN_STARTED, Binding, Pump
from scripts.swarm import naming


def codex_pump_bound_thread() -> bool:
    connection = Mock(spec=protocol.Connection)
    transport = Mock()
    transport.require.return_value = SimpleNamespace(active_turn_id="")
    binding = Binding(
        connection,
        "planner-thread",
        naming.build("engineer", "abc123", 1),
        "probe",
        transport,
        reconnect=lambda: Mock(spec=protocol.Connection),
    )
    pump = cast(Any, Pump(Mock(), binding))
    pump.receipts.recover = Mock(return_value=[])
    approval = "item/commandExecution/requestApproval"
    refusal = {"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 402}}, "message": "probe account refused"}
    with (
        patch.object(pump.dispatcher, "own"),
        patch.object(protocol, "resume_thread"),
        patch.object(protocol, "read_thread", return_value={"turns": []}),
    ):
        for start in (pump.start, pump._reconnect):
            start()
            listener = pump.binding.connection.listener
            listener({"method": TURN_STARTED, "params": {"threadId": binding.thread_id, "turn": {"id": "planner"}}})
            listener({"id": 90, "method": approval, "params": {"threadId": binding.thread_id}})
            before = asdict(pump.state)
            for message in (
                {"method": TURN_STARTED, "params": {"threadId": "scout-thread", "turn": {"id": "scout"}}},
                {
                    "method": TURN_COMPLETED,
                    "params": {
                        "threadId": "scout-thread",
                        "turn": {"id": "scout", "status": "failed", "error": refusal},
                    },
                },
                {"id": 91, "method": approval, "params": {"threadId": "scout-thread"}},
                {"method": RESOLVED, "params": {"threadId": "scout-thread", "requestId": 90}},
            ):
                listener(message)
                if asdict(pump.state) != before:
                    return False
            listener({"method": TURN_COMPLETED, "params": {"threadId": binding.thread_id, "turn": {"id": "planner"}}})
            if pump.state.active_turn or pump.state.requests or pump.state.ended != "planner":
                return False
            listener({"id": 92, "method": approval})
            if pump.state.requests != {92: approval}:
                return False
            listener({"method": RESOLVED, "params": {"requestId": 92}})
            listener({"method": TURN_STARTED, "params": {"turn": {"id": "threadless"}}})
            if pump.state.requests or pump.state.active_turn != "threadless":
                return False
    return True


check = codex_pump_bound_thread
