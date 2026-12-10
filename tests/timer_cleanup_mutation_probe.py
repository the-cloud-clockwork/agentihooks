import ast
import hashlib
import inspect
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.hub import test_timer_cleanup, test_timers


def test_timer_cleanup_deletion_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    original = test_timers.test_timer_callbacks_receive_the_current_lease_guard
    source = inspect.getsource(original)
    tree = ast.parse(source)
    function = tree.body[0]
    assert isinstance(function, ast.FunctionDef)
    guarded = [node for node in function.body if isinstance(node, ast.Try)]
    assert len(guarded) == 1
    assert len(guarded[0].finalbody) == 1
    assert ast.unparse(guarded[0].finalbody[0]) == "hub.stop()"
    guarded[0].finalbody = [ast.Pass()]
    ast.fix_missing_locations(tree)
    namespace = dict(vars(test_timers))
    exec(compile(tree, "<delete-timer-test-hub-stop>", "exec"), namespace)
    mutant = namespace[original.__name__]
    with monkeypatch.context() as clean:
        test_timer_cleanup.test_timer_guard_test_ends_its_detached_hub(clean)
    with monkeypatch.context() as planted:
        planted.setattr(test_timers, original.__name__, mutant)
        with pytest.raises(AssertionError):
            test_timer_cleanup.test_timer_guard_test_ends_its_detached_hub(planted)
    report = Path(os.environ["PROOF_REPORT_DIR"])
    report.mkdir(parents=True, exist_ok=True)
    evidence = {
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "mutation": "delete hub.stop from timer guard test finally",
        "baseline_passed": 1,
        "executed": 1,
        "killed": 1,
        "survived": 0,
    }
    (report / "timer-cleanup-mutation.json").write_text(json.dumps(evidence, indent=2))
    print(json.dumps(evidence), flush=True)
