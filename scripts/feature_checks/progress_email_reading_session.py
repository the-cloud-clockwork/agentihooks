from __future__ import annotations

import json
import os
import shlex
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from hooks.context import progress_email_review
from scripts.swarm import fresh_proof, naming, progress_email
from scripts.swarm.store import RedisStore


def _run(argv: list[str], given: dict[str, Any] | None = None) -> int:
    with redirect_stdout(StringIO()), patch.object(sys, "stdin", StringIO(json.dumps(given or {}))):
        return progress_email.main(argv)


def check() -> bool:
    memory = RedisStore(fresh_proof.memory_client())
    writer = naming.build("slave", "123456", 1)
    now = 1_798_800_000.0

    def clock(_store: RedisStore) -> float:
        return now

    with (
        TemporaryDirectory() as root,
        patch.dict(
            os.environ,
            {"AGENTIHOOKS_TARGET": "codex", "AGENTIHOOKS_AGENT_NAME": writer, "CODEX_THREAD_ID": "writer-thread"},
            clear=True,
        ),
        patch.object(Path, "home", return_value=Path(root)),
        patch.object(progress_email.swarm_store, "connect", return_value=memory),
        patch.object(progress_email, "may_send", return_value=True),
        patch.object(progress_email, "server_now", side_effect=clock),
    ):
        mail, report = Path(root, "mail.json"), Path(root, "report.json")
        document = {
            "body": {
                "content": [
                    {
                        "paragraph": {
                            "paragraphStyle": {"namedStyleType": "HEADING_1"},
                            "elements": [{"textRun": {"content": "What is left updated 2027-01-01T10:40:00Z"}}],
                        }
                    }
                ]
            }
        }
        now = progress_email.left_time(document) or now
        progress_email.save_copy(memory, "probe", {"saved_at": now, "by": writer, "document": document})
        message = {"subject": "probe", "html": "<p>three left</p>", "text": "three left"}
        mail.write_text(json.dumps(message))
        report.write_text(
            json.dumps({"repo": "probe", "doc_at": now, "left_at": now, "doc": {"left": 3}, "details": [{"sha": "a1"}]})
        )
        argv = ["review-save", "probe", "--mail", str(mail), "--report", str(report)]
        command = shlex.join(["agentihooks", "progress-email", *argv])
        facts = {"facts": [{"fact": "three left", "verdict": "right", "looked_at": "isolated live record"}]}
        digest = progress_email.mail_digest(message)

        def accepted() -> bool:
            if _run(argv, facts) != 0:
                return False
            record = progress_email.read(memory, "probe", Path(root))
            return record is not None and not progress_email.review_errors(record["review"], digest, now)

        if _run(["settings", "probe"], {"enabled": True, "cadence_hours": 4}) or _run(["lock", "probe"]):
            return False
        parent_refused = not accepted()
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "session_id": "reader-thread",
            "agent_id": "reader-thread",
            "cwd": root,
        }
        progress_email_review.pretool(payload)
        os.environ["CODEX_THREAD_ID"] = "reader-thread"
        helper_accepted = accepted()
        replay_refused = not accepted()
        progress_email_review.pretool(payload)
        now += 121
        expired_refused = not accepted()
        os.environ["CODEX_THREAD_ID"] = "writer-thread"
        progress_email_review.pretool({**payload, "session_id": "writer-thread", "agent_id": ""})
        os.environ["AGENTIHOOKS_AGENT_NAME"] = naming.build("master", "123456", 1)
        typed_name_refused = not accepted()
    return parent_refused and helper_accepted and replay_refused and expired_refused and typed_name_refused
