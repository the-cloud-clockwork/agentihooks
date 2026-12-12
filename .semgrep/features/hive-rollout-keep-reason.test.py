def restamp(value: bool) -> bool:
    if value:
        # ruleid: feature-hive-rollout-keep-reason
        return False
    return True


def restamp(value: bool) -> bool:
    if value:
        print("hive worker worker not kept: deployment is missing")
        # ok: feature-hive-rollout-keep-reason
        return False
    return True
