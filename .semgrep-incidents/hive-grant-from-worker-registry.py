from typing import Any


def imports_registry_module() -> object:
    # ruleid: hive-grant-from-worker-registry
    from scripts.hive import registry

    return registry


def imports_registry_module_aliased() -> object:
    # ruleid: hive-grant-from-worker-registry
    import scripts.hive.registry as registry_module

    return registry_module


def imports_placement_module() -> object:
    # ruleid: hive-grant-from-worker-registry
    from scripts.hive import placement

    return placement


def calls_registry_function(registry: Any) -> bool:
    # ruleid: hive-grant-from-worker-registry
    return bool(registry.show(None, "m1"))


def calls_placement_function(placement: Any) -> bool:
    # ruleid: hive-grant-from-worker-registry
    return bool(placement.pick(None))


def reads_excluded_by_subscript(found: dict) -> bool:
    # ruleid: hive-grant-from-worker-registry
    return "master" in found["excluded"]


def reads_master_swarms_by_get(found: dict) -> list:
    # ruleid: hive-grant-from-worker-registry
    return found.get("master_swarms", [])


def reads_the_credential_store_record(found: dict) -> bool:
    # ok: hive-grant-from-worker-registry
    return bool(found.get("master"))


def reads_an_unrelated_field(found: dict) -> str:
    # ok: hive-grant-from-worker-registry
    return found["name"]


def calls_an_unrelated_store(store: Any) -> object:
    # ok: hive-grant-from-worker-registry
    return store.show("m1")
