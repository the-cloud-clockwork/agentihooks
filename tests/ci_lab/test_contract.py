import ast
import importlib
import importlib.util
import inspect
import json
import os
import re
import textwrap
from pathlib import Path
from types import FunctionType

import pytest

from scripts import cli_delegates
from scripts.ci_lab import __main__ as lab_cli
from scripts.ci_lab import contract, lease_api

DOC = Path(__file__).resolve().parents[2] / "docs" / "reference" / "ci-lab.md"
LAB = Path(contract.__file__).resolve().parent
SERIES_TABLE = "### Lab series the rules read"
MISMATCH_SERIES = "`ci_lab_verdict_mismatch_total`"
SETTER = re.compile(r"`([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)`")
STALE_SHADOW_CLAIMS = (
    "no service builds a `Shadow`",
    "`ci_lab_verdict_mismatch_total` answers from no queue, lease or worker state and stays without samples",
)

EXPECTED_METRICS = {
    "ci_lab_units_queued": ("class",),
    "ci_lab_units_running": ("class",),
    "ci_lab_slots_total": (),
    "ci_lab_slots_busy": (),
    "ci_lab_slots_wanted": (),
    "ci_lab_queue_wait_seconds": ("class",),
    "ci_lab_unit_wait_seconds_total": ("class", "kind"),
    "ci_lab_unit_waits_total": ("class", "kind"),
    "ci_lab_unit_wait_seconds_bucket": ("class", "kind", "le"),
    "ci_lab_unit_duration_seconds": ("kind",),
    "ci_lab_unit_peak_memory_bytes": ("kind",),
    "ci_lab_job_memory_high_bytes": ("kind", "job"),
    "ci_lab_job_memory_readings_total": ("kind", "job"),
    "ci_lab_cache_hits_total": ("cache",),
    "ci_lab_cache_misses_total": ("cache",),
    "ci_lab_mirror_age_seconds": (),
    "ci_lab_node_mirror_age_seconds": ("node",),
    "ci_lab_core_seconds_total": ("class",),
    "ci_lab_heads_graded_total": ("class", "conclusion"),
    "ci_lab_units_redelivered_total": (),
    "ci_lab_units_lost_total": (),
    "ci_lab_units_overdue": ("kind", "middle", "slow", "limit"),
    "ci_lab_oldest_unit_age_seconds": ("kind", "middle", "slow", "limit"),
    "ci_lab_workers_ready": (),
    "ci_lab_github_rate_remaining": (),
    "ci_lab_verdict_mismatch_total": ("gate",),
    "ci_lab_load_age_seconds": (),
}

NAMED_CONSTANTS = {
    "UNITS_QUEUED": "ci_lab_units_queued",
    "UNITS_RUNNING": "ci_lab_units_running",
    "SLOTS_TOTAL": "ci_lab_slots_total",
    "SLOTS_BUSY": "ci_lab_slots_busy",
    "SLOTS_WANTED": "ci_lab_slots_wanted",
    "QUEUE_WAIT_SECONDS": "ci_lab_queue_wait_seconds",
    "UNIT_WAIT_SECONDS_TOTAL": "ci_lab_unit_wait_seconds_total",
    "UNIT_WAITS_TOTAL": "ci_lab_unit_waits_total",
    "UNIT_WAIT_SECONDS_BUCKET": "ci_lab_unit_wait_seconds_bucket",
    "UNIT_DURATION_SECONDS": "ci_lab_unit_duration_seconds",
    "UNIT_PEAK_MEMORY_BYTES": "ci_lab_unit_peak_memory_bytes",
    "JOB_MEMORY_HIGH_BYTES": "ci_lab_job_memory_high_bytes",
    "JOB_MEMORY_READINGS_TOTAL": "ci_lab_job_memory_readings_total",
    "CACHE_HITS_TOTAL": "ci_lab_cache_hits_total",
    "CACHE_MISSES_TOTAL": "ci_lab_cache_misses_total",
    "MIRROR_AGE_SECONDS": "ci_lab_mirror_age_seconds",
    "NODE_MIRROR_AGE_SECONDS": "ci_lab_node_mirror_age_seconds",
    "CORE_SECONDS_TOTAL": "ci_lab_core_seconds_total",
    "HEADS_GRADED_TOTAL": "ci_lab_heads_graded_total",
    "UNITS_REDELIVERED_TOTAL": "ci_lab_units_redelivered_total",
    "UNITS_LOST_TOTAL": "ci_lab_units_lost_total",
    "UNITS_OVERDUE": "ci_lab_units_overdue",
    "OLDEST_UNIT_AGE_SECONDS": "ci_lab_oldest_unit_age_seconds",
    "WORKERS_READY": "ci_lab_workers_ready",
    "GITHUB_RATE_REMAINING": "ci_lab_github_rate_remaining",
    "VERDICT_MISMATCH_TOTAL": "ci_lab_verdict_mismatch_total",
    "LOAD_AGE_SECONDS": "ci_lab_load_age_seconds",
}

