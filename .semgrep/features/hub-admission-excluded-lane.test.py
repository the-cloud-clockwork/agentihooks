class Admission:
    # ruleid: feature-hub-admission-excluded-lane
    def unplaceable(self, row, hive, record):
        if record.get("draining") == placement.YES:
            return "the hive is draining"
        return ""


class Fetched:
    # ok: feature-hub-admission-excluded-lane
    def unplaceable(self, row, hive, record):
        if record.get("draining") == placement.YES:
            return "the hive is draining"
        lane = row.get("lane") or ""
        excluded = set(record.get("excluded") or [])
        if lane in excluded:
            return f"the hive excludes the {lane} lane"
        return ""


class Indexed:
    # ok: feature-hub-admission-excluded-lane
    def unplaceable(self, row, hive, record):
        excluded = record["excluded"]
        return "excluded" if row["lane"] in excluded else ""
