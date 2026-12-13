HEALTHY_ANNOTATION = "agentihooks.io/healthy-at"


def stamp_after_serving(annotations, now):
    # ruleid: feature-hive-rollout-healthy-only-from-release
    annotations[HEALTHY_ANNOTATION] = str(now)
    return annotations


def stamp_by_literal(annotations, now):
    # ruleid: feature-hive-rollout-healthy-only-from-release
    annotations["agentihooks.io/healthy-at"] = str(now)
    return annotations


def stamp_by_update(annotations, now):
    # ruleid: feature-hive-rollout-healthy-only-from-release
    annotations.update({HEALTHY_ANNOTATION: str(now)})
    return annotations


def release(api, namespace, name, owner, hive_namespace, deployment, start_probe_seconds=0):
    annotations = {}
    # ruleid: feature-hive-rollout-healthy-only-from-release
    annotations[HEALTHY_ANNOTATION] = "1"
    return annotations


class Probed:
    def release(self, api, hive_namespace, start_probe_seconds=0):
        annotations = {}
        try:
            if start_probe_seconds > 0:
                start_probe(api, hive_namespace, [], start_probe_seconds)
        except Exception:
            raise
        # ok: feature-hive-rollout-healthy-only-from-release
        annotations[HEALTHY_ANNOTATION] = "1"
        return annotations


def abandon(annotations):
    # ok: feature-hive-rollout-healthy-only-from-release
    annotations.pop(HEALTHY_ANNOTATION, None)
    return annotations


def _release_success(api, path, owner):
    lease = owned_lease(api, path, owner)
    annotations = lease["metadata"].setdefault("annotations", {})
    # ok: feature-hive-rollout-healthy-only-from-release
    annotations[HEALTHY_ANNOTATION] = str(time.time())
    return lease
