def pause_by_hand(deployment):
    # ruleid: feature-hive-release-restamp-only
    deployment["spec"]["paused"] = True


def stamp_by_hand(template, release):
    # ruleid: feature-hive-release-restamp-only
    template["metadata"]["annotations"]["agentihooks.io/release"] = release


def stamp_by_constant(annotations, release):
    # ruleid: feature-hive-release-restamp-only
    annotations[RELEASE_ANNOTATION] = release


def pause(deployment):
    # ruleid: feature-hive-release-restamp-only
    deployment["spec"]["paused"] = True


def pause_for_restamp(release):
    def change(deployment):
        # ok: feature-hive-release-restamp-only
        deployment["spec"]["paused"] = True

    return change


def resumed_from_restamp(release):
    def change(deployment):
        # ok: feature-hive-release-restamp-only
        deployment["spec"]["paused"] = False

    return change


def release_stamped(release):
    def change(item):
        # ok: feature-hive-release-restamp-only
        item["spec"]["template"]["metadata"].setdefault("annotations", {})[RELEASE_ANNOTATION] = release

    return change
