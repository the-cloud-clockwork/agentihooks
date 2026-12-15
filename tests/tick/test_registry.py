import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest


@dataclass(frozen=True)
class SampleStep:
    name: str
    needs: frozenset[str] = frozenset()
    writes: frozenset[str] = frozenset()
    reads: frozenset[str] = frozenset()
    lane: str = "local"
    group: str = "observe"
    budget_s: float = 1.0
    interval_s: float = 0.0

    def run(self, ctx: object) -> object:
        return ctx


def registry() -> Any:
    return import_module("scripts.tick.registry")


def test_empty_registry() -> None:
    subject = registry().Registry()
    assert subject.validate() is None
    assert subject.waves() == ()


def test_waves_keep_registration_order_and_dependency_barriers() -> None:
    subject = registry().Registry()
    first = SampleStep("first")
    second = SampleStep("second")
    third = SampleStep("third", frozenset({"first"}))
    fourth = SampleStep("fourth", frozenset({"second", "third"}))
    for step in (first, second, third, fourth):
        subject.register(step)
    assert subject.waves() == ((first, second), (third,), (fourth,))
    assert subject.waves() == ((first, second), (third,), (fourth,))
    assert subject.steps() == (first, second, third, fourth)


def test_a_step_has_no_order_field() -> None:
    step_module = import_module("scripts.tick.step")
    assert "order" not in step_module.Step.__dict__
    assert "reads" in step_module.Step.__dict__


def test_unordered_reader_and_writer_refused() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", writes=frozenset({"tasks"})))
    subject.register(SampleStep("b", reads=frozenset({"tasks", "agents"})))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Unordered reader and writer in lane local for tasks: a, b"


def test_a_writer_read_first_is_refused_in_either_position() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", reads=frozenset({"swarm"})))
    subject.register(SampleStep("b", writes=frozenset({"swarm"})))
    with pytest.raises(ValueError) as error:
        subject.steps()
    assert str(error.value) == "Unordered reader and writer in lane local for swarm: a, b"


def test_crossed_reader_writer_domains_from_both_directions_are_joined_and_sorted() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", writes=frozenset({"tasks", "config"}), reads=frozenset({"alpha"})))
    subject.register(SampleStep("b", reads=frozenset({"config", "zeta"}), writes=frozenset({"alpha", "beta"})))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Unordered reader and writer in lane local for alpha, config: a, b"


def test_crossed_reader_writer_domains_from_only_one_direction_are_refused() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", writes=frozenset({"tasks", "config"})))
    subject.register(SampleStep("b", reads=frozenset({"tasks", "config", "other"})))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Unordered reader and writer in lane local for config, tasks: a, b"


def test_ordered_reader_and_writer_accepted_across_lanes() -> None:
    subject = registry().Registry()
    writer = SampleStep("a", writes=frozenset({"tasks"}))
    reader = SampleStep("b", frozenset({"a"}), reads=frozenset({"tasks"}))
    remote = SampleStep("c", frozenset({"a"}), reads=frozenset({"tasks"}), lane="remote")
    for step in (writer, reader, remote):
        subject.register(step)
    assert subject.waves() == ((writer,), (reader, remote))


def test_unordered_reader_and_writer_in_other_lanes_refused() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", writes=frozenset({"tasks"})))
    subject.register(SampleStep("b", reads=frozenset({"tasks"}), lane="remote"))
    with pytest.raises(ValueError) as error:
        subject.waves()
    assert str(error.value) == "Unordered reader and writer in lanes local and remote for tasks: a, b"


def test_unordered_writers_in_other_lanes_refused() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", writes=frozenset({"tasks"})))
    subject.register(SampleStep("b", writes=frozenset({"tasks"}), lane="remote"))
    with pytest.raises(ValueError) as error:
        subject.waves()
    assert str(error.value) == "Unordered writers in lanes local and remote for tasks: a, b"


