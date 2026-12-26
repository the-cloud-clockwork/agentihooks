"""Live check that a Claude master with no stored claude ai login is refused and takes no pool token, asked of the
installed launch code in an empty home of its own. It starts no agent, opens no browser and sends no email."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

HOMES = {"HOME": "", "AGENTIHOOKS_HOME": "ah", "CLAUDE_CONFIG_DIR": "claude"}


def refused() -> bool:
    """Whether both claude ai routes of a front door refuse for want of a login, with a pool token at hand that nothing
    picks and no process started."""
    from scripts import claude_quota_balancer as balancer
    from scripts import master_claude_login as login
    from scripts import master_login_chain as chain
    from scripts.hive import account_slots
    from scripts.routing import claude_ai
    from scripts.swarm import operator_email

    refusals = list[str]()
    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, {name: str(Path(folder) / part) for name, part in HOMES.items()}),
        patch.object(os, "execvpe") as replaced,
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder) / "ah"),
        patch.object(login.openbao_kv, "from_env", return_value=None),
        patch.object(login, "refusal", return_value=""),
        patch.object(chain, "authorize", return_value="failure"),
        patch.object(operator_email, "send", return_value=""),
        patch.object(balancer, "select_credential") as picked,
        patch.object(account_slots, "execute") as started,
    ):
        rendered = Path(folder) / "claude"
        rendered.mkdir()
        for name in ("settings.json", login.CONFIG):
            (rendered / name).write_text(json.dumps({}))
        environ = {
            **{name: os.environ[name] for name in HOMES},
            "AGENTIHOOKS_SWARM": "probe",
            "AGENTIHOOKS_PROFILE": "master",
            "AGENTIHOOKS_AGENT_NAME": "master@probe-1",
            f"{login.TOKEN_PREFIX}probe": "probe",
        }
        for launch in (login.launch_claude, claude_ai.launch_claude):
            try:
                launch("claude", ["--name", "master 1 · probe"], environ, str(Path(folder) / "route"))
            except balancer.RoutingError as exc:
                refusals.append(str(exc))
    reached = picked.called or started.called or replaced.called
    return [login.NO_LOGIN in reason for reason in refusals] == [True, True] and not reached
