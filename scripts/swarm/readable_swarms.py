"""The settings of every swarm in the index, for a reader that one swarm with none must not stop."""

import sys
from typing import TYPE_CHECKING

from scripts.storage.errors import StoreError
from scripts.swarm.store import SwarmError, Unreachable

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore, SwarmConfig

_LEFT_OUT: set[str] = set()


def configs(store: "RedisStore") -> "dict[str, SwarmConfig]":
    """The settings by swarm, without the swarms whose settings are missing or malformed. Each of those is named once on
    stderr until it reads again or leaves the index. A store that does not answer raises, since an outage is no missing
    swarm."""
    found: dict[str, SwarmConfig] = {}
    slugs: list[str] = store.slugs()  # pyright: ignore[reportUnknownMemberType]
    _LEFT_OUT.intersection_update(slugs)
    for slug in slugs:
        try:
            found[slug] = store.config(slug)
        except (StoreError, Unreachable):
            raise
        except (SwarmError, KeyError, ValueError, TypeError, AttributeError) as exc:
            if slug not in _LEFT_OUT:
                _LEFT_OUT.add(slug)
                print(
                    f"swarm {slug} left out, its settings cannot be read ({type(exc).__name__}: {exc})", file=sys.stderr
                )
        else:
            _LEFT_OUT.discard(slug)
    return found
