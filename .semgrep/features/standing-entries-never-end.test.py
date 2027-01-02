import json

# ruleid: feature-standing-entries-never-end
from scripts import ttl

# ruleid: feature-standing-entries-never-end
from scripts.ttl import ends_at

# ok: feature-standing-entries-never-end
from scripts.inbox import note_age


def learn(entry, at):
    # ruleid: feature-standing-entries-never-end
    from scripts import ttl as lifetimes

    entry["ends_at"] = lifetimes.ends_at(at)
    return entry


# ok: feature-standing-entries-never-end
def learn_without_an_end(entry, at):
    return {**entry, "at": at, "age": note_age.days(at)}


# ok: feature-standing-entries-never-end
def stamp(lines, at):
    return json.dumps(dict.fromkeys(lines, {"at": at}))
