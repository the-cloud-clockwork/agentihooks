import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from scripts.swarm import naming

LAUNCH = "Read the launch instructions for this probe"
TYPED = "Words typed by the operator after launch"


def excluded() -> bool:
    from hooks import config
    from hooks.context import account_sessions, operator_words

    environ = {
        "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "246810", 1),
        "AGENTIHOOKS_SWARM": naming.swarm_name("246810"),
    }
    session = uuid4().hex
    answers = []
    with (
        TemporaryDirectory() as folder,
        patch.object(config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder, "AGENTIHOOKS_TARGET": "claude"}),
        patch.object(operator_words, "_writes_shared", return_value=False),
    ):
        for arguments in (("--", LAUNCH), ("--resume", session, "--", LAUNCH)):
            agent = subprocess.Popen([sys.executable, "-c", "input()", *arguments], stdin=subprocess.PIPE)
            try:
                with patch.object(account_sessions, "agent_pid", return_value=agent.pid):
                    for prompt in (LAUNCH, TYPED, LAUNCH):
                        answers.append(operator_words.typed({"session_id": session, "prompt": prompt}, environ))
            finally:
                agent.communicate(b"\n")
        with operator_words._store() as connection:
            words = connection.execute("SELECT words FROM entries ORDER BY id").fetchall()
    return answers == [False, True, True, False, True, True] and words == [(TYPED,), (LAUNCH,), (TYPED,), (LAUNCH,)]
