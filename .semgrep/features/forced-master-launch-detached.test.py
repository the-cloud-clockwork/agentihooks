from functools import partial


def respawn_by_partial(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ruleid: feature-forced-master-launch-detached
    launch = partial(tick._master, forced=True)
    return launch(slug, config, store, runtime, now_ms)


def respawn_by_keyword(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ruleid: feature-forced-master-launch-detached
    return tick._master(slug, config, store, runtime, now_ms, forced=True)


def respawn_by_position(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ruleid: feature-forced-master-launch-detached
    return tick._master(slug, config, store, runtime, now_ms, True)


def respawn_by_another_name(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    launch = tick._master
    # ruleid: feature-forced-master-launch-detached
    return launch(slug, config, store, runtime, now_ms, forced=True)


def respawn_detached(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ok: feature-forced-master-launch-detached
    return master_tick_launch.start(slug, config, store, runtime, now_ms, forced=True)


def launch_as_asked(slug: str, config: object, store: object, runtime: object, now_ms: int, forced: bool) -> object:
    # ok: feature-forced-master-launch-detached
    return tick._master(slug, config, store, runtime, now_ms, forced=forced)


def respawn_unforced(slug: str, config: object, store: object, runtime: object, now_ms: int) -> object:
    # ok: feature-forced-master-launch-detached
    return tick._master(slug, config, store, runtime, now_ms)
