from typing import Any

from scripts.swarm.store import RedisStore, SwarmConfig


def set_cap(store: RedisStore, slug: str) -> None:
    # ok: feature-swarm-cap-hold-in-store
    store.update(slug, max_plan=2)


def default_cap(store: RedisStore, slug: str) -> None:
    # ok: feature-swarm-cap-hold-in-store
    store.update(slug, automatic=("max_plan",), max_plan=1)


def create_config(slug: str, repo: str, plan: int | None) -> SwarmConfig:
    # ok: feature-swarm-cap-hold-in-store
    return SwarmConfig(slug, repo, 2, 1, max_plan=plan or 1, plan_cap_held=plan is not None)


def pinned_call(store: RedisStore, slug: str) -> None:
    # ruleid: feature-swarm-cap-hold-in-store
    store.update(slug, max_eng=2, caps_pinned=True)


def held_plan_call(store: RedisStore, slug: str) -> None:
    # ruleid: feature-swarm-cap-hold-in-store
    store.update(slug, max_plan=2, plan_cap_held=True)


def held_review_call(store: RedisStore, slug: str) -> None:
    # ruleid: feature-swarm-cap-hold-in-store
    store.update(slug, max_review=2, review_cap_held=True)


def pinned_changes(changes: dict[str, Any]) -> dict[str, Any]:
    # ruleid: feature-swarm-cap-hold-in-store
    return {**changes, "caps_pinned": True}


def held_plan_changes() -> dict[str, Any]:
    # ruleid: feature-swarm-cap-hold-in-store
    return {"max_plan": 2, "plan_cap_held": True}


def held_review_changes() -> dict[str, Any]:
    # ruleid: feature-swarm-cap-hold-in-store
    return {"max_review": 2, "review_cap_held": True}
