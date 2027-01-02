"""Live check that the shipped page text filter grades only text that holds a word, asked of the installed filter code
with a stand in decision that refuses everything and a home of its own."""

from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

NAME = "pre-edit+write+multiedit-ui_slop.filter.yaml"
WORDLESS = (" · ", "... ", "${order.id} / ${orders[0].count}", "&nbsp; &middot; &nbsp;")
SENTENCES = ("value; because quota is available", "保存 しました")


def _sent_back(text: str) -> tuple[bool, int]:
    from hooks.context import profile_chain
    from hooks.filters import runner

    asked: list[str] = []

    def refuse(state: Mapping[str, Any], questions: Mapping[str, Any], **options: object) -> SimpleNamespace:
        asked.extend(questions)
        return SimpleNamespace(answers={name: SimpleNamespace(noul=1.0) for name in questions})

    with (
        TemporaryDirectory() as folder,
        patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
        patch("hooks.classifier.decide", refuse),
        patch("hooks.common.log"),
    ):
        shipped = profile_chain.BUILT_IN_PROFILES / "package/conditions" / NAME
        edit = {"file_path": "/repo/card.tsx", "old_string": "", "new_string": f'const label = "{text}";'}
        payload = {"session_id": "probe", "tool_name": "Edit", "tool_input": edit, "cwd": folder}
        answer = cast(Any, runner).run({"path": str(shipped), "file": NAME}, "pre", payload)
    return answer.get("returncode") == 2 and text in answer["stderr"], len(asked)


def only_words_graded() -> bool:
    """Whether a separator, dots, placeholders and entities pass with no question, and real sentences are sent back."""
    passed = all(_sent_back(text) == (False, 0) for text in WORDLESS)
    return passed and all(_sent_back(text)[0] for text in SENTENCES)
