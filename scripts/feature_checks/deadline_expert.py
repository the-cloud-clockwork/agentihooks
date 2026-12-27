import io
from contextlib import redirect_stderr
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from profiles.package.roles._guards import order_limit
from scripts.gates.enforcement import Enforcement
from scripts.handoff import check
from scripts.swarm import checkpoints, expert_launch, expert_lineage, expert_mission, fresh_proof, limits, naming
from scripts.swarm.store import RedisStore

MASTER = naming.build("master", "a1b2c3", 1)
SLUG: str = cast(Any, naming).proof_slug({"AGENTIHOOKS_AGENT_NAME": MASTER, "AGENTIHOOKS_SWARM_TASK": "deadline"})
WORDS = "Finish the ordered work within one hour"


def _kept(store: RedisStore, words: str, now: datetime) -> expert_lineage.Lineage:
    text = expert_mission.TEMPLATE.replace(check.section(expert_mission.TEMPLATE, expert_mission.HEADINGS[0]), words)
    return expert_lineage.start(
        store, SLUG, text, "played mission", expert_launch.EFFORTS[0], MASTER, int(now.timestamp() * 1000)
    )


def named_running() -> bool:
    lab = cast(Any, fresh_proof)
    store = RedisStore(lab._lab_client(lab._LabRecords()))
    now = datetime.now(UTC)
    builder = {"tool_name": "Agent", "tool_input": {"name": "builder"}}
    with (
        TemporaryDirectory() as folder,
        patch.object(checkpoints, "SWARM_HOME", Path(folder)),
        patch.object(limits, "wake"),
        patch("scripts.swarm.store.connect", return_value=store),
        patch.object(Enforcement, "allows", return_value=True),
        patch.dict("os.environ", {"AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_SWARM_TASK": "master"}),
        redirect_stderr(io.StringIO()),
    ):
        limits.hold(SLUG, WORDS, now - timedelta(minutes=1), now - timedelta(hours=1))
        limits.refusal(SLUG, now, expert=True)
        _kept(store, "Another mission", now)
        if not limits.live_refusal(store, SLUG, now) or not order_limit.deny_reason(builder):
            return False
        named = _kept(store, WORDS, now)
        limits.staff(SLUG, WORDS, named.id, now)
        if order_limit.deny_reason(builder):
            return False
        expert_lineage.stop(store, SLUG, named.id, MASTER, "mission ended", int(now.timestamp() * 1000))
        return bool(order_limit.deny_reason(builder))
