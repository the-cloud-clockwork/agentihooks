from scripts.hub.admission import SwarmTurn


class Unchecked:
    def admit(self, slug: str, request: dict[str, str]) -> object:
        if self._full(request["hive"]):
            return None
        # ruleid: admission-skips-swarm-max-agents
        return self._claim(slug, request)


class Uncounted:
    def admit(self, slug: str, request: dict[str, str]) -> object:
        with self._turn(request["hive"], "offer") as busy, SwarmTurn(self.store, slug) as swarm:
            if full := busy or self._full(request["hive"]):
                return {"held": full}
            # ruleid: admission-skips-swarm-max-agents
            return self._claim(slug, request, swarm)


class CheckedAfter:
    def admit(self, slug: str, request: dict[str, str]) -> object:
        with self._turn(request["hive"], "offer") as busy, SwarmTurn(self.store, slug) as swarm:
            # ruleid: admission-skips-swarm-max-agents
            admitted = self._claim(slug, request, swarm)
            if busy or swarm.full():
                return None
            return admitted


class Checked:
    def admit(self, slug: str, request: dict[str, str]) -> object:
        with self._turn(request["hive"], "offer") as busy, SwarmTurn(self.store, slug) as swarm:
            if full := busy or self._full(request["hive"]) or swarm.full():
                return {"held": full}
            with self._claiming("offer", request["hive"]):
                # ok: admission-skips-swarm-max-agents
                admitted = self._claim(slug, request, swarm)
        return admitted
