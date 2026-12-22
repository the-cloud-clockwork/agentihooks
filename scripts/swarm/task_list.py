"""The one task list a swarm names for its completion check: headings of a Google Doc, or the swarm's own ledger."""

import re

from scripts.swarm.store import SwarmError

KEY = "task-list"
LEDGER = "ledger"
DOC = re.compile(r'gdoc:[\w-]+#[^#\n"`$\\]+')
REFUSAL = (
    f"{KEY} takes gdoc:DOCUMENT_ID#HEADING|HEADING for the tasks under those headings of a Google Doc, {LEDGER} for "
    "the swarm's own ledger, or none"
)
MISSING = (
    "This swarm names no task list, so nobody checks whether its tasks are really done. Name it once with agentihooks "
    f'swarm {{slug}} set "{KEY}=gdoc:DOCUMENT_ID#HEADING|HEADING" for a Google Doc, or {KEY}={LEDGER} for the ledger. '
    "You are told this once."
)


def setting(value: str) -> str:
    """The task list setting as stored, '' for none, or a SwarmError naming what it takes."""
    if value == "none":
        return ""
    if value != LEDGER and not DOC.fullmatch(value):
        raise SwarmError(REFUSAL)
    return value


def address(slug: str, value: str) -> str:
    """The list address the completion reviewer reads."""
    return f"{LEDGER}:{slug}" if value == LEDGER else value
