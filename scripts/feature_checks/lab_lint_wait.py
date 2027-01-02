from typing import Any
from unittest.mock import patch

from scripts.swarm import lab_wait, waits

HEAD = "a" * 40
GRADE = f"http://lab:8800/grades/{HEAD}"


def completed() -> bool:
    target = f"{GRADE}#lint"
    grade: dict[str, Any] = {
        "head": HEAD,
        "conclusion": None,
        "checks": {
            "lint": {"status": "completed", "conclusion": "success"},
            "mutation": {"status": "queued", "conclusion": None},
        },
    }
    with patch.object(lab_wait, "grades", return_value=[grade]):
        if lab_wait.resolution(target) != f"lab grade {target}, now green" or lab_wait.resolution(GRADE):
            return False
        grade["checks"]["lint"]["conclusion"] = "failure"
        if lab_wait.resolution(target) != f"lab grade {target}, now red; failed lint":
            return False
        grade["checks"]["lint"] = {"status": "in_progress", "conclusion": None}
        if lab_wait.resolution(target):
            return False
        grade["checks"]["lint"] = {"status": "completed", "conclusion": "success"}
        grade["head"] = "b" * 40
        if lab_wait.resolution(target):
            return False
    return (
        not waits.target_problem("lab", target, "", {}, None)
        and lab_wait.address(target) == f"http://lab:9108/grades/{HEAD}"
    )
