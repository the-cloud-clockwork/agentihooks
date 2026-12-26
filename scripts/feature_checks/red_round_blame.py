"""Live check that the notice of a red Dev push round names first the landing of a cancelled round that changed the
page a failed test names, though a green round that did not run the test came after it."""

from typing import Any
from unittest.mock import MagicMock, Mock, patch

TEST = "tests/test_page.py::test_page"
ROUNDS = [
    {"id": 4, "status": "completed", "conclusion": "failure", "head_sha": "red", "html_url": "https://example.com/4"},
    {"id": 3, "status": "completed", "conclusion": "success", "head_sha": "blind", "html_url": ""},
    {"id": 1, "status": "completed", "conclusion": "success", "head_sha": "seen", "html_url": ""},
]
GUILTY = {"sha": "a", "message": "Change the page; task t-one"}
INNOCENT = {"sha": "b", "message": "Change a script; task t-two"}


def _read(_: str, endpoint: str, *__: Any) -> list[dict[str, Any]]:
    if "/compare/blind" in endpoint:
        return [INNOCENT, {"filename": "scripts/one.py"}]
    if "/compare/seen" in endpoint:
        return [GUILTY, INNOCENT, {"filename": "docs/page.md"}, {"filename": "scripts/one.py"}]
    if "path=docs/page.md" in endpoint:
        return [{"sha": "a"}]
    return [{"id": 3 if "/runs/3/" in endpoint else 1}] if "/jobs?" in endpoint else []


def _log(_: str, __: Any, endpoint: str, *___: str) -> str:
    return "files_1=tests/test_page.py" if endpoint.endswith("/jobs/1/logs") else "files_1=tests/test_other.py"


def named_first() -> bool:
    from scripts.swarm import dev_push_watch

    watch: Any = dev_push_watch
    mail = MagicMock(seats={"ci@1": "ci-1@probe", "ci@2": "ci-2@probe"}, master="master@probe")
    doc = {"tasks": [{"id": "t-one", "claimed_by": "ci@1"}, {"id": "t-two", "claimed_by": "ci@2"}]}
    with patch.object(watch, "_read", side_effect=_read), patch.object(watch, "_api", side_effect=_log):
        suspects, landed = watch._blame("/repo", ROUNDS[0], ROUNDS[1:], {TEST: "Hit(path='docs/page.md')"}, Mock())
    watch._tell(mail, doc, ROUNDS[0], suspects, landed)
    told = [call.args[1:] for call in mail.send.call_args_list]
    return len(told) == 1 and told[0][0] == "ci-1@probe" and "likeliest first: t-one, t-two." in told[0][1]
