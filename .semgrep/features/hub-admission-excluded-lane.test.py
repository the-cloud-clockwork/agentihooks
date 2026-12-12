class Admission:
    # ruleid: feature-hub-admission-excluded-lane
    def _unplaceable(self, row, hive):
        record = registry.show(self.store.redis, hive) or {}
        if record.get("draining") == placement.YES:
            return "the hive is draining"
        return ""


class Fetched:
    # ok: feature-hub-admission-excluded-lane
    def _unplaceable(self, row, hive):
        record = registry.show(self.store.redis, hive) or {}
        if record.get("draining") == placement.YES:
            return "the hive is draining"
        lane = row.get("lane") or ""
        excluded = set(record.get("excluded") or [])
        if lane in excluded:
            return f"the hive excludes the {lane} lane"
        return ""


class Indexed:
    # ok: feature-hub-admission-excluded-lane
    def _unplaceable(self, row, hive):
        record = registry.show(self.store.redis, hive) or {}
        excluded = record["excluded"]
        return "excluded" if row["lane"] in excluded else ""