def test_ordered_puts_each_step_after_the_steps_it_needs() -> None:
    late = SampleStep("late", frozenset({"early", "elsewhere"}))
    early = SampleStep("early")
    free = SampleStep("free")
    assert registry().ordered([late, early, free]) == (early, late, free)
    assert registry().ordered([free, early]) == (free, early)
    assert registry().ordered([]) == ()


def test_ordered_refuses_a_cycle() -> None:
    a, b = SampleStep("a", frozenset({"b"})), SampleStep("b", frozenset({"a"}))
    with pytest.raises(ValueError) as error:
        registry().ordered([a, b, SampleStep("c")])
    assert str(error.value) == "Dependency cycle: a, b"


def test_ordered_cycle_without_a_free_step_raises_the_cycle_message() -> None:
    a, b = SampleStep("a", frozenset({"b"})), SampleStep("b", frozenset({"a"}))
    with pytest.raises(ValueError) as error:
        registry().ordered([a, b])
    assert str(error.value) == "Dependency cycle: a, b"


def test_module_steps_reads_the_shared_registry() -> None:
    module = registry()
    assert module.steps() == module.registry.steps()


def test_equal_orders_keep_registration_order() -> None:
    subject = registry().Registry()
    first, second = SampleStep("z"), SampleStep("a")
    subject.register(first)
    subject.register(second)
    assert subject.waves() == ((first, second),)


def test_duplicate_names_refused() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("same"))
    subject.register(SampleStep("same", lane="remote"))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Duplicate step name: same"


@pytest.mark.parametrize(
    "steps,message",
    [
        ((SampleStep("a", frozenset({"a"})),), "Dependency cycle: a"),
        (
            (SampleStep("a", frozenset({"b"})), SampleStep("b", frozenset({"a"}))),
            "Dependency cycle: a, b",
        ),
        ((SampleStep("a", frozenset({"missing"})),), "Unknown dependency for a: missing"),
    ],
)
def test_invalid_dependencies_refused(steps: tuple[SampleStep, ...], message: str) -> None:
    subject = registry().Registry()
    for step in steps:
        subject.register(step)
    with pytest.raises(ValueError) as error:
        subject.waves()
    assert str(error.value) == message


def test_same_lane_shared_writers_require_needs_path() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", writes=frozenset({"agents", "tasks"})))
    subject.register(SampleStep("b", writes=frozenset({"tasks", "config"})))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Unordered writers in lane local for tasks: a, b"


def test_validation_continues_after_unrelated_lane_pair() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("remote", lane="remote"))
    subject.register(SampleStep("a", writes=frozenset({"agents", "tasks"})))
    subject.register(SampleStep("b", writes=frozenset({"agents", "tasks"})))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Unordered writers in lane local for agents, tasks: a, b"


def test_multiple_unknown_dependencies_reported_in_order() -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", frozenset({"z", "b"})))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Unknown dependency for a: b, z"


@pytest.mark.parametrize("budget", [0.0, -1.0, float("nan"), float("inf"), float("-inf")])
def test_step_budget_must_be_finite_and_positive(budget: float) -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", budget_s=budget))
    with pytest.raises(ValueError) as error:
        subject.validate()
    assert str(error.value) == "Invalid budget for a: expected finite positive seconds"


@pytest.mark.parametrize("interval", [-1.0, float("nan"), float("inf"), float("-inf")])
def test_step_interval_must_be_finite_and_nonnegative(interval: float) -> None:
    subject = registry().Registry()
    subject.register(SampleStep("a", interval_s=interval))
    with pytest.raises(ValueError) as error:
        subject.waves()
    assert str(error.value) == "Invalid interval for a: expected finite nonnegative seconds"


@pytest.mark.parametrize("reverse", [False, True])
def test_transitive_needs_orders_shared_writers(reverse: bool) -> None:
    subject = registry().Registry()
    steps = (
        SampleStep("a", writes=frozenset({"agents"})),
        SampleStep("bridge", frozenset({"a"})),
        SampleStep("b", frozenset({"bridge"}), frozenset({"agents"})),
    )
    for step in reversed(steps) if reverse else steps:
        subject.register(step)
    assert subject.validate() is None
    assert subject.waves() == tuple((step,) for step in steps)


