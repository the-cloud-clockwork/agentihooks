from scripts import seat_priority as p
from scripts.swarm import naming


def holds() -> bool:
    slug = "probe"
    expert = p.Request(f"{slug}/{naming.seat_label('expert', 1)}", "expert")
    second = p.Request(f"{slug}/{naming.seat_label('expert', 2)}", "expert")
    worker = p.Request(f"{slug}/{naming.seat_label('eng', 1)}", "eng")
    wait = p.Wait(expert, 1, "no room")
    resource = f"swarm:{slug}"
    return (
        p.decide(worker, p.Room(resource, 20, 10, waits=(wait,))).allowed
        and p.decide(worker, p.Room(resource, 20, 19, waits=(wait,))).allowed
        and p.decide(expert, p.Room(resource, 20, 19, waits=(wait,))).allowed
        and p.decide(worker, p.Room(resource, 20, 18, waits=(wait, p.Wait(second, 2, "no room")))).allowed
        and p.decide(worker, p.Room(resource, 20, 18, waits=(wait, wait))).allowed
        and p.decide(worker, p.Room(resource, 1, 0, waits=(wait,))).allowed
        and not p.decide(worker, p.Room(resource, 1, 1, waits=(wait,))).allowed
    )


check = holds
