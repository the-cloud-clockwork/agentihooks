"""Live check that the record of what a session was told names the doctrine section of every section enforcement this
session loads and says which text went out, written to a record of its own."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

SESSION = "probe-told-record"
SHORT: dict[str, Any] = {
    "id": "probe-short",
    "type": "section",
    "section": "probe/no-such-section",
    "message": "short",
}


def _expected(entry: dict[str, Any], banner: str) -> dict[str, str]:
    """The record's section field that agrees with the banner the session is told."""
    if "SECTION UNAVAILABLE" in banner:
        return {"section_unavailable": entry["section"]}
    told = "section_digest" if "Read it whole: agentihooks doctrine read" in banner else "section_short_text"
    return {told: entry["section"]}


def names_section() -> bool:
    """Whether every section enforcement of this session, and one whose section no home holds, is recorded once with the
    name of its section under the field of the text its banner carries."""
    from hooks.context import enforcement, injection_trace

    writer = cast(Any, injection_trace)
    loaded = [entry for entry in enforcement.load_all_enforcements() if entry.get("type") == "section"]
    entries = [*loaded, SHORT]
    expected = [_expected(entry, cast(Any, enforcement).format_enforcement_banner(entry)) for entry in entries]
    with TemporaryDirectory() as folder, patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)):
        writer.record_enforcements(SESSION, entries)
        rows = writer.trace(SESSION)
    recorded = [{key: value for key, value in row["locator"].items() if key.startswith("section_")} for row in rows]
    return bool(loaded) and recorded == expected
