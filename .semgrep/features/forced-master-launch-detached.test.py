from functools import partial


def _respawn_front(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ruleid: feature-forced-master-launch-detached
    launch = partial(tick._master, forced=True)
    return launch(slug, config, store, runtime, now_ms)


def respawn(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ruleid: feature-forced-master-launch-detached
    return tick._master(slug, config, store, runtime, now_ms, forced=True)


def _respawn_front(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ok: feature-forced-master-launch-detached
    return master_tick_launch.start(slug, config, store, runtime, now_ms, forced=True)
