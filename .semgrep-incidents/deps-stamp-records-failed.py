import json
import time
from pathlib import Path


def stamp_without_failures(stamp: Path, sha: str) -> None:
    # ruleid: deps-stamp-records-failed
    stamp.write_text(json.dumps({"manifest_sha": sha, "ok_at": time.time()}))


def stamp_built_first(stamp: Path, sha: str) -> None:
    # ruleid: deps-stamp-records-failed
    payload = {"manifest_sha": sha, "ok_at": time.time()}
    stamp.write_text(json.dumps(payload))


def stamp_built_by_keywords(stamp: Path, sha: str) -> None:
    # ruleid: deps-stamp-records-failed
    stamp.write_text(json.dumps(dict(manifest_sha=sha, ok_at=time.time())))


def stamp_with_failures(stamp: Path, sha: str, failed: list[str]) -> None:
    # ok: deps-stamp-records-failed
    stamp.write_text(json.dumps({"manifest_sha": sha, "ok_at": time.time(), "failed": failed}))
