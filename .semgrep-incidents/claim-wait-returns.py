from typing import Any


def held_by_a_release(release_wait: Any, config: Any) -> Any:
    # ruleid: claim-wait-returns
    return release_wait.checker(config)


def held_by_an_apply(apply_wait: Any, config: Any, rows: Any) -> Any:
    # ruleid: claim-wait-returns
    return apply_wait.checker(config, rows)


def held_by_a_shared_red(fleet_red: Any, reader: Any) -> Any:
    # ruleid: claim-wait-returns
    return fleet_red.checker(reader)


def admits_by_a_second_check(config: Any, unshared: Any) -> Any:
    # ruleid: claim-wait-returns
    return lambda task: config.state == "running" and unshared(task)


def admits_only_the_running_swarm(config: Any) -> Any:
    # ok: claim-wait-returns
    return lambda task: config.state == "running"
