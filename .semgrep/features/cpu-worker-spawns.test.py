def started():
    # ok: feature-cpu-worker-spawns
    return get_context("spawn").Process(target=serve)


def forked():
    # ruleid: feature-cpu-worker-spawns
    return get_context("fork").Process(target=serve)


def defaulted():
    # ruleid: feature-cpu-worker-spawns
    multiprocessing.set_start_method("fork")
