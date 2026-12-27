from typing import Any

SETTLED_EXITS = "exits-settled"

# ok: feature-exits-listing-pages
EXITS_PAGE = 2000


def kept(worlds: Any, slug: str, store: Any) -> Any:
    # ok: feature-exits-listing-pages
    page = store.seats.exits_page(slug)
    # ok: feature-exits-listing-pages
    return page, [world.settled_among(["a"]) for world in worlds]


class Regressed:
    # ruleid: feature-exits-listing-pages
    EXITS_PAGE = 100_000


def regressed(worlds: Any, slug: str, store: Any) -> Any:
    # ruleid: feature-exits-listing-pages
    seats = store.seats.agent_seats(slug)
    # ruleid: feature-exits-listing-pages
    names = store.seats.agent_names(slug)
    # ruleid: feature-exits-listing-pages
    return seats, names, [world.settled_exits() for world in worlds]


def regressed_again(world: Any) -> Any:
    # ruleid: feature-exits-listing-pages
    return world.redis.smembers(world.key(SETTLED_EXITS))