def test_disjoint_domains_are_independent_in_any_lane() -> None:
    subject = registry().Registry()
    steps = (
        SampleStep("a", writes=frozenset({"agents"})),
        SampleStep("b", writes=frozenset({"swarm"}), lane="remote"),
        SampleStep("c", writes=frozenset({"tasks"})),
    )
    for step in steps:
        subject.register(step)
    assert subject.waves() == (steps,)


def test_module_registry_api() -> None:
    module = registry()
    original = module.registry
    try:
        module.registry = module.Registry()
        step = SampleStep("only")
        module.register(step)
        assert module.validate() is None
        assert module.waves() == ((step,),)
    finally:
        module.registry = original


PROVIDER = (
    "from scripts.tick import registry\n"
    "from scripts.tick.steps import CallStep\n"
    "registry.register(CallStep('strays', 'agents', lambda tick, get: []))\n"
)


@pytest.fixture
def provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    name = f"registry_provider_{uuid4().hex}"
    (tmp_path / f"{name}.py").write_text(PROVIDER)
    monkeypatch.syspath_prepend(str(tmp_path))
    module = registry()
    monkeypatch.setattr(module, "registry", module.Registry())
    yield name
    sys.modules.pop(name, None)


def test_validation_loads_a_required_module_with_the_steps_a_step_needs(provider: str) -> None:
    module = registry()
    module.register(SampleStep("failed panes", frozenset({"strays"})))
    module.require(provider)
    assert provider not in sys.modules
    assert module.validate() is None
    assert provider in sys.modules
    assert [step.name for step in module.steps()] == ["failed panes", "strays"]


def test_waves_load_a_required_module_before_ordering(provider: str) -> None:
    module = registry()
    needer = SampleStep("failed panes", frozenset({"strays"}))
    module.register(needer)
    module.require(provider)
    first, second = module.waves()
    assert [step.name for step in first] == ["strays"]
    assert second == (needer,)


SWAPPED_IMPORT = """
from importlib import import_module
from scripts.tick import registry
real = registry.registry
first = {step.name for step in registry.steps()}
registry.registry = registry.Registry()
for name in import_module("scripts.tick.catalogue").step_modules():
    import_module(name)
registry.registry = real
assert first, "no steps loaded"
assert {step.name for step in registry.steps()} == first
"""


@pytest.mark.feature("tick-registry-loads-steps-on-module-import")
def test_a_first_read_keeps_every_step_when_the_step_modules_load_under_a_swapped_registry() -> None:
    """A process whose first registry read precedes any step module import, then imports every step module under a
    swapped registry as the catalogue check does, still holds every step in the module registry."""
    done = subprocess.run(
        [sys.executable, "-c", SWAPPED_IMPORT],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parents[2],
    )
    assert done.returncode == 0, done.stderr


ORDERED_PROVIDER = (
    "from scripts.tick import registry\n"
    "from scripts.tick.steps import CallStep\n"
    "registry.register(CallStep({name!r}, 'wrapper events', lambda tick, get: []))\n"
)


@pytest.mark.feature("tick-registry-orders-steps-by-required-module")
def test_steps_follow_the_required_module_order_whatever_module_imports_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step module imported directly before an earlier required one, as a test file collected first does, still
    lists its steps after the earlier module's."""
    first, second = (f"registry_ordered_{uuid4().hex}" for _ in range(2))
    for name, step in ((first, "master loop"), (second, "deliver pending scope")):
        (tmp_path / f"{name}.py").write_text(ORDERED_PROVIDER.format(name=step))
    monkeypatch.syspath_prepend(str(tmp_path))
    module = registry()
    monkeypatch.setattr(module, "registry", module.Registry())
    try:
        module.require(first)
        module.require(second)
        import_module(second)
        assert [step.name for step in module.steps()] == ["master loop", "deliver pending scope"]
        assert [step.name for wave in module.waves() for step in wave] == ["master loop", "deliver pending scope"]
    finally:
        sys.modules.pop(first, None)
        sys.modules.pop(second, None)
