import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

SOURCE = Path(__file__).resolve().parents[2]
BASE = SOURCE / "profiles/_base"
PROBE = "import sys; from scripts.feature_checks import compaction_handoff as feature; sys.exit(not feature.{}())"


def held() -> bool:
    from scripts import compaction_limit

    claude = compaction_limit.apply(json.loads((BASE / "settings.base.json").read_text()), "claude")
    codex = compaction_limit.apply(tomllib.loads((BASE / "config.base.toml").read_text()), "codex")
    return (
        claude["autoCompactWindow"] == 633_000
        and claude["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "633000"
        and claude["env"]["DISABLE_AUTO_COMPACT"] == "0"
        and claude["idleCompaction"] is False
        and codex["model_auto_compact_token_limit"] == 600_000
    )


def gate_held() -> bool:
    from hooks.context import compaction_gate

    session, push = "c0ffee00-0000-4000-8000-00000000c0de", {"command": "git push origin HEAD"}
    compaction_gate.arm(session)
    closed = compaction_gate.check("Bash", push, session)
    reads = compaction_gate.check("Read", {}, session) is None
    piped = compaction_gate.check("Bash", {"command": "agentihooks compaction brief | head"}, session)
    opened = compaction_gate.check("Bash", {"command": "agentihooks compaction brief"}, session) is None
    return bool(closed and piped) and reads and opened and compaction_gate.check("Bash", push, session) is None


def primitives_held() -> bool:
    from hooks.context import compaction_handoff as pair
    from hooks.context import session_primitives

    session, started = "5e55100e-0000-4000-8000-00000000c0de", {"command": "sleep 600", "run_in_background": True}
    event = {"session_id": session, "cwd": str(SOURCE)}
    pair.start({**event, "source": "startup"})
    found = pair.own_pair(session, str(SOURCE), os.environ)
    if not found or not found[1].exists():
        return False
    pair.end(event)
    removed = not found[1].exists()
    pair.start({**event, "source": "startup"})
    answer = {"backgroundTaskId": "b1", "backgroundOutputPath": str(found[0].with_name("b1.output"))}
    pair.tool({**event, "tool_name": "Bash", "tool_input": started, "tool_response": answer})
    pair.end(event)
    kept = [row["id"] for row in json.loads(found[0].read_text())["background"]] == ["b1"] and found[1].exists()
    read = session_primitives.gathered(session, "")
    return removed and kept and {"schedules", "subagents", "inbox", "gaps", "counts"} <= set(read)


def confirmed_held() -> bool:
    from hooks.context import compaction_handoff as pair

    event = {"session_id": "c0f1a3ed-0000-4000-8000-00000000c0de", "cwd": str(SOURCE)}
    pair.start({**event, "source": "startup"})
    pair.snapshot({**event, "trigger": "auto"})
    found = pair.own_pair(event["session_id"], str(SOURCE), os.environ)
    if not found:
        return False
    prepared = json.loads(found[0].read_text())
    pair.start({**event, "source": "compact"})
    made = json.loads(found[0].read_text())
    counted = (prepared["numbers"]["compactions"], made["numbers"]["compactions"]) == (0, 1)
    return counted and pair.happened(made["compactions"][-1]) and not pair.happened(prepared["compactions"][-1])


def window_held() -> bool:
    from hooks.context import context_usage
    from scripts import compaction_cli

    session = "a11d0000-0000-4000-8000-00000000c0de"
    os.environ[context_usage.WINDOW_VARIABLE] = "933000"
    context_usage.record_context_usage(session, {"context_window_size": 1_000_000, "used_percentage": 40.0})
    found = compaction_cli.row(session, {"pid": os.getpid()})
    read = (found["tokens"], found["window"], found["compacts_at"], found["installed"], found["state"])
    return read == (400_000, 933_000, 900_000, 600_000, compaction_cli.OLDER)


PARTS = (held, gate_held, primitives_held, confirmed_held, window_held)


def check() -> bool:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    with TemporaryDirectory() as home:
        environ = {**kept, "AGENTIHOOKS_HOME": home, "HOME": home, "PYTHONPATH": str(SOURCE)}
        return all(
            subprocess.run(
                [sys.executable, "-c", PROBE.format(part.__name__)], cwd=SOURCE, env=environ, timeout=60
            ).returncode
            == 0
            for part in PARTS
        )


if __name__ == "__main__":
    raise SystemExit(not check())
