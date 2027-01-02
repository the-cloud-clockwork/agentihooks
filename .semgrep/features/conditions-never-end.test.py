import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

# ruleid: feature-conditions-never-end
from scripts import ttl

# ruleid: feature-conditions-never-end
from scripts.ttl import standing_end

# ruleid: feature-conditions-never-end
TTL_FILE = ".ttl.json"
# ruleid: feature-conditions-never-end
ENDS_FILE = "condition-ends.json"
# ok: feature-conditions-never-end
FILTER_SUFFIX = ".filter.yaml"


# ruleid: feature-conditions-never-end
def runtime_ends(directory):
    return {}


# ruleid: feature-conditions-never-end
def expire_runtime(now_ms):
    return []


# ruleid: feature-conditions-never-end
def _record_ttl(directory, updates):
    return None


# ok: feature-conditions-never-end
def scan_layers(layers):
    found = []
    for source, directory in layers:
        for filename in sorted(os.listdir(directory)):
            path = directory / filename
            # ruleid: feature-conditions-never-end
            if path.stat().st_mtime < 1:
                continue
            # ruleid: feature-conditions-never-end
            if time.time() > 1_799_452_800:
                continue
            # ruleid: feature-conditions-never-end
            found.append({"file": filename, "source": source, "ends": None})
    return found


# ok: feature-conditions-never-end
def rebuild(cache, index):
    # ok: feature-conditions-never-end
    now_ns = time.time_ns()
    # ruleid: feature-conditions-never-end
    record = {"index": index, "built": now_ns, "expires": None}
    # ruleid: feature-conditions-never-end
    stamp = datetime.now(timezone.utc)
    # ok: feature-conditions-never-end
    cache.write_text(json.dumps({"index": index, "version": 7}))
    return record, stamp


# ok: feature-conditions-never-end
def remove_condition(path: Path) -> dict[str, str]:
    path.unlink()
    return {"removed": str(path)}
