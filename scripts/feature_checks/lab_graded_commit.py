"""Live check that every reader of the CI lab takes a gate run of dev by the commit its title names, asked of the installed
code over one made up run that started on a newer tip."""

import io
import json
import zipfile
from typing import Any
from unittest.mock import MagicMock, patch

REPO = "probe/probe"
TIP = "a" * 40
PICKED = "b" * 40
BASE = "c" * 40
RUN = {
    "id": 7,
    "run_attempt": 1,
    "event": "workflow_dispatch",
    "head_sha": TIP,
    "display_title": f"Tests of {PICKED} since {BASE}",
}
RESERVED = {**RUN, "id": 8, "conclusion": "skipped"}
DONE = {"id": 1, "status": "completed", "conclusion": "success", "completed_at": "2026-12-25T00:00:00Z"}


def _reported() -> bool:
    """Whether the agreement report names the graded commit and finds the lab check posted on it, behind a newer run that
    ended skipped."""
    from scripts.ci_lab import shadow, shadow_report

    lab = {"name": f"{shadow.LAB_NAME}{shadow.TESTS}", "app": {"slug": "probe"}}
    checks = [{**DONE, **lab, "output": {"summary": f"1 units of tests on {PICKED} against {BASE}"}}]

    def fetch(path: str) -> dict[str, Any]:
        if "/workflows/" in path:
            return {"workflow_runs": [RESERVED, RUN]}
        if "/check-runs?" in path:
            return {"check_runs": checks if PICKED in path else []}
        return {"jobs": [{**DONE, "name": "unit (3.12, 1)"}] if f"/runs/{RUN['id']}/" in path else []}

    sources = shadow.Sources(frozenset(), "probe")
    heads = shadow_report.collect(fetch, REPO, shadow_report.GATE, shadow.TESTS, sources, 1)
    return [(head.sha, head.lab is not None) for head in heads] == [(PICKED, True)]


def _fetched() -> bool:
    """Whether the manifest lookup finds the manifest the run kept for the graded commit."""
    from scripts.ci_lab import manifests

    packed = json.dumps({"commit": PICKED}).encode()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as written:
        written.writestr(manifests.PACKED, packed)

    def answer(path: str) -> dict[str, Any]:
        if "/artifacts?" in path:
            source = {"id": RUN["id"], "head_sha": TIP, "head_branch": "dev"}
            source |= {"repository_id": 1, "head_repository_id": 1}
            return {"artifacts": [{"id": 9, "expired": False, "workflow_run": source}]}
        return {"workflow_runs": [RUN]}

    github: Any = MagicMock()
    github.json.side_effect = answer
    github.archive.return_value = archive.getvalue()
    return manifests.nearest(github, [TIP, PICKED]) == (PICKED, packed)


def event(name: str) -> Any:
    """The envelope the receiver records for a passed check of the run."""
    from scripts.ci_lab import webhooks

    link = f"https://github.com/{REPO}/actions/runs/{RUN['id']}/job/1"
    run = {"name": name, "head_sha": TIP, "conclusion": "success", "app": {"slug": webhooks.ACTIONS}}
    payload = {
        "action": "completed",
        "repository": {"html_url": f"https://github.com/{REPO}"},
        "sender": {"login": "probe"},
        "check_run": {
            **run,
            "output": {"summary": None},
            "details_url": link,
            "check_suite": {"head_branch": webhooks.DEV},
        },
    }
    [event] = webhooks.head_events("check_run", payload)
    return webhooks.envelope(event)


def _taken_in() -> bool:
    """Whether the inbox asks for a grade of the graded commit and hands the shadow recorder both checks on it."""
    from scripts.ci_lab import gate_runs, scheduler, webhooks

    seen: list[str] = []

    def observe(check: Any) -> None:
        seen.append(check["check_run"]["head_sha"])

    consumer: Any = MagicMock()
    consumer.fetch.return_value = [MagicMock(event=event(name)) for name in (webhooks.GATE_JOB, "lint")]
    with patch.object(gate_runs, "Actions") as actions:
        actions.return_value.json.return_value = RUN
        heads = scheduler.BusInbox(consumer, observe=observe).heads()
    return [head.event.head for head in heads] == [PICKED] and seen == [PICKED, PICKED]


def judged() -> bool:
    """Whether the report, the manifest lookup, the gate event and the shadow recorder all read the graded commit."""
    return _reported() and _fetched() and _taken_in()
