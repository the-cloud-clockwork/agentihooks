"""The CI lab capacity a swarm tick reads from the lab scheduler, keeps in Redis and ships to ClickHouse."""

import json
from typing import Any, cast
from urllib.request import Request, urlopen

from scripts.ci_lab import contract
from scripts.swarm import metrics_outbox
from scripts.swarm_v2 import image_tag

__all__ = ["BEHIND", "CLASS", "FRESH_MS", "KEY", "TABLE", "TIMEOUT_S", "behind", "capture", "read", "rows", "status"]

KEY = "lab-capacity"
CLASS = "pull_request"
FRESH_MS = 600_000
BEHIND = "the lab is {minutes} minutes behind on hotfix, merge group or dev grading"
TIMEOUT_S = 3
DEV = "dev"
PUBLISHED_MS = 300_000
PATH = dict.fromkeys(("plan", "phase", "slice", "task"), "")
NO_WAIT = -1.0
TABLE = metrics_outbox.Table(
    "lab_capacity",
    (
        ("class", "String"),
        ("pending", "Int64"),
        ("running", "Int64"),
        ("predicted_wait_s", "Float64"),
        ("slots_total", "Int64"),
        ("slots_busy", "Int64"),
        ("utilisation", "Float64"),
    ),
)


def read(url: str, timeout_s: float = TIMEOUT_S) -> dict[str, Any]:
    """The capacity document the lab scheduler on the host of ``url`` serves at GET /capacity on its metrics port, which
    a hosted lab leaves open to the swarm while its lease port admits lab workers alone."""
    with urlopen(f"{contract.at_port(url, contract.METRICS_PORT)}/capacity", timeout=timeout_s) as reply:
        doc: Any = json.loads(reply.read())
    if not isinstance(doc, dict) or not isinstance(cast(dict[str, Any], doc).get("classes"), dict):
        raise ValueError("lab capacity document carries no classes")
    return cast(dict[str, Any], doc)


def rows(slug: str, doc: dict[str, Any], now_ms: int) -> list[dict[str, Any]]:
    """One lab_capacity row per scheduling class of capacity document ``doc``."""
    slots = doc["slots"]
    return [
        {
            "event_id": f"lab-capacity:{slug}:{now_ms}:{name}",
            "ledger": slug,
            "ts_ms": now_ms,
            **PATH,
            "class": name,
            "pending": int(entry["pending"]),
            "running": int(entry["running"]),
            "predicted_wait_s": NO_WAIT if entry["predicted_wait_s"] is None else float(entry["predicted_wait_s"]),
            "slots_total": int(slots["total"]),
            "slots_busy": int(slots["busy"]),
            "utilisation": float(doc["utilisation"]),
        }
        for name, entry in sorted(doc["classes"].items())
    ]


def status(store: Any, slug: str) -> dict[str, Any] | None:
    """The lab block of swarm ``slug``: the last capacity read and the last error, or None before any read."""
    raw = store.redis.get(store.key(slug, KEY))
    return json.loads(raw) if raw else None


def behind(reading: dict[str, Any] | None, now_ms: int) -> int:
    """Whole minutes a fresh lab reading predicts hotfix, merge group or dev grading waits."""
    if not reading or now_ms - reading.get("at", 0) > FRESH_MS:
        return 0
    waits = (
        reading["capacity"]["classes"].get(kind, {}).get("predicted_wait_s")
        for kind in ("hotfix", "queue", "promotion")
    )
    return max((max(int(wait_s) // 60, 0) for wait_s in waits if wait_s is not None), default=0)


def _opened(request: Request, timeout: float) -> Any:
    """A registry request within the lab read's own timeout, shorter than the one the resolver asks for."""
    return urlopen(request, timeout=min(timeout, TIMEOUT_S))


def _published(image: str) -> str:
    """The registry's digest of the tag ``image`` names, or of dev when it is pinned by digest alone, and the digest
    ``image`` runs when both hold the same images; empty when the registry does not answer."""
    name, _, running = image.partition("@")
    folder, slash, last = name.rpartition("/")
    base, _, tag = last.partition(":")
    repository = f"{folder}{slash}{base}"
    try:
        digest = image_tag.resolve(repository, tag or DEV, _opened)
        if digest == running:
            return digest
        same = image_tag.images(repository, digest, _opened) == image_tag.images(repository, running, _opened)
        return running if same else digest
    except image_tag.ImageUnresolved:
        return ""


def _build(kept: dict[str, Any], image: str, now_ms: int) -> dict[str, Any]:
    """The lab's running image beside the last published digest, read at most once in PUBLISHED_MS, and since when the
    running build is no longer the published one, 0 while it is or no digest was read."""
    if kept.get("running") != image:
        kept = {}
    published, read_at = kept.get("published", ""), kept.get("read_at", 0)
    if now_ms - read_at >= PUBLISHED_MS:
        published, read_at = _published(image) or published, now_ms
    level = published in ("", image.rpartition("@")[2])
    since = 0 if level else kept.get("since") or now_ms
    return {"running": image, "published": published, "read_at": read_at, "since": since}


def capture(store: Any, slug: str, url: str, now_ms: int) -> list[dict[str, Any]]:
    """Read the capacity at ``url`` into the swarm's lab block, with the lab's build beside the published one when the
    lab names its image, and return its rows; a failed read keeps the last capacity and records the error."""
    if not url:
        return []
    last = status(store, slug) or {}
    if last.get("url") != url:
        last = {}
    try:
        doc = read(url)
        found = rows(slug, doc, now_ms)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        block = {**last, "url": url, "error": str(exc), "error_at": now_ms}
        store.redis.set(store.key(slug, KEY), json.dumps(block))
        return []
    block = {"url": url, "at": now_ms, "capacity": doc, "error": "", "error_at": 0}
    if image := doc.get("image"):
        block["build"] = _build(last.get("build", {}), image, now_ms)
    elif build := last.get("build"):
        block["build"] = build
    store.redis.set(store.key(slug, KEY), json.dumps(block))
    return found
