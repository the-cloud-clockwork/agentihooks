"""The lab heads names leaf holds the names the events bus, the lab scheduler and the lab relay bind."""

import ast
from pathlib import Path
from types import ModuleType

import pytest

from scripts.ci_lab import relay, scheduler
from scripts.events import lab_names, nats

pytestmark = pytest.mark.unit

LAB_NAMES = {"LAB_STREAM", "LAB_SUBJECT", "LAB_CONSUMER", "RELAY_CONSUMER", "RELAY_SUBJECT", "LAB_DURABLES"}
BINDERS = (
    (nats, LAB_NAMES, {}),
    (scheduler, {"DURABLE", "SUBJECT"}, {"DURABLE": "LAB_CONSUMER", "SUBJECT": "LAB_SUBJECT"}),
    (relay, {"DURABLE", "SUBJECT"}, {"DURABLE": "RELAY_CONSUMER", "SUBJECT": "RELAY_SUBJECT"}),
)


@pytest.mark.feature("lab-scheduler-nats-grants")
def test_the_leaf_holds_the_stream_durables_and_subjects_the_events_bus_binds() -> None:
    leaf = (
        lab_names.LAB_STREAM,
        lab_names.LAB_SUBJECT,
        lab_names.LAB_CONSUMER,
        lab_names.RELAY_CONSUMER,
        lab_names.RELAY_SUBJECT,
        lab_names.LAB_DURABLES,
    )
    bus = (
        nats.LAB_STREAM,
        nats.LAB_SUBJECT,
        nats.LAB_CONSUMER,
        nats.RELAY_CONSUMER,
        nats.RELAY_SUBJECT,
        nats.LAB_DURABLES,
    )
    assert leaf == bus


@pytest.mark.feature("lab-scheduler-nats-grants")
def test_the_leaf_holds_the_durable_and_subject_the_lab_scheduler_binds() -> None:
    assert (lab_names.LAB_CONSUMER, lab_names.LAB_SUBJECT) == (scheduler.DURABLE, scheduler.SUBJECT)


@pytest.mark.feature("lab-scheduler-nats-grants")
def test_the_leaf_holds_the_durable_and_subject_the_lab_relay_binds() -> None:
    assert (lab_names.RELAY_CONSUMER, lab_names.RELAY_SUBJECT) == (relay.DURABLE, relay.SUBJECT)


@pytest.mark.feature("lab-durable-names-one-source")
@pytest.mark.parametrize(("module", "names", "bound"), BINDERS, ids=["nats", "scheduler", "relay"])
def test_the_events_bus_scheduler_and_relay_declare_no_lab_durable_or_subject_of_their_own(
    module: ModuleType, names: set[str], bound: dict[str, str]
) -> None:
    tree = ast.parse(Path(str(module.__file__)).read_text())
    imported = {
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("lab_names")
        for alias in node.names
    }
    assigned = sorted(
        (target.id, ast.unparse(value))
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
        for targets in (node.targets if isinstance(node, ast.Assign) else [node.target])
        for target, value in (
            zip(targets.elts, node.value.elts, strict=True)
            if isinstance(targets, ast.Tuple) and isinstance(node.value, ast.Tuple)
            else [(targets, node.value)]
        )
        if isinstance(target, ast.Name) and target.id in names
    )
    assert assigned == sorted(bound.items())
    assert imported >= (set(bound.values()) or names)
