import json
from pathlib import Path

from scripts.swarm_v2.api.commands import CommandQueue, CommandsAPI
from tests import sv2_ldg02_cases

INPUTS = json.loads((Path(__file__).parent / "fixtures/swarm_v2/worker-commands.json").read_text(encoding="utf-8"))
SLUG = sv2_ldg02_cases.SLUG


class World(sv2_ldg02_cases.World):
    def __init__(self, monkeypatch):
        super().__init__(monkeypatch)
        self.queue = CommandQueue(self.store, SLUG)
        self.commands_api = self.restarted()

    def restarted(self):
        return CommandsAPI(self.grants, self.queue, INPUTS["poll_interval_ms"], INPUTS["poll_limit"])

    def worker(self, seat=sv2_ldg02_cases.INPUTS["seat"], task=sv2_ldg02_cases.INPUTS["task"], previous=""):
        agent, token = self.start(seat, task, previous)
        assert self.register(agent, token)[0] == 200
        return agent, token

    def issue(self, agent, kind, key, payload=None):
        return self.queue.issue(agent.execution_id, agent.generation, kind, payload or {}, key, INPUTS["expires_in_ms"])

    def later(self, ms):
        self.clock[0] += ms

    def state(self, agent, command):
        return self.queue.outcome(agent.execution_id, command["command_id"])["state"]

    def protected(self):
        return {key: value for key, value in super().protected().items() if not key.endswith("polls")}