SCHEDULER_DESCRIPTION = {
    "service": "scheduler",
    "ports": [8800, 8801, 9108],
    "environment": {
        "prefixes": ["AGENTIHOOKS_BUS", "CI_LAB_MINIO_", "GITHUB_APP_"],
        "names": [
            "CI_LAB_RUNTIME_CONFIG",
            "CI_LAB_URL",
            "CI_LAB_IMAGE_FILE",
        ],
    },
    "metrics": sorted(EXPECTED_METRICS),
}

WORKER_DESCRIPTION = {
    "service": "worker",
    "ports": [9108],
    "environment": {
        "prefixes": ["AGENTIHOOKS_BUS", "CI_LAB_MINIO_", "CI_LAB_SECRET_"],
        "names": [
            "CI_LAB_SCHEDULER_URL",
            "CI_LAB_SLOTS",
            "CI_LAB_GIT_MIRROR",
            "CI_LAB_NODE_NAME",
            "UV_CACHE_DIR",
            "CI_LAB_WORK_ROOT",
            "CI_LAB_FLAKES",
            "CI_LAB_MUTATION_CACHE",
            "CI_LAB_KILLERS",
            "CI_LAB_MUTATION_BUDGET",
            "CI_LAB_MUTATION_CAP",
            "CI_LAB_REPOSITORY",
            "PLAYWRIGHT_BROWSERS_PATH",
            "AGENTIHOOKS_LAB_REMOTE",
            "AGENTIHOOKS_LAB_REMOTE_TOKEN",
        ],
    },
    "metrics": sorted(EXPECTED_METRICS),
}


ENVIRONMENT_NAMES = (
    "AGENTIHOOKS_BUS",
    "CI_LAB_MINIO_",
    "CI_LAB_SECRET_",
    "GITHUB_APP_",
    "CI_LAB_REDIS_URL",
    "CI_LAB_RUNTIME_CONFIG",
    "CI_LAB_URL",
    "CI_LAB_IMAGE_FILE",
    "CI_LAB_SCHEDULER_URL",
    "CI_LAB_SLOTS",
    "CI_LAB_GIT_MIRROR",
    "CI_LAB_NODE_NAME",
    "UV_CACHE_DIR",
    "CI_LAB_WORK_ROOT",
    "CI_LAB_FLAKES",
    "CI_LAB_MUTATION_CACHE",
    "CI_LAB_KILLERS",
    "CI_LAB_MUTATION_BUDGET",
    "CI_LAB_MUTATION_CAP",
    "CI_LAB_REPOSITORY",
    "CI_LAB_SERVED_REPOSITORIES",
    "PLAYWRIGHT_BROWSERS_PATH",
    "AGENTIHOOKS_LAB_REMOTE",
    "AGENTIHOOKS_LAB_REMOTE_TOKEN",
)


