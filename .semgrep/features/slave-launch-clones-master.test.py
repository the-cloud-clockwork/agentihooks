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


def _launch_assignment_on_its_own_harness(master, config):
    # ok: feature-slave-launch-clones-master
    return {
        "harness": config.slave_harness or master.harness,
        "effort": config.slave_effort,
        "account": master.account if config.slave_harness in ("", master.harness) else "",
    }
