def _tick_master(tick: object, get: object) -> object:
    # ruleid: feature-tick-master-launch-detached
    return tick._master(get("slug"), get("config"), get("store"), get("runtime"), get("now_ms"))


def _tick_master(tick: object, get: object) -> object:
    # ok: feature-tick-master-launch-detached
    return master_tick_launch.start(get("slug"), get("config"), get("store"), get("runtime"), get("now_ms"))
