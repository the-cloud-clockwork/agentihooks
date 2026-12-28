"""Live check that the mutation planner counts the fixed time of a statistics job when it picks how many to open."""

import json
import os
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules
from scripts.feature_checks.mutation_traces_reaching import TEST_ONLY


def counted() -> bool:
    """Whether thirty test files of 64 seconds, ten jobs by their tests alone, open five once a job's fixed time counts."""
    held = find_spec("pytest") and find_spec("mutmut")
    missing: dict[str, Any] = {} if held else {name: Mock() for name in TEST_ONLY}
    tests = [f"tests/test_{index:02}.py" for index in range(30)]
    with TemporaryDirectory() as folder, patch.dict(os.environ), loaded_modules.lent(missing):
        from scripts.ci_mutation import plan

        os.environ.pop("MUTATION_STATS_CACHE", None)
        root = Path(folder)
        (root / "tests").mkdir()
        for test in tests:
            (root / test).write_text("def test_x(): pass\n")
        (root / ".test_durations").write_text(json.dumps({f"{test}::test_x": 64 for test in tests}))
        with patch.object(plan, "shard_workers", return_value=3):
            now, _ = plan.stats_part_count(root, tests, 60, 10)
            with patch.object(plan, "STATS_JOB_FIXED_SECONDS", 0.0):
                without, _ = plan.stats_part_count(root, tests, 60, 10)
    return (now, without) == (5, 10)
