"""A completed lab check run counts its failed, lost and passed units and links each failed or lost one to a report the
scheduler's metrics port answers."""

import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace

import pytest

from scripts.ci_lab import checks, metrics, outcomes, scheduler, unit_reports
from scripts.ci_lab.objects import unit_path, upload_path
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.store import Verdict
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_scheduler import HEAD_A, Run, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as _lab
from tests.joined_server import joined

lab = _lab
LINK = re.compile(r"\]\((http[^)]+)\)")


@contextmanager
def served(run: Run) -> Iterator[None]:
    """Serve the run's stored reports on a metrics port and point its check links at it."""
    server = joined(
        metrics.serve(
            "127.0.0.1",
            0,
            lambda: None,
            metrics.Registry(),
            stored=lambda path: unit_reports.read(run.lab.objects, path),
        )
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    run.engine.settings = replace(run.engine.settings, reports=f"http://127.0.0.1:{server.server_address[1]}")
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()


def opened(lab: Callable[..., Run], *units: Unit, durable: bool = True) -> Run:
    run = lab({HEAD_A: pull_plan({"lint": units})}, retries=Policy(lost=0, failed=0), durable=durable)
    run.push(HEAD_A, event="pull_request", action="synchronize")
    return run


def summary(run: Run, gate: str) -> str:
    """Return the summary GitHub is sent for the gate's last check run."""
    output = [post[4] for post in run.lab.poster.posts if post[:2] == (HEAD_A, gate)][-1]
    return checks.render(output)["summary"]


def answered(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5) as reply:
        return reply.read().decode()


@pytest.mark.feature("lab-check-lists-failed-units")
def test_a_red_check_counts_its_units_and_links_each_failed_or_lost_one_to_a_stored_report(
    lab: Callable[..., Run],
) -> None:
    failed, lost, passed = unit(1, "test"), unit(2, "test"), unit(3, "test")
    run = opened(lab, failed, lost, passed)
    with served(run):
        run.tick(1000)
        results = {
            scheduler.job_id(HEAD_A, failed): (outcomes.FAILED, {"seconds": 1.0, "planted": "red"}),
            scheduler.job_id(HEAD_A, lost): (outcomes.CRASH, None),
            scheduler.job_id(HEAD_A, passed): (outcomes.PASSED, {"seconds": 1.0}),
        }
        while grants := run.lease():
            run.finish(grants[0], *results[grants[0].job])
        run.tick(1100)

        for gate in ("lint", scheduler.REQUIRED):
            shown = summary(run, gate)
            assert "Units: 1 failed, 1 lost, 1 passed\n" in shown
            assert f"Run: {run.grade(HEAD_A).run}\n" in shown
            assert f"- failed test `{failed.key}`: " in shown
            assert f"- lost (crash) test `{lost.key}`: " in shown
            assert f"`{passed.key}`" not in shown
            report, record = (json.loads(answered(url)) for url in LINK.findall(shown))
            assert report["verdict"]["key"] == failed.key
            assert report["report"]["planted"] == "red"
            assert (record["key"], record["outcome"], record["worker"]) == (lost.key, outcomes.CRASH, "worker")


@pytest.mark.feature("lab-check-lists-failed-units")
def test_a_unit_whose_job_vanished_or_uploaded_nothing_links_a_record_of_it(lab: Callable[..., Run]) -> None:
    silent, vanished = unit(1), unit(2)
    run = opened(lab, silent, vanished)
    with served(run):
        run.tick(1000)
        grant = run.lease()[0]
        run.finish(grant, outcomes.FAILED)
        run.engine.queue.drop(HEAD_A)
        run.tick(1100)

        first, second = (json.loads(answered(url)) for url in LINK.findall(summary(run, "lint")))
    assert (first["outcome"], first["report_uploaded"]) == (outcomes.FAILED, False)
    assert (second["outcome"], second["reason"]) == (outcomes.DROPPED, unit_reports.GONE)


@pytest.mark.feature("lab-check-lists-failed-units")
def test_a_green_check_counts_its_units_and_lists_none(lab: Callable[..., Run]) -> None:
    item = unit(1)
    run = opened(lab, item)
    run.cache(item)
    run.tick(1000)
    shown = summary(run, "lint")
    assert "Units: 0 failed, 0 lost, 1 passed\n" in shown
    assert item.key not in shown


@pytest.mark.feature("lab-check-lists-failed-units")
def test_a_green_check_names_each_unit_that_passed_only_on_its_retry_and_links_its_report(
    lab: Callable[..., Run],
) -> None:
    retried, clean, known = unit(1, "test"), unit(2, "test"), unit(3, "test")
    run = opened(lab, retried, clean, known)
    run.store.put(Verdict(known.kind, known.key, True, True, 1.0), {"flaky": True}, b"")
    with served(run):
        run.tick(1000)
        reports = {
            scheduler.job_id(HEAD_A, retried): {"seconds": 1.0, "flaky": True, "planted": "retry"},
            scheduler.job_id(HEAD_A, clean): {"seconds": 1.0, "flaky": False},
        }
        while grants := run.lease():
            run.finish(grants[0], outcomes.PASSED, reports[grants[0].job])
        run.tick(1100)

        for gate in ("lint", scheduler.REQUIRED):
            shown = summary(run, gate)
            assert "Units: 0 failed, 0 lost, 3 passed\n" in shown
            assert shown.count("- passed only on its retry test `") == 2
            assert f"- passed only on its retry test `{retried.key}`: [report](" in shown
            assert f"- passed only on its retry test `{known.key}`: [report](" in shown
            assert clean.key not in shown
            first, _ = (json.loads(answered(url)) for url in LINK.findall(shown))
            assert first["report"]["planted"] == "retry"
    assert run.grade(HEAD_A).conclusion == "success"


@pytest.mark.feature("lab-check-lists-failed-units")
@pytest.mark.parametrize("budget", [checks.CHECK_RUN_BUDGET, checks.DISPATCH_BUDGET])
def test_a_listing_over_the_limit_keeps_whole_lines_and_links_a_page_of_every_unit(
    lab: Callable[..., Run], budget: checks.Budget
) -> None:
    units = tuple(unit(number) for number in range(500))
    run = opened(lab, *units, durable=False)
    for item in units:
        run.cache(item, passed=False)
    with served(run):
        run.tick(1000)
        output = [post[4] for post in run.lab.poster.posts if post[1] == "lint"][-1]
        shown = checks.render(output, budget)["summary"]
        assert budget.size(shown) <= budget.summary
        assert shown.count("- failed static ") == shown.count("/report.json)\n") > 10
        page = answered(re.findall(r"All 500 failed, lost and retried units: (\S+)", shown)[0])
    assert all(f"`{item.key}`" in page for item in units)
    assert "Units: 500 failed, 0 lost, 0 passed\n" in page


@pytest.mark.feature("lab-check-lists-failed-units")
def test_only_unit_reports_logs_and_records_are_served_and_their_secrets_are_redacted(lab: Callable[..., Run]) -> None:
    item = unit(1)
    run = opened(lab, item)
    token = "gh" + "p_" + "a" * 36
    objects = run.lab.objects
    log = unit_path(item.kind, item.key, "log")
    objects.write_once(log, f"failed with {token}\n".encode())
    refused = [upload_path("job", "log"), "lab/grades/run-1/grade.json", f"{log}/../../x", "lab/heads/a/b"]
    objects.write_once(refused[0], b"upload")
    objects.write_once(refused[1], b"{}")
    with served(run):
        base = run.engine.settings.reports
        assert answered(f"{base}/{log}") == "failed with [REDACTED:github_token]\n"
        for path in [*refused, unit_path(item.kind, item.key, "report")]:
            with pytest.raises(urllib.error.HTTPError) as error:
                answered(f"{base}/{path}")
            assert error.value.code == 404


@pytest.mark.feature("lab-check-lists-failed-units")
def test_a_served_report_stays_json_and_whole_when_a_string_of_it_holds_a_secret(lab: Callable[..., Run]) -> None:
    item, clean = unit(1), unit(2)
    run = opened(lab, item, clean)
    opening = "-----BEGIN " + "PRIVATE KEY-----"
    plain_key, nested_key = "pass" + "word", "api" + "_key"
    prose = "sec" + "ret:\nnext line of the log"
    hidden, value = "[REDACTED]", "x" * 12

    def report(output: str, shown: str) -> dict[str, object]:
        return {
            "cases": [{"id": "a", "output": f"wrote\n{output}"}, {"id": "b", "output": prose}],
            "env": {plain_key: shown, nested_key: {"note": "kept", "value": shown}, "plain": value},
            "seconds": 1.5,
        }

    path, untouched = unit_path(item.kind, item.key, "report"), unit_path(clean.kind, clean.key, "report")
    stored = json.dumps({"cases": [], "seconds": 2}, indent=2)
    run.lab.objects.write_once(path, json.dumps(report(f"{opening}\nabc", value)).encode())
    run.lab.objects.write_once(untouched, stored.encode())
    with served(run):
        base = run.engine.settings.reports
        assert json.loads(answered(f"{base}/{path}")) == report("[REDACTED:private_key]", hidden)
        assert answered(f"{base}/{untouched}") == stored


@pytest.mark.feature("lab-check-lists-failed-units")
@pytest.mark.parametrize(
    ("lab_url", "base"),
    [("http://lab:8800", "http://lab:9108"), ("https://lab.example/", "https://lab.example:9108"), ("", "")],
)
def test_report_links_name_the_metrics_port_of_the_lab_url_s_host(lab_url: str, base: str) -> None:
    assert unit_reports.address(lab_url) == base