def test_delegates_route_to_the_two_services() -> None:
    assert cli_delegates.delegated_cli(["ci-lab-scheduler", "--self-test"]) is contract.scheduler
    assert cli_delegates.delegated_cli(["ci-lab-worker", "--self-test"]) is contract.worker


def test_ports_are_fixed() -> None:
    assert contract.SCHEDULER_PORT == 8800
    assert contract.CONTROL_PORT == 8801
    assert contract.METRICS_PORT == 9108


def test_metric_names_and_labels_match_the_architecture() -> None:
    assert dict(contract.METRICS) == EXPECTED_METRICS


@pytest.mark.parametrize(("constant", "name"), sorted(NAMED_CONSTANTS.items()))
def test_metric_constants_are_importable_by_name(constant: str, name: str) -> None:
    assert getattr(contract, constant) == name


def test_environment_names() -> None:
    assert contract.BUS_PREFIX == "AGENTIHOOKS_BUS"
    assert contract.MINIO_PREFIX == "CI_LAB_MINIO_"
    assert contract.SECRET_PREFIX == "CI_LAB_SECRET_"
    assert contract.GITHUB_APP_PREFIX == "GITHUB_APP_"
    assert contract.REDIS_URL == "CI_LAB_REDIS_URL"
    assert contract.SERVED_REPOSITORIES == "CI_LAB_SERVED_REPOSITORIES"
    assert contract.SCHEDULER_URL == "CI_LAB_SCHEDULER_URL"
    assert contract.SLOTS == "CI_LAB_SLOTS"
    assert contract.GIT_MIRROR == "CI_LAB_GIT_MIRROR"
    assert contract.UV_CACHE_DIR == "UV_CACHE_DIR"
    assert contract.RUNTIME_CONFIG == "CI_LAB_RUNTIME_CONFIG"
    assert contract.LAB_URL == "CI_LAB_URL"
    assert contract.WORK_ROOT == "CI_LAB_WORK_ROOT"
    assert contract.FLAKES == "CI_LAB_FLAKES"
    assert contract.MUTATION_CACHE == "CI_LAB_MUTATION_CACHE"
    assert contract.KILLERS == "CI_LAB_KILLERS"
    assert contract.MUTATION_BUDGET == "CI_LAB_MUTATION_BUDGET"
    assert contract.MUTATION_CAP == "CI_LAB_MUTATION_CAP"


