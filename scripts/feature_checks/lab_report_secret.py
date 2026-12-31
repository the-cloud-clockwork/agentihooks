"""Live check that the CI lab serves a stored unit report whole when one of its strings holds a secret, asked of the
installed code over one made up report."""

import json
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

UNIT = "test-v1-" + "a" * 64
OPENING = "-----BEGIN " + "PRIVATE KEY-----"
BODY = "made up body"


def _stored(output: str) -> dict[str, object]:
    return {"report": {"cases": [{"id": "first", "output": output}, {"id": "last", "output": "kept"}]}, "seconds": 1.5}


def whole() -> bool:
    """Whether the metrics port answers a report that holds an unfinished private key as JSON, with that key hidden and
    everything beside it as it was stored."""
    from scripts.ci_lab import metrics, unit_reports
    from scripts.ci_lab.objects import LocalObjects, unit_path

    path = unit_path("test", UNIT, "report")
    with TemporaryDirectory() as folder:
        objects = LocalObjects(Path(folder))
        objects.write_once(path, json.dumps(_stored(f"wrote\n{OPENING}\n{BODY}")).encode())
        stored = partial(unit_reports.read, objects)
        status, _, body = metrics.respond(lambda: None, metrics.Registry(), "GET", f"/{path}", stored=stored)
    try:
        told = json.loads(body)
    except ValueError:
        return False
    return status == 200 and BODY.encode() not in body and told == _stored("wrote\n[REDACTED:private_key]")
