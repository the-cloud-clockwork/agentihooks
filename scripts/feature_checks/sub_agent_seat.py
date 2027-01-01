import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from hooks.context import context_recycle as recycle
from hooks.context import swarm_gates
from hooks.targets import normalizer


def check() -> bool:
    with TemporaryDirectory() as home, ExitStack() as stack:
        root = Path(home)
        transcript = root / "rollout.jsonl"
        transcript.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "child", "parent_thread_id": "parent"}}) + "\n"
        )
        stack.enter_context(mock.patch.dict(os.environ, {"AGENTIHOOKS_TARGET": "codex"}))
        stack.enter_context(mock.patch.object(recycle, "AGENTIHOOKS_HOME", root))
        stack.enter_context(mock.patch.object(recycle, "_swarm_of", return_value="probe"))
        stack.enter_context(mock.patch.object(recycle, "_quick", return_value=None))
        stack.enter_context(mock.patch.object(recycle, "_limit", return_value=600))
        stack.enter_context(mock.patch.object(recycle, "HANDOFF_MARGIN", 50))
        stack.enter_context(mock.patch.object(recycle.keep_going, "held", return_value=False))
        stack.enter_context(mock.patch.object(recycle, "_answers_him", return_value=False))
        stack.enter_context(mock.patch.object(swarm_gates, "MAIN_GATES", ()))
        gates = tuple(pair for pair in swarm_gates.GATES if pair[0] == "context recycle gate")
        stack.enter_context(mock.patch.object(swarm_gates, "GATES", gates))
        used = stack.enter_context(mock.patch.object(recycle, "used_tokens", return_value=700_000))
        caller = normalizer.normalize_payload({"session_id": "child", "transcript_path": str(transcript)})
        child = str(caller.get("agent_id") or "")
        if not child:
            return False
        blocked = swarm_gates.pretool("Bash", {"command": "git commit -m work"}, "probe-session", child)
        expected = (
            "BLOCKED: This session is at its limit. Stop now and give your parent what you have, "
            "keeping confirmed and open points separate."
        )
        main = swarm_gates.pretool("Bash", {"command": "git commit -m work"}, "probe-session")
        if blocked != expected or not main or "agentihooks swarm probe handoff" not in main:
            return False
        commands = (
            "agentihooks swarm probe handoff document",
            "agentihooks quick handoff",
            "agentihooks swarm probe confirm-handoff transfer --next read",
            "agentihooks swarm probe learned observation",
            "agentihooks api --slug probe --as engineer leave",
        )
        for size in (700_000, 100):
            used.return_value = size
            for command in commands:
                fields = {"command": command}
                if swarm_gates.pretool("Bash", fields, "probe-session", child) != (
                    "BLOCKED: Only the main conversation hands over the seat."
                ):
                    return False
                if size == 100 and swarm_gates.pretool("Bash", fields, "probe-session") is not None:
                    return False
        return True


if __name__ == "__main__":
    sys.exit(0 if check() else 1)
