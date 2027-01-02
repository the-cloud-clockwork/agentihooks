from scripts import ttl


class EnforcementError(Exception):
    pass


# ok: feature-enforcement-lifetimes
def set_ttl(enforcement_id, ttl_ms, *, operator, local=False, cwd=None):
    entry = {"created_at": 0}
    try:
        end = ttl.ends_at(0, ttl.within_max(ttl_ms), operator=operator)
    except ttl.TtlError as e:
        raise EnforcementError(str(e)) from e
    entry["ends_at"] = ttl.iso(end)
    return True


# ruleid: feature-enforcement-lifetimes
def set_ttl(enforcement_id, ttl_ms, *, operator, local=False, cwd=None):
    entry = {"created_at": 0}
    entry["ends_at"] = ttl.iso(ttl.ends_at(0, ttl_ms, operator=operator))
    return True


# ok: feature-enforcement-lifetimes
def set_never(enforcement_id, *, operator, local=False, cwd=None):
    if not operator:
        raise EnforcementError(ttl.NEVER_REFUSAL)
    return True


# ruleid: feature-enforcement-lifetimes
def set_never(enforcement_id, *, operator, local=False, cwd=None):
    return True


# ok: feature-enforcement-lifetimes
def expired(entry, now_ms):
    """Whether the entry has reached its end."""
    return not never(entry) and ends(entry) <= now_ms


# ruleid: feature-enforcement-lifetimes
def expired(entry, now_ms):
    return ends(entry) <= now_ms
