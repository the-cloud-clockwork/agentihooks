"""The beat of the hive that runs a swarm's front door renews the front door lease, in the store and then on disk."""

from typing import TYPE_CHECKING

from scripts.hive import pod_owner
from scripts.hive.join_report import host
from scripts.inbox.seats import seat_address
from scripts.swarm import readable_swarms, seat_fence
from scripts.swarm.store import MASTER, RedisStore
from scripts.swarm_v2 import lease_file, stand_in

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient


def renew(redis: "StoreClient", hive: str) -> None:
    """Renew the lease of every swarm whose front door runs here. The clock is read before the store is asked, so the
    file never holds longer than the store's record of the same renewal."""
    store = RedisStore(redis)
    configs = readable_swarms.configs(store)
    seats = {seat_address(slug, MASTER): slug for slug in configs}
    for seat, held in store.seats.occupants(seats).items():
        slug = seats[seat]
        if not held.occupant or not _here(store, slug, held.occupant, hive):
            continue
        if seat_fence.replaced(redis, slug, held.occupant):
            continue
        lasts, asked_at = lease_file.lasts_s(configs[slug].master_move_grace), lease_file.clock()
        epoch, acting = stand_in.renew_lease(redis, slug, hive, lasts)
        lease_file.write(slug, lease_file.Lease(epoch, acting, lease_file.boot(), asked_at, lasts))


def _here(store: RedisStore, slug: str, name: str, hive: str) -> bool:
    """Whether the agent runs on this hive and on no live sibling pod of it, which has a home of its own."""
    found = [agent for agent in store.agents_named(slug, [name]) if host(agent) == hive]
    return bool(found) and found[0].member not in pod_owner.siblings(store.redis, hive)
