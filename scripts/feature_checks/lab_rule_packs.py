"""Live check that the installed CI lab keeps each Semgrep registry pack whole for its scan without network."""

import contextlib
import hashlib
import io
import tempfile
from pathlib import Path

from scripts.ci_lab import rule_packs

HOUR_S = 3600.0


def kept() -> bool:
    """Whether each pack lands under its sha256 beside the git mirror, is asked for again after an hour and outlives an
    answer without rules."""
    rules = b"rules:\n- id: probe\n"
    digest = hashlib.sha256(rules).hexdigest()
    told = io.StringIO()
    with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(told), contextlib.redirect_stderr(told):
        folder = rule_packs.beside(Path(root) / "agentihooks.git")
        stored = rule_packs.refresh(folder, lambda name: rules, 0)
        later = (folder / rule_packs.PACKS[-1]).stat().st_mtime + HOUR_S
        refused = rule_packs.refresh(folder, lambda name: b"rules: []\n", later)
        named = {(folder / name).read_text().strip() for name in rule_packs.PACKS}
        return not stored and refused == list(rule_packs.PACKS) and named == {digest}
