def _launch_assignment_bad(master, front):
    # ruleid: feature-slave-launch-clones-master
    return {
        "harness": master.harness,
        "model": master.model,
        "effort": "high",
        "account": pick_any_account(),
    }


def _launch_assignment(master, front):
    # ok: feature-slave-launch-clones-master
    return {
        "harness": master.harness,
        "model": master.model,
        "effort": "high",
        "account": master.account,
    }
