import base64
import logging
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close
from scripts.swarm import tests_only_proof

WORKFLOW = tests_only_close.WORKFLOW
OMITTED = f"job again of {WORKFLOW}"


def holds() -> bool:
    closed, named = observed("success")
    only, _ = observed("success", reachable_changed=False)
    waiting = [observed(ended)[0] for ended in ("", "skipped", "failure")]
    return (
        closed == ""
        and OMITTED in named
        and tests_only_proof.LEFT_OUT in named
        and OMITTED in only
        and tests_only_proof.LEFT_OUT in only
        and all(
            tests_only_close.CHANGED_JOB in answer and OMITTED in answer and tests_only_proof.LEFT_OUT in answer
            for answer in waiting
        )
    )


def observed(ended: str, reachable_changed: bool = True) -> tuple[str, str]:
    github = tests_only_close.github

    def read(path: str, changed: str, runtime: str) -> Any:
        if not reachable_changed and path.startswith(f"repos/o/r/contents/{WORKFLOW}?ref={tests_only_close.LANDED}%5E"):
            before = "on: push\njobs: {check: {steps: [{run: python ci/check.py}]}}\n"
            return {"content": base64.b64encode(before.encode()).decode()}
        return github(path, changed, runtime)

    with (
        patch.object(tests_only_close, "github", read),
        patch.object(logging.getLogger(tests_only_proof.__name__), "warning") as warning,
    ):
        refusal = tests_only_close.refusal(WORKFLOW, ran=ended)
        named = "\n".join(str(call.args[0]) % call.args[1:] for call in warning.call_args_list)
        return refusal, named
