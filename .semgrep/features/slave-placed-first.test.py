from typing import Any


def _bad_untitled(slave_bare: str, master: str) -> dict[str, Any]:
    # ruleid: feature-slave-placed-first
    return {"id": slave_bare, "master": master}


def good_titled(slave_bare: str, master: str) -> dict[str, Any]:
    # ok: feature-slave-placed-first
    return {"id": slave_bare, "title": f"slave of master {master}", "master": master}
