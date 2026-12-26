from scripts.hive import lane_places


class Uncounted:
    def _taken(self, slug: str, request: dict[str, str], swarm: object) -> object:
        if full := swarm.full():
            return {"held": full}
        # ruleid: admission-skips-lane-cap
        return self._recorded(slug, request)


class Counted:
    def _taken(self, slug: str, request: dict[str, str], swarm: object) -> object:
        if full := swarm.full():
            return {"held": full}
        places = lane_places.read(self.store, slug, request["lane"], self.store.agents(slug), 1, request["task"])
        if full := places.refusal(request["task"]):
            return {"held": full, "wait_ms": 5_000}
        # ok: admission-skips-lane-cap
        return self._recorded(slug, request)
