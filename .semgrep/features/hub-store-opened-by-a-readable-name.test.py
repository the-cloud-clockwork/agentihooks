from scripts.events.bus import Bus
from scripts.hub import lease

BUCKET = "hub-example"
BUCKETS = ("hub-one", "hub-two")


class Loop:
    def __init__(self, bus: Bus, source, kind: str) -> None:
        self._bus = bus
        self._source = source
        # ok: hub-store-opened-by-a-readable-name
        self._state = bus.state(BUCKET)
        # ok: hub-store-opened-by-a-readable-name
        self._keyword = bus.state(bucket=BUCKET)
        # ok: hub-store-opened-by-a-readable-name
        self._leases = bus.state(lease.BUCKET)
        # ok: hub-store-opened-by-a-readable-name
        self._slots = self._bus.state("account-slots")
        # ok: hub-store-opened-by-a-readable-name
        self._literal = self._bus.state(bucket="account-slots")
        # ok: hub-store-opened-by-a-readable-name
        self._claims = bus.for_swarm("rig").state("spoke-work")
        for bucket in BUCKETS:
            # ok: hub-store-opened-by-a-readable-name
            bus.state(bucket)
        # ok: hub-store-opened-by-a-readable-name
        self._doc = self._source.state(kind)
        # ruleid: hub-store-opened-by-a-readable-name
        self._built = bus.state(f"hub-{kind}")
        # ruleid: hub-store-opened-by-a-readable-name
        self._keyed = bus.state(bucket=f"hub-{kind}")
        # ruleid: hub-store-opened-by-a-readable-name
        self._passed = self._bus.state(kind)
        # ruleid: hub-store-opened-by-a-readable-name
        self._joined = bus.for_swarm("rig").state("hub-" + kind)
        # ruleid: hub-store-opened-by-a-readable-name
        self._called = bus.state(lease.name(kind))
        for built in lease.names(kind):
            # ruleid: hub-store-opened-by-a-readable-name
            bus.state(built)
