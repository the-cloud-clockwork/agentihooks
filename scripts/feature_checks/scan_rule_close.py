from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close


def closes() -> bool:
    from scripts.swarm import done_gate, fresh_proof

    original = tests_only_close.github
    original_sources = tests_only_close.sources

    def github(path: str, changed: str, runtime: str) -> Any:
        if any(f"/actions/workflows/{name}/" in path for name in ("semgrep.yml", "test.yml")):
            return {"workflow_runs": []}
        if f"/actions/runs/{tests_only_close.RUN['id']}/jobs?" in path:
            return {
                "jobs": [{"id": 8, "name": "tests leg 1", "conclusion": "success", "steps": list[dict[str, Any]]()}]
            }
        return original(path, changed, runtime)

    for folder in done_gate.RULES:
        rule = folder + "close-probe.yml"
        consumers: dict[str, Any] = {
            "units": [],
            "tests": {f"{tests_only_close.TEST}::test_probe": {"units": [], "files": [rule]}},
        }

        def sources(runtime: str) -> dict[str, str]:
            found = original_sources(runtime)
            found.update(
                {
                    rule: "rules:\n  - id: close-probe\n    languages: [python]\n    message: probe\n    severity: ERROR\n    pattern: bad()\n",
                    rule.removesuffix(".yml") + ".py": "# ruleid: close-probe\nbad()\n",
                    tests_only_close.TEST: f"import subprocess\ndef test_probe():\n    subprocess.run({['semgrep', 'test', '--strict', rule]!r}, check=True)\n",
                }
            )
            return found

        with (
            patch.object(tests_only_close, "CONSUMERS", consumers),
            patch.object(tests_only_close, "github", github),
            patch.object(tests_only_close, "sources", sources),
        ):
            green = tests_only_close.refusal(rule, beside=tests_only_close.TEST)
            unjudged = tests_only_close.refusal(rule, log="", beside=tests_only_close.TEST)
            mixed = tests_only_close.refusal(rule, beside=tests_only_close.RUNTIME)
        if green or not unjudged or fresh_proof.NAMELESS in unjudged or fresh_proof.NAMELESS not in mixed:
            return False
    return True
