import copy
import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, run_tests, scheduler
from scripts.ci_lab.collection_inputs import cached_cases
from scripts.ci_lab.objects import manifest_folder
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_scheduler import (
    FIRST_TEST,
    HEAD_A,
    OTHER_TEST,
    REPO,
    SLUG,
    SUITE_MANIFEST,
    Run,
    key,
    plan,
)
from tests.ci_lab.test_scheduler import lab as lab


@pytest.mark.feature("lab-stale-test-names")
def test_cached_parameter_units_cover_their_manifest_cases() -> None:
    cases = {"tests/test_values.py::test_value[1]", "tests/test_values.py::test_value[2]"}
    unit = Unit("test", "key", ("tests/test_values.py",), json.dumps({"tests": dict.fromkeys(cases)}))

    assert cached_cases((unit,), lambda kind, key: True) == cases
    assert cached_cases((unit,), lambda kind, key: None) == set()


@pytest.mark.feature("lab-stale-test-names")
def test_cached_whole_units_without_manifest_cases_keep_their_module_coverage() -> None:
    unit = Unit("test", "key", ("tests/test_values.py",), '{"tests": {}}')

    assert cached_cases((unit,), lambda kind, key: True) == {"tests/test_values.py"}


@pytest.mark.feature("lab-stale-test-names")
@pytest.mark.parametrize("member", ["tests/test_values.py", "tests/test_values.py@ci-lab-shard-0-2"])
def test_a_parameter_unit_reports_only_files_its_recorded_cases_lack(tmp_path: Path, member: str) -> None:
    for name in ("known.json", "new.json", "foreign.json"):
        (tmp_path / name).write_text("{}")
    manifest = {
        "tests": {
            "tests/test_values.py::test_value[1]": {"files": ["known.json"]},
            "tests/test_other.py::test_other": {"files": ["foreign.json"]},
        }
    }

    found = run_tests.outside({"known.json", "new.json", "foreign.json"}, (member,), tmp_path, manifest)

    assert found == ("foreign.json", "new.json")


@pytest.mark.feature("lab-stale-test-names")
@pytest.mark.parametrize("member", ["tests/test_alpha.py", "tests/test_alpha.py@ci-lab-shard-0-2"])
def test_a_file_a_parameter_unit_opened_reaches_its_recorded_cases(lab: Callable[..., Run], member: str) -> None:
    payload = json.dumps({"tests": {FIRST_TEST: SUITE_MANIFEST["tests"][FIRST_TEST]}})
    digest = hashlib.sha256(payload.encode()).hexdigest()
    item = Unit(expand_tests.KIND, key(expand_tests.KIND, 1), (member,), payload, digest)
    run = lab({HEAD_A: replace(plan({"unit": (item,)}), manifest="dev")})
    packed = dep_manifest.pack(copy.deepcopy(SUITE_MANIFEST))
    run.lab.objects.write_once(f"{manifest_folder(SLUG)}dev.json", json.dumps(packed).encode())
    run.push(HEAD_A)
    run.tick(1000)
    [grant] = run.lease()
    run.finish(grant, "passed", {"seconds": 1.0, "outside": ["docs/p.md"]})
    run.tick(1100)

    stored = scheduler.StoredManifests(run.lab.objects)(REPO, ["dev"])

    assert stored is not None
    assert stored["tests"][FIRST_TEST]["outside"] == ["docs/p.md"]
    assert stored["tests"][OTHER_TEST] == SUITE_MANIFEST["tests"][OTHER_TEST]
