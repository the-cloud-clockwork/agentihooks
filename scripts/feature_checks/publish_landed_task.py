from pathlib import Path
from unittest.mock import patch

from scripts import naming
from scripts.swarm import publish
from scripts.swarm.store import AgentRecord, SwarmError
from scripts.tick.ports.source_control import ChangeRef, ChangeState


def judged() -> bool:
    agent = AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", "publish-probe")
    branch = naming.plain(agent.name)
    predecessor = "previous-delivery"
    commit = f"https://github.com/example/repo/commit/{'a' * 40}"
    pull = "https://github.com/example/repo/pull/7"
    viewed: list[str] = []

    def change(url: str, refused: str) -> ChangeState:
        if url != pull:
            raise SwarmError(refused)
        viewed.append(url)
        return ChangeState(
            ChangeRef("example/repo", 7),
            "open",
            "a" * 40,
            "dev",
            False,
            pull,
            head_branch=predecessor,
            head_repository="example/repo",
        )

    with (
        patch.object(publish, "git", return_value="/probe/remote.git"),
        patch.object(publish.publish_queue, "open_head", return_value=""),
        patch.object(publish, "cut_from", return_value=True),
        patch.object(publish, "descends", return_value=True),
        patch.object(publish.stack, "change", change),
    ):
        try:
            landed = publish.delivery_branch(Path("/probe"), {"branch": predecessor, "pr_url": commit}, branch, agent)
            opened = publish.delivery_branch(Path("/probe"), {"branch": predecessor, "pr_url": pull}, branch, agent)
        except SwarmError:
            return False
    return (landed, opened, viewed) == (branch, predecessor, [pull])
