"""The HOME bin: ledgers hidden from HOME, kept 30 days, then deleted for good."""

import threading

from scripts.swarm_ledger import ledger_life

KEEP_DAYS = ledger_life.TRASH_DAYS
DAY_MS = ledger_life.DAY_MS
LOCK = threading.Lock()


def restored():
    from scripts.swarm_ledger.repository import bin_storage

    return bin_storage.restored()


def entries():
    from scripts.swarm_ledger.repository import bin_storage

    return bin_storage.entries()


def marks() -> ledger_life.Marks:
    from scripts.swarm_ledger.repository import bin_storage

    return bin_storage.marks()


def days_left(deleted_at, now):
    return max(0, -((now - deleted_at - KEEP_DAYS * DAY_MS) // DAY_MS))


def delete(slug, now=None):
    from scripts.swarm_ledger import storage

    repository = storage.default()

    return repository.delete(slug, now)


def require_local(slug: str) -> None:
    from scripts.swarm_ledger import ledger_link

    if ledger_link.remote():
        raise SystemExit(f"remote ledger clients must use /api/v1/ledgers/{slug}/lifecycle/actions")


def restore(slug, now=None):
    require_local(slug)
    from scripts.swarm_ledger import storage

    repository = storage.default()

    return repository.restore(slug, now)


def purge_expired(now=None):
    from scripts.swarm_ledger.repository import bin_storage

    return bin_storage.purge_expired(now)


def _answered(question):
    return any(not a.get("deleted") and a.get("text", "").strip() for a in question.get("answers", []))


def finished(doc):
    items = [i for key in ("phases", "followups", "tasks") for i in doc.get(key, []) if not i.get("out_of_scope")]
    questions = [q for q in doc.get("questions", []) if not q.get("out_of_scope")]
    return (
        bool(items)
        and all(i.get("done") is True or i.get("state") == "done" for i in items)
        and all(_answered(q) for q in questions)
    )
