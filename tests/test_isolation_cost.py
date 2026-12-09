from collections import Counter
from collections.abc import Callable, Iterator
from inspect import unwrap
from pathlib import Path
from time import process_time
from typing import cast

import pytest

from tests.conftest import _isolate_real_user_paths


@pytest.mark.feature("test-isolation-resolves-once")
def test_each_home_is_resolved_once_for_each_confinement_check(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    root = tmp_path / "nested"
    root.mkdir()
    calls: Counter[Path] = Counter()
    original = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        calls[path] += 1
        return original(path, strict=strict)

    started = process_time()
    with pytest.MonkeyPatch.context() as measured:
        measured.setattr(Path, "resolve", resolve)
        with pytest.MonkeyPatch.context() as isolated:
            setup = cast(
                Callable[[Path, pytest.MonkeyPatch, pytest.FixtureRequest], Iterator[None]],
                unwrap(_isolate_real_user_paths),
            )
            fixture = setup(root, isolated, request)
            next(fixture)
            next(fixture, None)
    assert calls[root / "_home" / ".codex"] == 2, {
        "resolutions": calls[root / "_home" / ".codex"],
        "fixture_cpu_seconds": process_time() - started,
        "all_resolutions": sum(calls.values()),
    }
