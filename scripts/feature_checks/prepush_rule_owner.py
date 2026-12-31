"""Live check that the push check refuses a push that adds a feature rule no feature map entry owns, by the rule's
name, and passes a push that adds the rule with its owner."""

import json
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS
from scripts.feature_checks.prepush_released_map import ENTRY

RULE = "feature-probe"
REFUSED = f"unmapped rule: ['{RULE}']"


def _commit(root: Path, files: dict[str, str]) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for words in (["add", "."], ["commit", "-q", "-m", "probe"]):
        subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def verdict(owned: bool) -> str:
    """What the push check answers to a push of one feature rule: its refusal, nothing when it passes, or ``no step``
    when it plans no ownership check."""
    from scripts import ci_prepush, feature_map

    entry = {**ENTRY, "semgrep_rule": RULE} if owned else ENTRY
    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "base", str(root)], check=True, capture_output=True, timeout=30)
        _commit(root, {ci_prepush.FEATURE_GRADER: "", ci_prepush.FEATURE_MAP: json.dumps({"features": [ENTRY]})})
        subprocess.run(["git", "-C", str(root), "switch", "-q", "-c", "new"], check=True, capture_output=True)
        rule = {".semgrep/features/probe.yml": f"rules:\n  - id: {RULE}\n"}
        _commit(root, {**rule, ci_prepush.FEATURE_MAP: json.dumps({"features": [entry]})})
        step = dict(ci_prepush.plan(root, "base", Path(folder))).get("feature rule ownership")
        if step is None:
            return "no step"
        with patch.object(sys, "argv", step[2:]), redirect_stdout(StringIO()):
            try:
                feature_map.main()
            except ValueError as refusal:
                return str(refusal)
    return ""


def refuses() -> bool:
    """Whether the push of the unowned rule is refused by its name and the push of the owned one passes."""
    return verdict(owned=False) == REFUSED and verdict(owned=True) == ""
