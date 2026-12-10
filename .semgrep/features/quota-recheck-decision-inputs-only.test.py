def snapshot_authority(found):
    details = {}
    # ruleid: feature-quota-recheck-decision-inputs-only
    return {**found, "details": details}


def snapshot_authority(found):
    details = {}
    # ok: feature-quota-recheck-decision-inputs-only
    return {"numeric": found["numeric"], "heads": found["heads"], "reservations": found["reservations"], "details": details}


def refresh(slug, config, store, ledger, runtime, now_ms, deadline):
    found = gather(slug, config, store, ledger, runtime, now_ms)
    fresh = gather(slug, config, store, ledger, runtime, now_ms)
    # ruleid: feature-quota-recheck-decision-inputs-only
    if found != fresh:
        raise RevisionConflict("quota inputs changed while computing")


def refresh(slug, config, store, ledger, runtime, now_ms, deadline):
    found = gather(slug, config, store, ledger, runtime, now_ms)
    fresh = gather(slug, config, store, ledger, runtime, now_ms)
    # ruleid: feature-quota-recheck-decision-inputs-only
    if fresh != found:
        raise RevisionConflict("quota inputs changed while computing")


def refresh(slug, config, store, ledger, runtime, now_ms, deadline):
    found = gather(slug, config, store, ledger, runtime, now_ms)
    fresh = gather(slug, config, store, ledger, runtime, now_ms)
    # ruleid: feature-quota-recheck-decision-inputs-only
    if found == fresh:
        return []
    raise RevisionConflict("quota inputs changed while computing")


def refresh(slug, config, store, ledger, runtime, now_ms, deadline):
    found = gather(slug, config, store, ledger, runtime, now_ms)
    fresh = gather(slug, config, store, ledger, runtime, now_ms)
    # ruleid: feature-quota-recheck-decision-inputs-only
    if fresh == found:
        return []
    raise RevisionConflict("quota inputs changed while computing")


def refresh(slug, config, store, ledger, runtime, now_ms, deadline):
    found = gather(slug, config, store, ledger, runtime, now_ms)
    fresh = gather(slug, config, store, ledger, runtime, now_ms)
    # ok: feature-quota-recheck-decision-inputs-only
    if snapshot_authority(fresh) != snapshot_authority(found):
        raise RevisionConflict("quota inputs changed while computing")
