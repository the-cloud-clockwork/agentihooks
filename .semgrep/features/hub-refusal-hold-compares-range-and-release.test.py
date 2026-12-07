class Admission:
    # ruleid: feature-hub-refusal-hold-compares-range-and-release
    def _capacity(self, slug, hive):
        record = registry.show(redis, hive) or {}
        caps = sorted([slot["harness"], slot["account"], slot.get("cap")] for slot in record.get("slots") or [])
        return [caps, self._ended(slug)]


class RangeOnly:
    # ruleid: feature-hub-refusal-hold-compares-range-and-release
    def _capacity(self, slug, hive):
        record = registry.show(redis, hive) or {}
        effort = list(effort_range.of(self.store.config(slug)))
        return [record.get("slots"), self._ended(slug), effort]


class ReleaseOnly:
    # ruleid: feature-hub-refusal-hold-compares-range-and-release
    def _capacity(self, slug, hive):
        record = registry.show(redis, hive) or {}
        return [record.get("slots"), self._ended(slug), record.get("version")]


class Compared:
    # ok: feature-hub-refusal-hold-compares-range-and-release
    def _capacity(self, slug, hive):
        record = registry.show(redis, hive) or {}
        effort = list(effort_range.of(self.store.config(slug)))
        return [record.get("slots"), self._ended(slug), effort, record.get("version")]


class Inline:
    # ok: feature-hub-refusal-hold-compares-range-and-release
    def _capacity(self, slug, hive):
        record = registry.show(redis, hive) or {}
        return [record.get("slots"), list(effort_range.of(self.store.config(slug))), record.get("version")]
