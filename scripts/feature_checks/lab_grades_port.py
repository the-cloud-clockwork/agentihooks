"""Live check that a grade url naming the CI lab's lease port is answered on the metrics port, asked of the installed
code over one made up grade."""

import json
from functools import partial
from typing import Any
from urllib.parse import urlsplit

HEAD = "a" * 40
GRADE = {"run": "probe", "conclusion": "success"}


def answered() -> bool:
    """Whether the swarm asks such a url on the metrics port, and that port answers the grade and no lease call."""
    from scripts.ci_lab import contract, metrics, service
    from scripts.swarm import lab_wait

    def grades(head: str) -> list[dict[str, Any]]:
        return [GRADE] if head == HEAD else []

    asked = urlsplit(lab_wait.address(f"https://lab:{contract.SCHEDULER_PORT}/grades/{HEAD}"))
    ask = partial(metrics.respond, lambda: None, metrics.Registry(), graded=partial(service.graded, grades))
    status, _, body = ask("GET", asked.path)
    told = json.loads(body) == {"head": HEAD, "grades": [GRADE]}
    return asked.port == contract.METRICS_PORT and status == 200 and told and ask("POST", "/lease")[0] == 404
