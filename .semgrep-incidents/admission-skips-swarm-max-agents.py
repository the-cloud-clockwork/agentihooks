class Unchecked:
    def admit(self, slug, request):
        # ruleid: admission-skips-swarm-max-agents
        return self._claim(slug, request)


class Unlocked:
    def admit(self, slug, request):
        if self._swarm_full(slug):
            return None
        # ruleid: admission-skips-swarm-max-agents
        return self._claim(slug, request)


class CheckedAfter:
    def admit(self, slug, request):
        with self._turn("hive", "offer") as busy, self._swarm_turn(slug) as swarm_busy:
            # ruleid: admission-skips-swarm-max-agents
            claimed = self._claim(slug, request)
            if busy or swarm_busy or self._swarm_full(slug):
                return None
            return claimed


class Checked:
    def admit(self, slug, request):
        with self._turn("hive", "offer") as busy, self._swarm_turn(slug) as swarm_busy:
            if full := busy or swarm_busy or self._swarm_full(slug):
                return {"held": full}
            # ok: admission-skips-swarm-max-agents
            return self._claim(slug, request)
