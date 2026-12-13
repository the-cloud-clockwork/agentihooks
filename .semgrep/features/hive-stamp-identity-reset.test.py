import os
import socket


# ruleid: feature-hive-stamp-identity-reset
def stamp_fresh(stamp: dict[str, object]) -> bool:
    return stamp.get("failed") == [] and stamp.get("manifest_sha") == "manifest"


# ok: feature-hive-stamp-identity-reset
def stamp_fresh(stamp: dict[str, object]) -> bool:
    return (
        stamp.get("failed") == []
        and (not os.environ.get("AGENTIHOOKS_HIVE_ID") or stamp.get("hostname") == socket.gethostname())
        and stamp.get("manifest_sha") == "manifest"
    )


def stale_write() -> dict[str, object]:
    # ruleid: feature-hive-stamp-identity-reset
    return {"manifest_sha": "manifest", "ok_at": 100, "failed": []}


def current_write() -> dict[str, object]:
    # ok: feature-hive-stamp-identity-reset
    return {"manifest_sha": "manifest", "ok_at": 100, "failed": [], "hostname": socket.gethostname()}