@pytest.mark.feature("lab-worker-executors")
def test_the_worker_command_runs_the_service_and_keeps_the_self_test(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_lab import executors

    seen: list[tuple[list[str], object]] = []

    def main(argv: list[str], environ: object) -> int:
        seen.append((list(argv), environ))
        return 5

    monkeypatch.setattr(executors, "main", main)
    for variable in contract.github_app_variables(dict(os.environ)):
        monkeypatch.delenv(variable)
    assert contract.worker([]) == 5
    assert lab_cli.main(["worker", "--x"], {"A": "1"}) == 5
    assert seen == [([], os.environ), (["--x"], {"A": "1"})]
    assert contract.worker(["--self-test"]) == 0
    assert lab_cli.main(["worker", "--self-test"], {}) == 0
    assert capsys.readouterr().out == f"{json.dumps(WORKER_DESCRIPTION)}\n" * 2
    assert len(seen) == 2


def test_scheduler_self_test_passes_offline(capsys: pytest.CaptureFixture[str]) -> None:
    assert contract.run(contract.SCHEDULER, ["--self-test"], {}) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == SCHEDULER_DESCRIPTION
    assert captured.err == ""


def test_worker_self_test_passes_offline(capsys: pytest.CaptureFixture[str]) -> None:
    assert contract.run(contract.WORKER, ["--self-test"], {}) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == WORKER_DESCRIPTION
    assert captured.err == ""


def test_delegates_read_the_process_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_APP_ID", "1")
    assert contract.scheduler(["--self-test"]) == 0
    assert json.loads(capsys.readouterr().out) == SCHEDULER_DESCRIPTION
    assert contract.worker(["--self-test"]) == 1
    assert capsys.readouterr().err == "ci-lab worker refuses to start: GITHUB_APP_ID is set\n"


@pytest.mark.feature("lab-scheduler-service")
def test_the_scheduler_command_runs_the_service_and_keeps_the_self_test(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.ci_lab import scheduler

    seen: list[tuple[list[str], object]] = []

    def main(argv: list[str], environ: object) -> int:
        seen.append((list(argv), environ))
        return 4

    monkeypatch.setattr(scheduler, "main", main)
    monkeypatch.delenv(contract.BUS_PREFIX, raising=False)
    assert contract.scheduler([]) == 1 and seen == []
    assert "set AGENTIHOOKS_BUS=nats and AGENTIHOOKS_BUS_URL" in capsys.readouterr().err
    monkeypatch.setattr(contract, "store_missing", lambda environ: False)
    assert contract.scheduler(["--passes", "1"]) == 4
    assert contract.scheduler([]) == 4
    assert seen == [(["--passes", "1"], os.environ), ([], os.environ)]
    assert contract.scheduler(["--self-test"]) == 0
    assert json.loads(capsys.readouterr().out) == SCHEDULER_DESCRIPTION
    assert len(seen) == 2


@pytest.mark.parametrize("variable", ["GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY", "GITHUB_APP_INSTALLATION_ID"])
def test_worker_refuses_any_github_app_variable(variable: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert contract.run(contract.WORKER, ["--self-test"], {variable: "x"}) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"ci-lab worker refuses to start: {variable} is set\n"


def test_worker_refuses_before_reading_its_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert contract.run(contract.WORKER, [], {"GITHUB_APP_ID": "1"}) == 1
    assert capsys.readouterr().err == "ci-lab worker refuses to start: GITHUB_APP_ID is set\n"


def test_worker_refusal_names_every_github_app_variable(capsys: pytest.CaptureFixture[str]) -> None:
    environ = {"GITHUB_APP_PRIVATE_KEY": "k", "GITHUB_APP_ID": "1", "CI_LAB_SLOTS": "4"}
    assert contract.run(contract.WORKER, ["--self-test"], environ) == 1
    assert capsys.readouterr().err == ("ci-lab worker refuses to start: GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY is set\n")


def test_worker_accepts_names_that_only_share_the_word(capsys: pytest.CaptureFixture[str]) -> None:
    environ = {"GITHUB_APPS": "x", "MY_GITHUB_APP_ID": "y", "GITHUB_TOKEN": "z"}
    assert contract.run(contract.WORKER, ["--self-test"], environ) == 0
    assert capsys.readouterr().err == ""


def test_scheduler_accepts_github_app_variables(capsys: pytest.CaptureFixture[str]) -> None:
    environ = {"GITHUB_APP_ID": "1", "GITHUB_APP_PRIVATE_KEY": "k"}
    assert contract.run(contract.SCHEDULER, ["--self-test"], environ) == 0
    assert capsys.readouterr().err == ""


def test_self_test_flag_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        contract.run(contract.SCHEDULER, [], {})
    assert raised.value.code == 2
    assert capsys.readouterr().err == (
        "usage: agentihooks ci-lab-scheduler [-h] [--self-test]\n"
        "agentihooks ci-lab-scheduler: error: only --self-test is available until the service loops land\n"
    )


def test_self_test_reports_a_planted_bad_metric_name() -> None:
    service = contract.SCHEDULER._replace(metrics={"ci-lab-bad": (), "lab_units": (), "ci_lab_units bad": ()})
    assert contract.self_test(service) == [
        "metric ci-lab-bad is not a valid ci_lab_ Prometheus name",
        "metric lab_units is not a valid ci_lab_ Prometheus name",
        "metric ci_lab_units bad is not a valid ci_lab_ Prometheus name",
    ]


def test_self_test_reports_planted_port_faults() -> None:
    assert contract.self_test(contract.SCHEDULER._replace(ports=(9108, 9108))) == ["ports repeat: 9108, 9108"]
    assert contract.self_test(contract.WORKER._replace(ports=(0, 65536))) == [
        "port 0 is outside 1 to 65535",
        "port 65536 is outside 1 to 65535",
    ]
    assert contract.self_test(contract.WORKER._replace(ports=(1, 65535))) == []


def test_self_test_reports_a_worker_granted_github_app() -> None:
    service = contract.WORKER._replace(prefixes=(*contract.WORKER.prefixes, "GITHUB_APP_"))
    assert contract.self_test(service) == ["worker environment grants GITHUB_APP_"]
    assert contract.self_test(contract.SCHEDULER) == []


def test_worker_delegate_passes_its_arguments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["agentihooks"])
    for variable in contract.github_app_variables(dict(os.environ)):
        monkeypatch.delenv(variable)
    assert contract.worker(["--self-test"]) == 0
    assert json.loads(capsys.readouterr().out) == WORKER_DESCRIPTION


def test_self_test_failure_joins_every_problem(capsys: pytest.CaptureFixture[str]) -> None:
    service = contract.WORKER._replace(ports=(0, 0))
    assert contract.run(service, ["--self-test"], {}) == 1
    assert capsys.readouterr().err == (
        "ci-lab worker self test failed: ports repeat: 0, 0; "
        "port 0 is outside 1 to 65535; port 0 is outside 1 to 65535\n"
    )


def test_self_test_failure_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    service = contract.WORKER._replace(ports=(9108, 9108))
    assert contract.run(service, ["--self-test"], {}) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "ci-lab worker self test failed: ports repeat: 9108, 9108\n"


def test_module_cli_runs_the_services(capsys: pytest.CaptureFixture[str]) -> None:
    assert lab_cli.main(["worker", "--self-test"], {}) == 0
    assert json.loads(capsys.readouterr().out) == WORKER_DESCRIPTION
    assert lab_cli.main(["scheduler", "--self-test"], {}) == 0
    assert json.loads(capsys.readouterr().out) == SCHEDULER_DESCRIPTION
    assert lab_cli.main(["worker", "--self-test"], {"GITHUB_APP_ID": "1"}) == 1


def test_doc_lists_the_contract() -> None:
    text = DOC.read_text()
    for name in [*EXPECTED_METRICS, *NAMED_CONSTANTS.values()]:
        assert f"`{name}`" in text, name
    for name in ENVIRONMENT_NAMES:
        assert f"`{name}" in text, name
    for port in ("8800", "8801", "9108"):
        assert f"`{port}`" in text, port
    for command in ("agentihooks ci-lab-scheduler --self-test", "agentihooks ci-lab-worker --self-test"):
        assert command in text, command


def _doc_section(heading: str) -> str:
    return DOC.read_text().split(f"\n{heading}\n", 1)[1].split("\n## ", 1)[0]


def _doc_row(text: str, first_cell: str) -> str:
    rows = [line for line in text.splitlines() if line.startswith(f"| `{first_cell}")]
    assert len(rows) == 1, (first_cell, rows)
    return rows[0]


@pytest.mark.feature("lab-control-routes")
def test_doc_names_every_lab_route_on_its_port() -> None:
    entry = _doc_row(_doc_section("## Entry points"), "agentihooks ci-lab-scheduler [--interval")
    ports = _doc_section("## Ports")
    lease = _doc_row(ports, f"{contract.SCHEDULER_PORT}`")
    steering = _doc_row(ports, f"{contract.CONTROL_PORT}`")
    control = _doc_section("## Control routes")
    assert f"on {contract.CONTROL_PORT}" in entry
    for path in lease_api.CONTROL:
        assert f"`POST {path}`" in entry, path
        assert f"`POST {path}`" in steering, path
        assert _doc_row(control, f"POST {path}`"), path
    for method, path in [*lease_api.ROUTES, lease_api.BUNDLE_ROUTE]:
        assert f"`{method} {path}`" in lease, path
    assert '`404 {"error": "not found"}`' in lease


def _series_rows() -> list[tuple[str, str]]:
    section = DOC.read_text().split(SERIES_TABLE, 1)[1].split("\n#", 1)[0]
    rows = [line.split("|")[1:-1] for line in section.splitlines() if line.startswith("| `")]
    return [(cells[0], cells[2]) for cells in rows]


def _top_classes(path: Path) -> set[str]:
    return {node.name for node in ast.parse(path.read_text()).body if isinstance(node, ast.ClassDef)}


def _lab_path(dotted: str) -> tuple[str, list[str]]:
    first, *rest = dotted.removeprefix("scripts.ci_lab.").split(".")
    if importlib.util.find_spec(f"scripts.ci_lab.{first}") is not None:
        return f"scripts.ci_lab.{first}", rest
    homes = [path.stem for path in sorted(LAB.glob("*.py")) if first in _top_classes(path)]
    assert len(homes) == 1, (dotted, homes)
    return f"scripts.ci_lab.{homes[0]}", [first, *rest]


def _attribute(module: str, names: list[str]) -> object:
    owner: object = importlib.import_module(module)
    for name in names:
        assert hasattr(owner, name), (module, names)
        owner = getattr(owner, name)
    return owner


def _lab_function(name: str) -> tuple[str, FunctionType]:
    module, attributes = _lab_path(name)
    function = _attribute(module, attributes)
    assert inspect.isfunction(function) and function.__module__ == module, name
    return module, function


def _names(tree: ast.AST) -> set[str]:
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }


def _module_values(module: str) -> dict[str, ast.expr]:
    values: dict[str, ast.expr] = {}
    for node in ast.parse(inspect.getsource(importlib.import_module(module))).body:
        if isinstance(node, ast.Assign):
            values.update({target.id: node.value for target in node.targets if isinstance(target, ast.Name)})
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            values[node.target.id] = node.value
    return values


def _reached(module: str, function: FunctionType) -> set[str]:
    read = _names(ast.parse(textwrap.dedent(inspect.getsource(function))))
    values = _module_values(module)
    return read.union(*(_names(values[name]) for name in read & values.keys()))


def _mismatch_paragraph() -> str:
    section = _doc_section("## Metrics")
    paragraphs = [
        text for text in section.split("\n\n") if MISMATCH_SERIES in text and not text.lstrip().startswith("|")
    ]
    assert len(paragraphs) == 1, len(paragraphs)
    return paragraphs[0]


@pytest.mark.feature("lab-reference-series-setters")
def test_the_lab_series_table_names_a_lab_setter_in_each_row_and_no_stale_shadow_claim() -> None:
    rows = _series_rows()
    assert rows
    series = [name for cell, _ in rows for name in contract.METRIC_NAME.findall(cell)]
    assert len(series) == len(set(series)), series
    assert set(series) <= set(contract.METRICS), series
    constants = {name: constant for constant, name in NAMED_CONSTANTS.items()}
    for cell, setters in rows:
        names = SETTER.findall(setters)
        assert names, cell
        reached = set[str]().union(*(_reached(*_lab_function(name)) for name in names))
        assert [name for name in contract.METRIC_NAME.findall(cell) if constants.get(name) not in reached] == [], cell
    page = " ".join(DOC.read_text().split())
    assert [claim for claim in STALE_SHADOW_CLAIMS if claim in page] == []


@pytest.mark.feature("lab-reference-series-setters")
def test_the_metrics_paragraph_on_the_mismatch_counter_names_the_shadow_recorder_and_only_lab_functions() -> None:
    paragraph = _mismatch_paragraph()
    names = SETTER.findall(paragraph)
    assert "shadow.Shadow.record" in names, paragraph
    for name in names:
        _lab_function(name)
